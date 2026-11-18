"""Action approvals and audit log."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import ActionRequest, AuditEvent, User, get_db
from ..integrations.base import IntegrationError
from ..security.auth import Perm, require
from ..services import actions as action_service

router = APIRouter(prefix="/api", tags=["admin"])


def action_out(a: ActionRequest) -> dict[str, Any]:
    return {"id": a.id, "action_type": a.action_type, "connection": a.connection_name, "params": a.params,
            "rationale": a.rationale, "status": a.status, "requested_by": a.requested_by,
            "decided_by": a.decided_by, "result": a.result, "created_at": a.created_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None}


@router.get("/actions")
def list_actions(_: User = Depends(require(Perm.VIEW)), db: Session = Depends(get_db)):
    rows = db.scalars(select(ActionRequest).order_by(ActionRequest.id.desc()).limit(200))
    return {"allow_write_actions": get_settings().allow_write_actions,
            "available": {k: v[3] for k, v in action_service.ACTIONS.items()},
            "items": [action_out(a) for a in rows]}


class DecisionIn(BaseModel):
    approve: bool


@router.post("/actions/{action_id}/decision")
async def decide(action_id: int, body: DecisionIn, user: User = Depends(require(Perm.APPROVE_ACTIONS)),
                 db: Session = Depends(get_db)):
    a = db.get(ActionRequest, action_id)
    if not a:
        raise HTTPException(404, "Action not found")
    try:
        return action_out(await action_service.decide(db, a, user, body.approve))
    except IntegrationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/audit")
def audit_log(limit: int = 300, action: str | None = None, _: User = Depends(require(Perm.VIEW_AUDIT)),
              db: Session = Depends(get_db)):
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 1000))
    if action:
        q = q.where(AuditEvent.action.like(f"{action}%"))
    return [{"id": e.id, "ts": e.ts.isoformat(), "actor": e.actor, "action": e.action, "target": e.target,
             "details": e.details} for e in db.scalars(q)]
