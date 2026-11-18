"""Human-in-the-loop action approvals.

Nothing state-changing ever runs automatically. The AI (or a user) can only *propose* an action,
which is stored as ``pending``. An operator/admin must approve it in the UI, AND the server must be
started with ``DEVOPS_ALLOW_WRITE_ACTIONS=true``; otherwise approval is recorded as ``blocked``.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import ActionRequest, User, utcnow
from ..integrations.base import IntegrationError
from . import audit
from .connections import open_client

ActionHandler = Callable[[Any, dict[str, Any]], Awaitable[str]]


async def _jenkins_trigger(client, p):
    return await client.trigger_build(p["job"], p.get("parameters"))


async def _argocd_sync(client, p):
    return await client.sync_app(p["app"], p.get("revision"), bool(p.get("prune", False)))


# action_type -> (connection kind, required params, handler, description)
ACTIONS: dict[str, tuple[str, list[str], ActionHandler, str]] = {
    "jenkins.trigger_build": ("jenkins", ["job"], _jenkins_trigger, "Trigger (re-run) a Jenkins job"),
    "argocd.sync": ("argocd", ["app"], _argocd_sync, "Sync an Argo CD application"),
}


def propose(db: Session, action_type: str, connection: str | None, params: dict[str, Any], rationale: str,
            requested_by: str) -> ActionRequest:
    if action_type not in ACTIONS:
        raise IntegrationError(f"Unknown action '{action_type}'. Allowed: {', '.join(ACTIONS)}")
    kind, required, _, _ = ACTIONS[action_type]
    missing = [r for r in required if not params.get(r)]
    if missing:
        raise IntegrationError(f"Missing parameters for {action_type}: {missing}")
    from .connections import find_connection

    conn = find_connection(db, kind, connection)
    req = ActionRequest(action_type=action_type, connection_name=conn.name, params=params,
                        rationale=rationale[:4000], requested_by=requested_by)
    db.add(req)
    db.commit()
    audit.record(db, requested_by, "action.proposed", f"{action_type}#{req.id}", params=params)
    return req


async def decide(db: Session, req: ActionRequest, user: User, approve: bool) -> ActionRequest:
    if req.status != "pending":
        raise IntegrationError(f"Action #{req.id} is already {req.status}")
    req.decided_by, req.decided_at = user.username, utcnow()
    if not approve:
        req.status = "rejected"
        db.commit()
        audit.record(db, user.username, "action.rejected", f"{req.action_type}#{req.id}")
        return req
    if not get_settings().allow_write_actions:
        req.status = "blocked"
        req.result = ("Approved, but not executed: write actions are disabled on this server "
                      "(set DEVOPS_ALLOW_WRITE_ACTIONS=true to enable).")
        db.commit()
        audit.record(db, user.username, "action.blocked", f"{req.action_type}#{req.id}")
        return req
    kind, _, handler, _ = ACTIONS[req.action_type]
    try:
        async with open_client(db, kind, req.connection_name) as client:
            req.result = await handler(client, req.params)
        req.status = "executed"
    except Exception as exc:  # noqa: BLE001 - surface any failure to the approver
        req.status, req.result = "failed", str(exc)
    db.commit()
    audit.record(db, user.username, f"action.{req.status}", f"{req.action_type}#{req.id}", result=req.result)
    return req
