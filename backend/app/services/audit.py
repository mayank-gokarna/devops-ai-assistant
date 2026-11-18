"""Audit trail: who did what, persisted to the DB and emitted as structured logs."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..db import AuditEvent
from ..logging_config import get_logger, redact_processor

log = get_logger("audit")


def record(db: Session, actor: str, action: str, target: str | None = None, **details: Any) -> None:
    safe = redact_processor(None, "", dict(details))
    db.add(AuditEvent(actor=actor, action=action, target=target, details=safe))
    db.commit()
    log.info("audit", actor=actor, action=action, target=target, **safe)
