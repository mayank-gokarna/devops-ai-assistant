"""Shared plumbing for integration clients."""

from __future__ import annotations

import ssl
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, ClassVar

import httpx

from ..config import get_settings
from ..logging_config import get_logger

log = get_logger(__name__)


@lru_cache
def tls_verify() -> ssl.SSLContext | str | bool:
    """How to verify TLS for integrations when verification is on.

    1. ``DEVOPS_CA_BUNDLE`` (a PEM file) if set - e.g. a corporate root CA in Docker/Linux.
    2. Otherwise the operating system's trust store (Windows/macOS/Linux) via ``truststore``, so
       internal company CAs and TLS-inspecting proxies that the OS already trusts just work.
    3. Fallback: Python's bundled CA list (certifi).
    """
    bundle = get_settings().ca_bundle
    if bundle:
        return str(bundle)
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001 - truststore missing or unsupported platform
        return True


# Only SSO-proxy session cookies are forwarded. Anything else in a pasted Cookie header (for example
# the app's own login cookie, such as Argo CD's ``argocd.token``) is dropped, so the configured
# read-only API token - not the user's personal session - always decides what we can access.
SSO_COOKIE_PREFIXES = ("AWSELBAuthSessionCookie",)


def filter_sso_cookies(raw: str | None) -> str | None:
    """Keep only allowed SSO cookies from a pasted ``Cookie`` header ("a=1; b=2"). None if none remain."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[7:]
    kept = []
    for part in raw.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and value and name.startswith(SSO_COOKIE_PREFIXES):
            kept.append(f"{name}={value}")
    return "; ".join(kept) or None


_SERVER_AUTH_OID = "1.3.6.1.5.5.7.3.1"


@lru_cache
def ca_bundle_file() -> str | None:
    """A PEM file path for libraries that only accept a CA *file* (boto3/botocore).

    ``DEVOPS_CA_BUNDLE`` if set; otherwise, on Windows, Python's default CAs plus the certificates trusted
    by the Windows certificate store (so company root CAs / TLS-inspecting proxies work), written once to
    the data dir. Returns None to keep the library default elsewhere.
    """
    s = get_settings()
    if s.ca_bundle:
        return str(s.ca_bundle)
    if not hasattr(ssl, "enum_certificates"):  # not Windows
        return None
    try:
        import certifi

        pems = [open(certifi.where(), encoding="utf-8").read()]
        for store in ("ROOT", "CA"):
            for der, enc, trust in ssl.enum_certificates(store):
                if enc == "x509_asn" and (trust is True or _SERVER_AUTH_OID in trust):
                    pems.append(ssl.DER_cert_to_PEM_cert(der))
        path = s.data_dir / "os-ca-bundle.pem"
        path.write_text("\n".join(pems), encoding="utf-8")
        return str(path)
    except Exception:  # noqa: BLE001 - fall back to library defaults
        return None


class IntegrationError(Exception):
    """Raised for any failure talking to an external system. Message is safe to show users."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ConnectionConfig:
    """Decrypted, in-memory view of a :class:`app.db.Connection`. Never serialised to clients."""

    name: str
    kind: str
    base_url: str
    username: str | None = None
    secret: str | None = None
    verify_ssl: bool = True
    options: dict[str, Any] = field(default_factory=dict)
    sso_cookie: str | None = None  # browser SSO session cookie for apps behind an SSO proxy


class BaseIntegration:
    """Base class. Subclasses MUST be read-only except for methods listed in ``WRITE_METHODS``,
    which are only ever invoked by :mod:`app.services.actions` after explicit human approval."""

    kind: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    WRITE_METHODS: ClassVar[set[str]] = set()

    def __init__(self, cfg: ConnectionConfig):
        self.cfg = cfg
        s = get_settings()
        headers = self.auth_headers()
        cookie = filter_sso_cookies(cfg.sso_cookie)
        if cookie:
            headers["Cookie"] = cookie
        self._client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"),
            verify=tls_verify() if cfg.verify_ssl else False,
            timeout=s.http_timeout_seconds,
            headers=headers,
            auth=self.auth(),
            follow_redirects=True,
        )

    # --- auth hooks ---------------------------------------------------------------------------
    def auth_headers(self) -> dict[str, str]:
        return {}

    def auth(self) -> httpx.Auth | tuple[str, str] | None:
        return None

    # --- lifecycle ------------------------------------------------------------------------------
    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def test_connection(self) -> str:
        """Return a human-readable success message or raise IntegrationError."""
        raise NotImplementedError

    # --- HTTP helpers ---------------------------------------------------------------------------
    async def _request(self, method: str, path: str, **kw) -> httpx.Response:
        if method.upper() != "GET" and not kw.pop("_write_ok", False):
            # Defence in depth: integrations are read-only unless called from the approval executor.
            raise IntegrationError(f"Refusing non-GET request {method} {path}: integrations are read-only")
        try:
            resp = await self._client.request(method, path, **kw)
        except httpx.TimeoutException as exc:
            raise IntegrationError(f"{self.display_name} '{self.cfg.name}': request timed out ({path})") from exc
        except httpx.RequestError as exc:
            hint = ""
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                hint = (" - the server's certificate is not trusted. Add your company root CA to the OS trust store "
                        "or set DEVOPS_CA_BUNDLE to a PEM file (unticking 'Verify TLS certificates' works but is insecure).")
            raise IntegrationError(f"{self.display_name} '{self.cfg.name}': connection error: {exc}{hint}") from exc
        log.debug("integration.http", kind=self.kind, conn=self.cfg.name, method=method, path=path,
                  status=resp.status_code)
        if resp.status_code in (401, 403):
            raise IntegrationError(
                f"{self.display_name} '{self.cfg.name}': access denied ({resp.status_code}) - check credentials/permissions",
                resp.status_code,
            )
        if resp.status_code == 404:
            raise IntegrationError(f"{self.display_name} '{self.cfg.name}': not found: {path}", 404)
        if resp.status_code >= 400:
            raise IntegrationError(
                f"{self.display_name} '{self.cfg.name}': HTTP {resp.status_code} for {path}: {resp.text[:300]}",
                resp.status_code,
            )
        return resp

    async def get_json(self, path: str, **params) -> Any:
        resp = await self._request("GET", path, params={k: v for k, v in params.items() if v is not None})
        try:
            return resp.json()
        except ValueError as exc:
            if resp.history and "html" in (resp.headers.get("content-type") or ""):
                # API call was redirected to a web login page: an SSO proxy (e.g. AWS ALB + Cognito,
                # oauth2-proxy, Azure App Proxy) sits in front of the API and ignores the API token.
                login_host = resp.url.host
                if filter_sso_cookies(self.cfg.sso_cookie):
                    raise IntegrationError(
                        f"{self.display_name} '{self.cfg.name}': the SSO session cookie has expired or is invalid "
                        f"(redirected to sign-in at {login_host}). Sign in to {self.display_name} in your browser "
                        "again and paste a fresh cookie into this connection."
                    ) from exc
                raise IntegrationError(
                    f"{self.display_name} '{self.cfg.name}': API requests are redirected to a sign-in page at "
                    f"{login_host}. An SSO login proxy in front of {self.display_name} is blocking token-based API "
                    "access. Ask the platform team to let API calls with an 'Authorization: Bearer' header bypass "
                    "the SSO login, use an internal API URL that is not behind it, or (temporary) paste your browser's "
                    "SSO session cookie into the connection's 'Behind an SSO sign-in page?' section."
                ) from exc
            raise IntegrationError(
                f"{self.display_name} '{self.cfg.name}': expected JSON from {path} (got {resp.headers.get('content-type')})"
            ) from exc

    async def get_text(self, path: str, **params) -> str:
        resp = await self._request("GET", path, params={k: v for k, v in params.items() if v is not None})
        return resp.text
