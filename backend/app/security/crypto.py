"""Encryption of credentials at rest (Fernet / AES-128-CBC + HMAC-SHA256)."""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from ..config import get_settings


def _load_or_create(path: Path, factory) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    value = factory()
    path.write_text(value, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - Windows
        pass
    return value


@lru_cache
def _fernet() -> Fernet:
    s = get_settings()
    key = s.encryption_key or _load_or_create(s.data_dir / "secret.key", lambda: Fernet.generate_key().decode())
    return Fernet(key.encode())


@lru_cache
def jwt_secret() -> str:
    s = get_settings()
    return s.jwt_secret or _load_or_create(s.data_dir / "jwt.secret", lambda: secrets.token_urlsafe(48))


def encrypt(plaintext: str | None) -> str | None:
    if plaintext is None or plaintext == "":
        return None
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:  # key rotated / wrong key
        raise RuntimeError("Stored credential could not be decrypted - was DEVOPS_ENCRYPTION_KEY changed?") from exc


def mask(secret: str | None) -> str | None:
    if not secret:
        return None
    return "****" + secret[-4:] if len(secret) > 8 else "****"
