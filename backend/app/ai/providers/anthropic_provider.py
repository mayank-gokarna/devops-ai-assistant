"""Claude (Anthropic API) provider: streaming manual tool-use loop.

Design notes
- The loop runs in this server (not Managed Agents) because every tool talks to the user's internal
  Jenkins / Git / Argo CD with locally stored credentials.
- History is append-only: the assistant's full ``content`` (thinking blocks included) is stored and
  replayed unchanged, which preserved thinking and prompt caching both rely on.
- Top-level automatic prompt caching; tools + system prompt are static so the prefix is reused.
- Adaptive thinking + configurable effort; server-side refusal fallbacks on models that support them.
"""

from __future__ import annotations

import asyncio
from typing import Any

import anthropic

from ...logging_config import get_logger
from ..tools import Tool, ToolContext, run_tool
from .base import Emit, LLMProvider, TurnResult

log = get_logger(__name__)

# Older models that don't take adaptive thinking / effort.
_LEGACY_PREFIXES = ("claude-3", "claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5", "claude-opus-4-1",
                    "claude-opus-4-0", "claude-sonnet-4-0", "claude-opus-4-2", "claude-sonnet-4-2")
# Models supporting server-side refusal fallbacks (fallbacks: "default").
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1",
                    "claude-mythos-5-2", "claude-mythos-5-1", "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_MAX_JSON_RETRIES = 2


def _dump(block: Any) -> dict[str, Any]:
    return block.model_dump(mode="json", exclude_none=True) if hasattr(block, "model_dump") else block


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, cfg):
        super().__init__(cfg)
        kw: dict[str, Any] = {"max_retries": 3}
        if cfg.api_key:
            kw["api_key"] = cfg.api_key  # else SDK resolves ANTHROPIC_API_KEY / `ant auth login` profile
        if cfg.base_url:
            kw["base_url"] = cfg.base_url  # e.g. an internal gateway that proxies the Anthropic API
        self.client = anthropic.AsyncAnthropic(**kw)

    async def check(self) -> str:
        m = await self.client.models.retrieve(self.cfg.model)
        return f"OK - model {m.id} ({m.display_name}) is available"

    def _tool_defs(self, tools: list[Tool]) -> list[dict[str, Any]]:
        # eager_input_streaming: tool inputs stream as generated; we validate them before running.
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema,
                 "eager_input_streaming": True} for t in tools]

    def _stream(self, messages: list[Any], system: str, tools: list[Tool]):
        model = self.cfg.model
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=self.cfg.max_tokens,
            system=system,
            messages=messages,
            cache_control={"type": "ephemeral"},
        )
        if tools:  # the supervisor and synthesizer agents run without tools
            kwargs["tools"] = self._tool_defs(tools)
        if not model.startswith(_LEGACY_PREFIXES):
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
            kwargs["output_config"] = {"effort": self.cfg.effort}
        if self.cfg.fallbacks and model in _FALLBACK_MODELS:
            return self.client.beta.messages.stream(betas=[_FALLBACK_BETA], fallbacks="default", **kwargs)
        return self.client.messages.stream(**kwargs)

    async def run_turn(self, history, user_text, system, tools, ctx: ToolContext, emit: Emit) -> TurnResult:
        messages: list[Any] = list(history) + [{"role": "user", "content": user_text}]
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}
        final_text_parts: list[str] = []
        json_retries = 0
        stop_reason = "end_turn"

        for iteration in range(self.cfg.max_tool_iterations):
            try:
                async with self._stream(messages, system, tools) as stream:
                    async for event in stream:
                        if event.type == "content_block_delta":
                            d = event.delta
                            if d.type == "text_delta":
                                await emit({"type": "text", "text": d.text})
                            elif d.type == "thinking_delta" and d.thinking:
                                await emit({"type": "thinking", "text": d.thinking})
                        elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                            await emit({"type": "tool_call_start", "id": event.content_block.id,
                                        "name": event.content_block.name})
                    response = await stream.get_final_message()
                json_retries = 0
            except ValueError:
                # Streamed tool input that could not be parsed at all - re-issue the turn (bounded).
                json_retries += 1
                if json_retries > _MAX_JSON_RETRIES:
                    raise
                await emit({"type": "status", "text": "Model produced malformed tool input; retrying..."})
                continue

            for k in usage:
                usage[k] += getattr(response.usage, k, 0) or 0
            stop_reason = response.stop_reason or "end_turn"
            content = [_dump(b) for b in response.content]
            messages.append({"role": "assistant", "content": content})
            final_text_parts = [b.text for b in response.content if b.type == "text"]

            if any(b.type == "fallback" for b in response.content):
                await emit({"type": "status", "text": f"Served by fallback model {response.model}"})

            if stop_reason == "pause_turn":
                continue
            if stop_reason == "refusal":
                cat = getattr(getattr(response, "stop_details", None), "category", None)
                await emit({"type": "error", "text": f"The model declined this request (category: {cat})."})
                break
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if not tool_uses:
                break
            if stop_reason == "max_tokens":
                await emit({"type": "error", "text": "Response hit max_tokens mid tool call; increase max tokens in AI settings."})
                break

            async def _exec(b):
                await emit({"type": "tool_call", "id": b.id, "name": b.name, "input": b.input})
                text, is_error = await run_tool(b.name, b.input, ctx)
                await emit({"type": "tool_result", "id": b.id, "name": b.name, "is_error": is_error,
                            "preview": text[:1500], "size": len(text)})
                log.info("ai.tool", tool=b.name, is_error=is_error, size=len(text), user=ctx.user.username)
                return {"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": is_error}

            results = await asyncio.gather(*(_exec(b) for b in tool_uses))
            # All tool results go back in ONE user message.
            messages.append({"role": "user", "content": list(results)})
        else:
            await emit({"type": "error", "text": f"Stopped after {self.cfg.max_tool_iterations} tool iterations."})
            stop_reason = "max_iterations"

        log.info("ai.turn", model=self.cfg.model, stop_reason=stop_reason, **usage)
        return TurnResult(messages=messages, final_text="".join(final_text_parts), stop_reason=stop_reason, usage=usage)


def friendly_error(exc: Exception) -> str:
    """Map SDK exceptions (most specific first) to user-facing messages."""
    from .vscode_bridge import BridgeError

    if isinstance(exc, BridgeError):
        return str(exc)
    if isinstance(exc, TypeError) and "authentication method" in str(exc):
        return "No Anthropic API key is set. Add one under Integrations -> AI Model, or set ANTHROPIC_API_KEY."
    if isinstance(exc, anthropic.AuthenticationError):
        return "Anthropic API key is invalid. Update it under Integrations -> AI Model."
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "The API key lacks permission for this model."
    if isinstance(exc, anthropic.NotFoundError):
        return "Model not found - check the model ID under Integrations -> AI Model."
    if isinstance(exc, anthropic.RateLimitError):
        return "Rate limited by the Anthropic API. Please retry shortly."
    if isinstance(exc, anthropic.BadRequestError):
        return f"Request rejected by the API: {exc.message}"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Anthropic API error {exc.status_code}: {exc.message}"
    if isinstance(exc, anthropic.APIConnectionError):
        return "Could not reach the Anthropic API (network/proxy?)."
    return f"{type(exc).__name__}: {exc}"
