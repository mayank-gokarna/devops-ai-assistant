"""Resolve stored connections into live (decrypted) integration clients."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import Connection
from ..integrations.base import BaseIntegration, ConnectionConfig, IntegrationError
from ..integrations.registry import REGISTRY
from ..security.crypto import decrypt

T = TypeVar("T", bound=BaseIntegration)

KIND_GROUPS = {"git": ("github", "gitlab")}


def to_config(conn: Connection) -> ConnectionConfig:
    return ConnectionConfig(
        name=conn.name, kind=conn.kind, base_url=conn.base_url, username=conn.username,
        secret=decrypt(conn.secret_encrypted), verify_ssl=conn.verify_ssl, options=conn.options or {},
        sso_cookie=decrypt(conn.cookie_encrypted),
    )


def find_connection(db: Session, kind: str, name: str | None = None) -> Connection:
    """Find an enabled connection by name, or the first enabled one of ``kind`` ('git' matches github/gitlab)."""
    kinds = KIND_GROUPS.get(kind, (kind,))
    q = select(Connection).where(Connection.kind.in_(kinds), Connection.enabled.is_(True))
    if name:
        conn = db.scalar(q.where(Connection.name == name))
        if not conn:
            raise IntegrationError(f"No enabled {kind} connection named '{name}'")
        return conn
    conn = db.scalar(q.order_by(Connection.id))
    if not conn:
        raise IntegrationError(f"No {kind} connection configured. Add one in the Integrations tab.")
    return conn


def list_connection_names(db: Session) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in db.scalars(select(Connection).where(Connection.enabled.is_(True)).order_by(Connection.id)):
        out.setdefault(c.kind, []).append(c.name)
    return out


def build_client(conn: Connection) -> BaseIntegration:
    cls = REGISTRY.get(conn.kind)
    if not cls:
        raise IntegrationError(f"Unsupported integration kind '{conn.kind}'")
    return cls(to_config(conn))


@asynccontextmanager
async def open_client(db: Session, kind: str, name: str | None = None) -> AsyncIterator[BaseIntegration]:
    client = build_client(find_connection(db, kind, name))
    try:
        yield client
    finally:
        await client.aclose()
