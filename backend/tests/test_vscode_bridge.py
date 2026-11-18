"""VS Code / Copilot bridge provider against a fake bridge (no VS Code needed)."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.ai.providers.vscode_bridge import BridgeError, VSCodeBridgeProvider
from app.ai.tools import TOOLS, ToolContext
from app.services.app_settings import LLMConfig


def _cfg(model="auto"):
    return LLMConfig(provider="vscode_lm", model=model, effort="high", max_tokens=8000, api_key=None,
                     base_url=None, fallbacks=False, max_tool_iterations=5)


def _ndjson(*events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


def test_missing_bridge_file_gives_clear_error(tmp_path):
    p = VSCodeBridgeProvider(_cfg(), bridge_file=tmp_path / "nope.json")
    with pytest.raises(BridgeError, match="Install the 'DevOps AI Assistant"):
        asyncio.run(p.check())


def test_tool_loop_through_bridge(tmp_path):
    bridge = tmp_path / "bridge.json"
    bridge.write_text(json.dumps({"url": "http://bridge", "token": "t0ken"}))
    seen = []

    def handler(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer t0ken"
        body = json.loads(req.content)
        seen.append(body)
        if len(seen) == 1:
            assert body["system"] == "sys" and body["tools"] and body["model"] == "auto"
            return httpx.Response(200, text=_ndjson(
                {"type": "model", "model": {"name": "Claude Sonnet", "family": "claude-sonnet-4"}},
                {"type": "text", "text": "Looking."},
                {"type": "tool_call", "id": "c1", "name": "list_connections", "input": {}},
                {"type": "done"}))
        # second call must carry the assistant tool call and the tool result back
        assert body["messages"][1]["content"][1] == {"type": "tool_call", "id": "c1", "name": "list_connections", "input": {}}
        assert body["messages"][2]["content"][0]["type"] == "tool_result"
        return httpx.Response(200, text=_ndjson({"type": "text", "text": "No connections."}, {"type": "done"}))

    p = VSCodeBridgeProvider(_cfg(), bridge_file=bridge)
    url, token = p._endpoint()
    p._client = lambda: httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}"},
                                          transport=httpx.MockTransport(handler))
    events = []

    async def emit(ev):
        events.append(ev)

    from app.db import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        res = asyncio.run(p.run_turn([], "hi", "sys", TOOLS, ToolContext(db=db, user=SimpleNamespace(username="t")), emit))
    assert res.final_text == "No connections."
    assert [m["role"] for m in res.messages] == ["user", "assistant", "user", "assistant"]
    assert any(e["type"] == "status" and "claude-sonnet-4" in e["text"] for e in events)


def test_bridge_error_event_is_raised(tmp_path):
    bridge = tmp_path / "bridge.json"
    bridge.write_text(json.dumps({"url": "http://bridge", "token": "x"}))
    p = VSCodeBridgeProvider(_cfg(), bridge_file=bridge)
    p._client = lambda: httpx.AsyncClient(base_url="http://bridge", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=_ndjson({"type": "error", "message": "No Copilot models"}))))

    async def emit(_):
        pass

    with pytest.raises(BridgeError, match="No Copilot models"):
        asyncio.run(p.run_turn([], "hi", "sys", [], ToolContext(db=None, user=SimpleNamespace(username="t")), emit))
