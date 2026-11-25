"""Integrations tab: manage Jenkins / Git / Argo CD connections and the AI model settings."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.providers import PROVIDERS, get_provider
from ..ai.providers.anthropic_provider import friendly_error
from ..config import get_settings
from ..db import Connection, User, get_db, utcnow
from ..integrations.base import ConnectionConfig, IntegrationError, filter_sso_cookies
from ..integrations.registry import KIND_METADATA, REGISTRY
from ..security.auth import Perm, permissions_for, require
from ..security.crypto import decrypt, encrypt, mask
from ..services import app_settings, audit
from ..services.connections import to_config

router = APIRouter(prefix="/api", tags=["integrations"])


def conn_out(c: Connection) -> dict[str, Any]:
    secret = None
    try:
        secret = decrypt(c.secret_encrypted)
    except RuntimeError:
        pass
    return {
        "id": c.id, "name": c.name, "kind": c.kind, "base_url": c.base_url, "username": c.username,
        "secret_masked": mask(secret), "secret_set": bool(c.secret_encrypted), "verify_ssl": c.verify_ssl,
        "sso_cookie_set": bool(c.cookie_encrypted),
        "options": c.options or {}, "enabled": c.enabled, "last_test_ok": c.last_test_ok,
        "last_test_message": c.last_test_message,
        "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
    }


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    kind: Literal["jenkins", "github", "gitlab", "argocd", "aws", "jira", "jfrog"]
    base_url: str = Field(default="", max_length=512)
    username: str | None = None
    secret: str | None = Field(default=None, description="Token. Omit/empty on update to keep the stored one.")
    verify_ssl: bool = True
    options: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    sso_cookie: str | None = Field(default=None, max_length=32000,
                                   description="Browser Cookie header for an SSO proxy. Omit to keep the stored one.")
    clear_sso_cookie: bool = False

    @field_validator("sso_cookie")
    @classmethod
    def _cookie(cls, v: str | None) -> str | None:
        if not v or not v.strip():
            return None
        kept = filter_sso_cookies(v)
        if not kept:
            raise ValueError("No AWSELBAuthSessionCookie-* cookie found. Copy the whole 'Cookie' request header "
                             "from your browser's developer tools (Network tab) after signing in.")
        return kept

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str, info) -> str:
        v = v.strip().rstrip("/")
        if info.data.get("kind") == "aws":
            return "aws://"  # AWS has no URL; region etc. live in options
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v


@router.get("/integrations/kinds")
def kinds(_: User = Depends(require(Perm.VIEW))):
    return KIND_METADATA


@router.get("/connections")
def list_connections(user: User = Depends(require(Perm.VIEW)), db: Session = Depends(get_db)):
    rows = db.scalars(select(Connection).order_by(Connection.kind, Connection.name)).all()
    out = [conn_out(c) for c in rows]
    if Perm.MANAGE_INTEGRATIONS not in permissions_for(user.role):
        for o in out:  # non-admins only need names/kinds for selectors
            o.pop("username", None)
            o.pop("secret_masked", None)
    return out


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionIn, admin: User = Depends(require(Perm.MANAGE_INTEGRATIONS)),
                      db: Session = Depends(get_db)):
    if db.scalar(select(Connection).where(Connection.name == body.name)):
        raise HTTPException(409, f"A connection named '{body.name}' already exists")
    c = Connection(name=body.name, kind=body.kind, base_url=body.base_url, username=body.username or None,
                   secret_encrypted=encrypt(body.secret), verify_ssl=body.verify_ssl, options=body.options,
                   enabled=body.enabled, cookie_encrypted=encrypt(body.sso_cookie))
    db.add(c)
    db.commit()
    audit.record(db, admin.username, "connection.created", c.name, kind=c.kind, url=c.base_url,
                 sso_cookie=bool(body.sso_cookie))
    return conn_out(c)


@router.put("/connections/{conn_id}")
def update_connection(conn_id: int, body: ConnectionIn, admin: User = Depends(require(Perm.MANAGE_INTEGRATIONS)),
                      db: Session = Depends(get_db)):
    c = db.get(Connection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    c.name, c.kind, c.base_url = body.name, body.kind, body.base_url
    c.username, c.verify_ssl, c.options, c.enabled = body.username or None, body.verify_ssl, body.options, body.enabled
    if body.secret:
        c.secret_encrypted = encrypt(body.secret)
    if body.clear_sso_cookie:
        c.cookie_encrypted = None
    elif body.sso_cookie:
        c.cookie_encrypted = encrypt(body.sso_cookie)
    c.last_test_ok = None
    db.commit()
    audit.record(db, admin.username, "connection.updated", c.name, secret_changed=bool(body.secret),
                 sso_cookie_changed=bool(body.sso_cookie or body.clear_sso_cookie))
    return conn_out(c)


@router.delete("/connections/{conn_id}", status_code=204)
def delete_connection(conn_id: int, admin: User = Depends(require(Perm.MANAGE_INTEGRATIONS)),
                      db: Session = Depends(get_db)):
    c = db.get(Connection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    db.delete(c)
    db.commit()
    audit.record(db, admin.username, "connection.deleted", c.name)


async def _test(cfg: ConnectionConfig) -> tuple[bool, str]:
    cls = REGISTRY[cfg.kind]
    try:
        async with cls(cfg) as client:
            return True, await client.test_connection()
    except IntegrationError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


@router.post("/connections/{conn_id}/test")
async def test_saved(conn_id: int, admin: User = Depends(require(Perm.MANAGE_INTEGRATIONS)),
                     db: Session = Depends(get_db)):
    c = db.get(Connection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    ok, msg = await _test(to_config(c))
    c.last_test_ok, c.last_test_message, c.last_tested_at = ok, msg, utcnow()
    db.commit()
    audit.record(db, admin.username, "connection.tested", c.name, ok=ok)
    return {"ok": ok, "message": msg}


@router.post("/connections/test")
async def test_unsaved(body: ConnectionIn, conn_id: int | None = None,
                       _: User = Depends(require(Perm.MANAGE_INTEGRATIONS)), db: Session = Depends(get_db)):
    """Test form values before saving. If editing and the secret is blank, the stored secret is used."""
    secret, cookie = body.secret, body.sso_cookie
    existing = db.get(Connection, conn_id) if conn_id else None
    if existing:
        secret = secret or decrypt(existing.secret_encrypted)
        if not cookie and not body.clear_sso_cookie:
            cookie = decrypt(existing.cookie_encrypted)
    ok, msg = await _test(ConnectionConfig(name=body.name, kind=body.kind, base_url=body.base_url,
                                           username=body.username, secret=secret, verify_ssl=body.verify_ssl,
                                           options=body.options, sso_cookie=cookie))
    return {"ok": ok, "message": msg}


# --- AI model settings ----------------------------------------------------------------------------
class LLMSettingsIn(BaseModel):
    provider: str
    model: str = Field(min_length=1, max_length=128)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    max_tokens: int = Field(default=32000, ge=1024, le=128000)
    base_url: str | None = None
    api_key: str | None = None  # blank = keep current
    clear_api_key: bool = False
    fallbacks: bool = True


@router.get("/settings/llm")
def get_llm(_: User = Depends(require(Perm.VIEW)), db: Session = Depends(get_db)):
    return {**app_settings.public_llm_config(db), "providers": list(PROVIDERS),
            "suggested_models": {
                "anthropic": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"],
                "openai_compatible": ["llama3.1:70b", "qwen2.5:32b"],
                "vscode_lm": ["auto", "claude-sonnet-4", "gpt-4.1", "gpt-4o"],
            },
            "allow_write_actions": get_settings().allow_write_actions}


@router.put("/settings/llm")
def put_llm(body: LLMSettingsIn, admin: User = Depends(require(Perm.MANAGE_INTEGRATIONS)),
            db: Session = Depends(get_db)):
    if body.provider not in PROVIDERS:
        raise HTTPException(400, f"Unknown provider. Available: {list(PROVIDERS)}")
    for key, val in (("llm_provider", body.provider), ("llm_model", body.model.strip()), ("llm_effort", body.effort),
                     ("llm_max_tokens", body.max_tokens), ("llm_base_url", (body.base_url or "").strip() or None),
                     ("llm_fallbacks", body.fallbacks)):
        app_settings.set_value(db, key, val)
    if body.clear_api_key:
        app_settings.set_value(db, "llm_api_key", None)
    elif body.api_key:
        app_settings.set_value(db, "llm_api_key", body.api_key.strip())
    audit.record(db, admin.username, "settings.llm_updated", body.provider, model=body.model,
                 api_key_changed=bool(body.api_key or body.clear_api_key))
    return app_settings.public_llm_config(db)


@router.post("/settings/llm/test")
async def test_llm(_: User = Depends(require(Perm.MANAGE_INTEGRATIONS)), db: Session = Depends(get_db)):
    try:
        return {"ok": True, "message": await get_provider(app_settings.get_llm_config(db)).check()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": friendly_error(exc)}
