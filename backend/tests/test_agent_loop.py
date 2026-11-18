"""The Claude tool-use loop, with the API stream faked (no network / API key needed)."""

import asyncio
from types import SimpleNamespace

from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from app.ai.providers.anthropic_provider import AnthropicProvider
from app.ai.tools import TOOLS, ToolContext
from app.services.app_settings import LLMConfig


class FakeStream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for b in self.message.content:
                if b.type == "text":
                    yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=b.text))
        return gen()

    async def get_final_message(self):
        return self.message


def _msg(content, stop):
    return Message.model_construct(id="m", type="message", role="assistant", model="claude-opus-5-5",
                                   content=content, stop_reason=stop, stop_sequence=None,
                                   usage=Usage.model_construct(input_tokens=10, output_tokens=5))


def test_tool_loop_appends_history_correctly():
    cfg = LLMConfig(provider="anthropic", model="claude-opus-5-5", effort="high", max_tokens=1000,
                    api_key="sk-test", base_url=None, fallbacks=True, max_tool_iterations=5)
    p = AnthropicProvider(cfg)
    responses = [
        _msg([TextBlock.model_construct(type="text", text="Checking."),
              ToolUseBlock.model_construct(type="tool_use", id="t1", name="list_connections", input={}),
              ToolUseBlock.model_construct(type="tool_use", id="t2", name="jenkins_get_builds", input={})],
             "tool_use"),
        _msg([TextBlock.model_construct(type="text", text="Done.")], "end_turn"),
    ]
    calls = []

    def fake_stream(messages, system, tools):
        calls.append(len(messages))
        return FakeStream(responses[len(calls) - 1])

    p._stream = fake_stream
    events = []

    async def emit(ev):
        events.append(ev)

    from app.db import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        ctx = ToolContext(db=db, user=SimpleNamespace(username="tester"))
        res = asyncio.run(p.run_turn([], "what is failing?", "sys", TOOLS, ctx, emit))

    roles = [m["role"] for m in res.messages]
    assert roles == ["user", "assistant", "user", "assistant"]
    tool_results = res.messages[2]["content"]
    assert [r["tool_use_id"] for r in tool_results] == ["t1", "t2"]  # both results in ONE user message
    assert tool_results[1]["is_error"] and "missing required field 'job'" in tool_results[1]["content"]
    assert res.final_text == "Done." and res.stop_reason == "end_turn"
    assert any(e["type"] == "tool_result" for e in events)
