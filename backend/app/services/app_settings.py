"""Runtime-editable settings (stored in DB, falling back to environment defaults)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import AppSetting
from ..security.crypto import decrypt, encrypt, mask

LLM_KEYS = ("llm_provider", "llm_model", "llm_effort", "llm_max_tokens", "llm_base_url", "llm_fallbacks")
SECRET_KEYS = ("llm_api_key",)


@dataclass
class LLMConfig:
    provider: str
    model: str
    effort: str
    max_tokens: int
    api_key: str | None
    base_url: str | None
    fallbacks: bool
    max_tool_iterations: int


def _get(db: Session, key: str) -> Any:
    row = db.get(AppSetting, key)
    if row is None:
        return None
    return decrypt(row.value) if row.is_secret else row.value


def set_value(db: Session, key: str, value: Any) -> None:
    secret = key in SECRET_KEYS
    row = db.get(AppSetting, key)
    stored = encrypt(value) if secret else value
    if row is None:
        db.add(AppSetting(key=key, value=stored, is_secret=secret))
    else:
        row.value, row.is_secret = stored, secret
    db.commit()


def get_llm_config(db: Session) -> LLMConfig:
    s = get_settings()
    fb = _get(db, "llm_fallbacks")
    return LLMConfig(
        provider=_get(db, "llm_provider") or s.llm_provider,
        model=_get(db, "llm_model") or s.llm_model,
        effort=_get(db, "llm_effort") or s.llm_effort,
        max_tokens=int(_get(db, "llm_max_tokens") or s.llm_max_tokens),
        api_key=_get(db, "llm_api_key") or s.anthropic_api_key,
        base_url=_get(db, "llm_base_url") or None,
        fallbacks=True if fb is None else bool(fb),
        max_tool_iterations=s.llm_max_tool_iterations,
    )


def public_llm_config(db: Session) -> dict[str, Any]:
    c = get_llm_config(db)
    return {
        "provider": c.provider, "model": c.model, "effort": c.effort, "max_tokens": c.max_tokens,
        "base_url": c.base_url, "fallbacks": c.fallbacks,
        "api_key_masked": mask(c.api_key), "api_key_set": bool(c.api_key),
        "api_key_source": "ui" if _get(db, "llm_api_key") else ("env" if c.api_key else None),
    }
