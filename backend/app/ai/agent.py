"""Chat orchestration: load the session, run one turn through the multi-agent graph, persist the result."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..db import ChatSession, User
from ..logging_config import get_logger
from ..services import audit
from ..services.app_settings import get_llm_config
from ..services.connections import list_connection_names
from .multi_agent import run_investigation
from .providers import get_provider
from .providers.anthropic_provider import friendly_error
from .providers.base import Emit
from .tools import ToolContext

log = get_logger(__name__)

# Marks sessions whose stored context is the multi-agent format: plain-text question/answer pairs. Those are
# provider-neutral, so switching the AI provider no longer resets the conversation.
CONTEXT_FORMAT = "multi-agent-v1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def run_chat_turn(db: Session, session: ChatSession, user: User, text: str, emit: Emit) -> None:
    cfg = get_llm_config(db)
    provider = get_provider(cfg)

    history: list[dict[str, str]] = list(session.api_messages or [])
    if history and session.llm_provider != CONTEXT_FORMAT:
        # Saved by the earlier single-agent version (provider-native messages): keep the visible transcript only.
        history = []
        await emit({"type": "status", "text": "Earlier context was saved in an older format and is not carried over."})

    transcript = list(session.transcript or [])
    transcript.append({"role": "user", "text": text, "ts": _now(), "user": user.username})
    if not history and session.title == "New investigation":
        session.title = text.strip().splitlines()[0][:80] or session.title

    # Everything the UI showed live is also saved, so a reloaded session looks the same.
    tool_log: list[dict[str, Any]] = []
    agents: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    notes: list[str] = []

    async def tracking_emit(ev: dict[str, Any]) -> None:
        t = ev["type"]
        if t == "tool_call":
            tool_log.append({"id": ev["id"], "name": ev["name"], "input": ev.get("input"), "agent": ev.get("agent"),
                             "round": ev.get("round")})
        elif t == "tool_result":
            for item in tool_log:
                if item["id"] == ev["id"]:
                    item.update(is_error=ev["is_error"], preview=ev["preview"][:600], size=ev["size"])
        elif t == "plan":
            plans.append({k: ev[k] for k in ("round", "reasoning", "tasks")})
        elif t == "agent_start":
            agents.append({k: ev[k] for k in ("agent", "title", "task", "round")} | {"status": "running"})
        elif t == "agent_done":
            for a in agents:
                if a["agent"] == ev["agent"] and a["round"] == ev["round"]:
                    a.update(status="done", summary=ev["summary"])
        elif t in ("error", "status"):
            notes.append(ev["text"])
        await emit(ev)

    audit.record(db, user.username, "chat.message", session.id, model=cfg.model, chars=len(text))
    await emit({"type": "status", "text": f"Multi-agent mode · {cfg.provider}:{cfg.model}"})
    try:
        state = await run_investigation(text, history, list_connection_names(db), provider,
                                        ToolContext(db=db, user=user), tracking_emit)
    except Exception as exc:  # noqa: BLE001 - report any provider/graph failure to the user
        msg = friendly_error(exc)
        log.exception("ai.turn_failed", session=session.id)
        transcript.append({"role": "assistant", "text": "", "error": msg, "tools": tool_log, "agents": agents,
                           "plans": plans, "ts": _now()})
        session.transcript = transcript
        db.commit()  # conversation context is NOT advanced on failure
        await emit({"type": "error", "text": msg})
        return

    answer = state.get("answer", "")
    usage = state.get("usage", {})
    session.api_messages = [*history, {"role": "user", "content": text}, {"role": "assistant", "content": answer}]
    session.llm_provider = CONTEXT_FORMAT
    transcript.append({"role": "assistant", "text": answer, "tools": tool_log, "agents": agents, "plans": plans,
                       "notes": notes, "model": cfg.model, "usage": usage, "ts": _now()})
    session.transcript = transcript
    db.commit()
    await emit({"type": "done", "stop_reason": "end_turn", "usage": usage})
