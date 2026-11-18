"""Provider interface for the agent loop."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ...services.app_settings import LLMConfig
from ..tools import Tool, ToolContext

# emit({"type": "text"|"thinking"|"tool_call"|"tool_result"|"status"|"error", ...})
Emit = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class TurnResult:
    messages: list[Any]  # provider-native history, to be persisted and replayed next turn
    final_text: str
    stop_reason: str
    usage: dict[str, int] = field(default_factory=dict)


class LLMProvider(ABC):
    name: str = ""

    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg

    @abstractmethod
    async def run_turn(self, history: list[Any], user_text: str, system: str, tools: list[Tool],
                       ctx: ToolContext, emit: Emit) -> TurnResult:
        """Run one user turn to completion (including any tool-use loop)."""

    async def check(self) -> str:
        """Lightweight connectivity/credential test for the settings page."""
        raise NotImplementedError
