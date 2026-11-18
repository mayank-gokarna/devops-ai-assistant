"""Provider that uses VS Code's Language Model API (GitHub Copilot subscription) through the
companion extension in ``vscode-extension/``.

The extension runs a token-protected HTTP bridge on 127.0.0.1 and records its URL + token in
``~/.devops-ai/bridge.json``. This provider reads that file (or an explicit Base URL), sends the
conversation and tool schemas, and runs the same read-only tools as the other providers.

Only works when the backend runs on the same machine as VS Code with the extension active.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from ...logging_config import get_logger
from ..tools import Tool, ToolContext, run_tool
from .base import Emit, LLMProvider, TurnResult

log = get_logger(__name__)

DEFAULT_BRIDGE_FILE = Path(os.environ.get("DEVOPS_VSCODE_BRIDGE_FILE", Path.home() / ".devops-ai" / "bridge.json"))
# Copilot models have smaller context windows than Claude via the API, so tool results are capped
# lower here (the cut is marked so the model can ask for a narrower slice).
TOOL_RESULT_LIMIT = 24_000


class BridgeError(RuntimeError):
    pass


def _cap(text: str) -> str:
    if len(text) <= TOOL_RESULT_LIMIT:
        return text
    return (text[:TOOL_RESULT_LIMIT] + f"\n...[RESULT TRUNCATED for VS Code model context: {len(text) - TOOL_RESULT_LIMIT} "
            "chars omitted. Narrow the query to see the rest.]")


class VSCodeBridgeProvider(LLMProvider):
    name = "vscode_lm"

    def __init__(self, cfg, bridge_file: Path | None = None):
        super().__init__(cfg)
        self.bridge_file = bridge_file or DEFAULT_BRIDGE_FILE

    def _endpoint(self) -> tuple[str, str]:
        try:
            data = json.loads(self.bridge_file.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise BridgeError("VS Code Copilot bridge not found. Install the 'DevOps AI Assistant (Copilot bridge)' "
                              "extension and keep VS Code open on this machine.") from exc
        except (OSError, ValueError) as exc:
            raise BridgeError(f"Could not read the VS Code bridge file {self.bridge_file}: {exc}") from exc
        url = (self.cfg.base_url or data.get("url") or "").rstrip("/")
        if not url or not data.get("token"):
            raise BridgeError("VS Code bridge file is incomplete - run 'DevOps AI: Restart Copilot Bridge' in VS Code.")
        return url, data["token"]

    def _client(self) -> httpx.AsyncClient:
        url, token = self._endpoint()
        return httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}"},
                                 timeout=httpx.Timeout(300, connect=5))

    async def check(self) -> str:
        try:
            async with self._client() as c:
                r = await c.get("/v1/models")
        except httpx.ConnectError as exc:
            raise BridgeError("VS Code bridge is not reachable - is VS Code open with the extension active?") from exc
        if r.status_code != 200:
            raise BridgeError(f"Bridge error {r.status_code}: {r.text[:200]}")
        data = r.json()
        fams = [m["family"] for m in data.get("models", [])]
        if not fams:
            raise BridgeError("Bridge reachable, but no Copilot models are available. Sign in to GitHub Copilot in VS Code.")
        default = (data.get("default") or {}).get("family")
        wanted = (self.cfg.model or "auto").lower()
        note = "" if wanted == "auto" or any(wanted in f.lower() for f in fams) else \
            f" WARNING: model '{self.cfg.model}' not in this list."
        return f"OK - Copilot models: {', '.join(fams)} (auto = {default}).{note}"

    async def _call(self, client: httpx.AsyncClient, body: dict[str, Any], emit: Emit) -> tuple[str, list[dict], dict]:
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        model: dict = {}
        try:
            async with client.stream("POST", "/v1/chat", json=body) as r:
                if r.status_code != 200:
                    raise BridgeError(f"Bridge error {r.status_code}: {(await r.aread()).decode()[:300]}")
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    ev = json.loads(line)
                    t = ev.get("type")
                    if t == "text":
                        text_parts.append(ev["text"])
                        await emit({"type": "text", "text": ev["text"]})
                    elif t == "tool_call":
                        tool_calls.append({"id": ev["id"], "name": ev["name"], "input": ev.get("input") or {}})
                        await emit({"type": "tool_call_start", "id": ev["id"], "name": ev["name"]})
                    elif t == "model":
                        model = ev.get("model") or {}
                    elif t == "error":
                        raise BridgeError(ev.get("message") or "Unknown Copilot error")
        except httpx.ConnectError as exc:
            raise BridgeError("VS Code bridge is not reachable - is VS Code open with the extension active?") from exc
        return "".join(text_parts), tool_calls, model

    async def run_turn(self, history, user_text, system, tools: list[Tool], ctx: ToolContext, emit: Emit) -> TurnResult:
        messages: list[dict[str, Any]] = list(history) + [{"role": "user", "content": [{"type": "text", "text": user_text}]}]
        tool_defs = [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]
        final_text, stop = "", "end_turn"
        announced = False
        async with self._client() as client:
            for _ in range(self.cfg.max_tool_iterations):
                body = {"model": self.cfg.model, "system": system, "messages": messages, "tools": tool_defs}
                text, calls, model = await self._call(client, body, emit)
                if model and not announced:
                    await emit({"type": "status", "text": f"Copilot model: {model.get('name')} ({model.get('family')})"})
                    announced = True
                content: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
                content += [{"type": "tool_call", **c} for c in calls]
                messages.append({"role": "assistant", "content": content})
                if text:
                    final_text = text
                if not calls:
                    break

                async def _exec(c):
                    await emit({"type": "tool_call", "id": c["id"], "name": c["name"], "input": c["input"]})
                    result, is_err = await run_tool(c["name"], c["input"], ctx)
                    result = _cap(result)
                    await emit({"type": "tool_result", "id": c["id"], "name": c["name"], "is_error": is_err,
                                "preview": result[:1500], "size": len(result)})
                    log.info("ai.tool", tool=c["name"], is_error=is_err, size=len(result), user=ctx.user.username)
                    return {"type": "tool_result", "id": c["id"], "content": result, "is_error": is_err}

                results = await asyncio.gather(*(_exec(c) for c in calls))
                messages.append({"role": "user", "content": list(results)})
            else:
                stop = "max_iterations"
                await emit({"type": "error", "text": f"Stopped after {self.cfg.max_tool_iterations} tool iterations."})
        return TurnResult(messages=messages, final_text=final_text, stop_reason=stop)
