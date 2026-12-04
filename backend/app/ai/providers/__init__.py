"""LLM providers. Select with the ``llm_provider`` setting (UI: Integrations -> AI Model)."""

from __future__ import annotations

from ...services.app_settings import LLMConfig
from .anthropic_provider import AnthropicProvider
from .base import LLMProvider
from .openai_compatible import OpenAICompatibleProvider
from .vscode_bridge import VSCodeBridgeProvider

PROVIDERS: dict[str, type[LLMProvider]] = {
    "anthropic": AnthropicProvider,
    "openai_compatible": OpenAICompatibleProvider,
    "vscode_lm": VSCodeBridgeProvider,
}


def get_provider(cfg: LLMConfig) -> LLMProvider:
    cls = PROVIDERS.get(cfg.provider)
    if not cls:
        raise ValueError(f"Unknown LLM provider '{cfg.provider}'. Available: {', '.join(PROVIDERS)}")
    return cls(cfg)
