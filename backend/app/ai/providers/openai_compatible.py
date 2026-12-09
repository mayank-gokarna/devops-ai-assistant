"""Generic provider for self-hosted / other models exposing an OpenAI-style ``/chat/completions``
endpoint with function calling (e.g. Ollama, vLLM, LM Studio, LiteLLM gateways).

Useful for air-gapped environments. Tool-calling quality depends heavily on the model.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from ...logging_config import get_logger
from ..tools import Tool, ToolContext, run_tool
from .base import Emit, LLMProvider, TurnResult

log = get_logger(__name__)


class OpenAICompatibleProvider(LLMProvider):
    name = "openai_compatible"

    def _client(self) -> httpx.AsyncClient:
        if not self.cfg.base_url:
            raise ValueError("Set a Base URL (e.g. http://localhost:11434/v1) for the openai_compatible provider")
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        return httpx.AsyncClient(base_url=self.cfg.base_url.rstrip("/"), headers=headers, timeout=300)

    async def check(self) -> str:
        async with self._client() as c:
            r = await c.get("/models")
            r.raise_for_status()
            ids = [m.get("id") for m in r.json().get("data", [])]
        return f"OK - endpoint reachable; models: {', '.join(ids[:10]) or 'n/a'}"

    async def run_turn(self, history, user_text, system, tools: list[Tool], ctx: ToolContext, emit: Emit) -> TurnResult:
        messages: list[dict[str, Any]] = list(history) + [{"role": "user", "content": user_text}]
        fn_tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                       "parameters": t.input_schema}} for t in tools]
        final_text, stop = "", "stop"
        async with self._client() as c:
            for _ in range(self.cfg.max_tool_iterations):
                body = {"model": self.cfg.model, "messages": [{"role": "system", "content": system}, *messages],
                        "max_tokens": min(self.cfg.max_tokens, 16000)}
                if fn_tools:  # some servers reject an empty tools list
                    body["tools"] = fn_tools
                r = await c.post("/chat/completions", json=body)
                if r.status_code >= 400:
                    raise RuntimeError(f"LLM endpoint error {r.status_code}: {r.text[:300]}")
                choice = r.json()["choices"][0]
                msg = choice["message"]
                stop = choice.get("finish_reason") or "stop"
                messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
                if msg.get("content"):
                    final_text = msg["content"]
                    await emit({"type": "text", "text": msg["content"]})
                calls = msg.get("tool_calls") or []
                if not calls:
                    break

                async def _exec(call):
                    fn = call["function"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = None
                    await emit({"type": "tool_call", "id": call["id"], "name": fn["name"], "input": args})
                    text, is_err = await run_tool(fn["name"], args, ctx)
                    await emit({"type": "tool_result", "id": call["id"], "name": fn["name"], "is_error": is_err,
                                "preview": text[:1500], "size": len(text)})
                    return {"role": "tool", "tool_call_id": call["id"], "content": text}

                messages.extend(await asyncio.gather(*(_exec(c_) for c_ in calls)))
            else:
                stop = "max_iterations"
                await emit({"type": "error", "text": "Stopped after too many tool iterations."})
        return TurnResult(messages=messages, final_text=final_text, stop_reason=stop)
