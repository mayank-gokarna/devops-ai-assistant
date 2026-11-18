"""Authentication (JWT bearer tokens) and role-based access control."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from enum import Enum

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import User, get_db
from .crypto import jwt_secret

_ITERATIONS = 390_000
_bearer = HTTPBearer(auto_error=False)


class Role(str, Enum):
    viewer = "viewer"
    operator = "operator"
    admin = "admin"


class Perm(str, Enum):
    VIEW = "view"  # dashboards, jobs, logs, commits, apps
    CHAT = "chat"  # use the AI assistant
    APPROVE_ACTIONS = "approve_actions"  # approve/reject proposed state-changing actions
    MANAGE_INTEGRATIONS = "manage_integrations"  # create/edit connections + AI model settings
    MANAGE_USERS = "manage_users"
    VIEW_AUDIT = "view_audit"


ROLE_PERMISSIONS: dict[Role, set[Perm]] = {
    Role.viewer: {Perm.VIEW, Perm.CHAT},
    Role.operator: {Perm.VIEW, Perm.CHAT, Perm.APPROVE_ACTIONS, Perm.VIEW_AUDIT},
    Role.admin: set(Perm),
}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "iat": now,
        "exp": now + timedelta(minutes=get_settings().jwt_ttl_minutes),
    }
    return jwt.encode(payload, jwt_secret(), algorithm="HS256")


def permissions_for(role: str) -> set[Perm]:
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return set()


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    try:
        payload = jwt.decode(creds.credentials, jwt_secret(), algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from exc
    user = db.scalar(select(User).where(User.id == int(payload["sub"])))
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User disabled or not found")
    return user


def require(perm: Perm):
    """FastAPI dependency factory: ``Depends(require(Perm.VIEW))``."""

    def _dep(user: User = Depends(get_current_user)) -> User:
        if perm not in permissions_for(user.role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role '{user.role}' lacks permission '{perm.value}'")
        return user

    return _dep
