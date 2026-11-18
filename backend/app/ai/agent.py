"""Chat orchestration: load session, run one turn through the configured provider, persist."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..db import ChatSession, User
from ..logging_config import get_logger
from ..services import audit
from ..services.app_settings import get_llm_config
from .prompts import SYSTEM_PROMPT
from .providers import get_provider
from .providers.anthropic_provider import friendly_error
from .providers.base import Emit
from .tools import TOOLS, ToolContext

log = get_logger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def run_chat_turn(db: Session, session: ChatSession, user: User, text: str, emit: Emit) -> None:
    cfg = get_llm_config(db)
    provider = get_provider(cfg)

    history: list[Any] = list(session.api_messages or [])
    if session.llm_provider and session.llm_provider != cfg.provider:
        # Message formats differ between providers - start a fresh model context, keep the visible transcript.
        history = []
        await emit({"type": "status", "text": "AI provider changed - previous context not carried over."})

    transcript = list(session.transcript or [])
    transcript.append({"role": "user", "text": text, "ts": _now(), "user": user.username})
    if not session.api_messages and session.title == "New investigation":
        session.title = text.strip().splitlines()[0][:80] or session.title

    tool_log: list[dict[str, Any]] = []
    notes: list[str] = []

    async def tracking_emit(ev: dict[str, Any]) -> None:
        if ev["type"] == "tool_call":
            tool_log.append({"id": ev["id"], "name": ev["name"], "input": ev.get("input")})
        elif ev["type"] == "tool_result":
            for t in tool_log:
                if t["id"] == ev["id"]:
                    t.update(is_error=ev["is_error"], preview=ev["preview"][:600], size=ev["size"])
        elif ev["type"] in ("error", "status"):
            notes.append(ev["text"])
        await emit(ev)

    audit.record(db, user.username, "chat.message", session.id, model=cfg.model, chars=len(text))
    await emit({"type": "status", "text": f"Using {cfg.provider}:{cfg.model}"})
    try:
        result = await provider.run_turn(history, text, SYSTEM_PROMPT, TOOLS, ToolContext(db=db, user=user),
                                         tracking_emit)
    except Exception as exc:  # noqa: BLE001 - report any provider failure to the user
        msg = friendly_error(exc)
        log.exception("ai.turn_failed", session=session.id)
        transcript.append({"role": "assistant", "text": "", "error": msg, "tools": tool_log, "ts": _now()})
        session.transcript = transcript
        db.commit()  # model context is NOT advanced on failure, so history stays consistent
        await emit({"type": "error", "text": msg})
        return

    session.api_messages = result.messages
    session.llm_provider = cfg.provider
    transcript.append({"role": "assistant", "text": result.final_text, "tools": tool_log, "notes": notes,
                       "model": cfg.model, "usage": result.usage, "ts": _now()})
    session.transcript = transcript
    db.commit()
    await emit({"type": "done", "stop_reason": result.stop_reason, "usage": result.usage})
