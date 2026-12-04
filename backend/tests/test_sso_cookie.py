"""SSO session cookie support for integrations behind a login proxy (e.g. AWS ALB + Cognito)."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.integrations.argocd import ArgoCDIntegration
from app.integrations.base import ConnectionConfig, IntegrationError, filter_sso_cookies
from app.main import app


def test_filter_keeps_only_alb_cookies():
    raw = "Cookie: argocd.token=PERSONAL; AWSELBAuthSessionCookie-0=aaa; _ga=1; AWSELBAuthSessionCookie-1=bbb"
    assert filter_sso_cookies(raw) == "AWSELBAuthSessionCookie-0=aaa; AWSELBAuthSessionCookie-1=bbb"
    assert filter_sso_cookies("argocd.token=x; other=y") is None
    assert filter_sso_cookies("") is None and filter_sso_cookies(None) is None


def _argo(cookie, handler):
    a = ArgoCDIntegration(ConnectionConfig("argo", "argocd", "https://argo", secret="tok", sso_cookie=cookie))
    headers = dict(a._client.headers)  # what the real client would send
    a._client = httpx.AsyncClient(base_url="https://argo", headers=headers, transport=httpx.MockTransport(handler),
                                  follow_redirects=True)
    return a


def _cognito(req):
    if req.url.host == "argo":
        return httpx.Response(302, headers={"location": "https://x.auth.eu-west-1.amazoncognito.com/login"})
    return httpx.Response(200, text="<html><title>Signin</title></html>", headers={"content-type": "text/html"})


def test_cookie_and_token_sent_and_personal_cookie_dropped():
    seen = {}

    def handler(req):
        seen.update(cookie=req.headers.get("cookie"), auth=req.headers.get("authorization"))
        return httpx.Response(200, json={"Version": "v2.13.0"})

    a = _argo("argocd.token=PERSONAL; AWSELBAuthSessionCookie-0=abc", handler)
    asyncio.run(a.get_json("/api/version"))
    assert seen == {"cookie": "AWSELBAuthSessionCookie-0=abc", "auth": "Bearer tok"}


def test_redirect_to_login_messages():
    with pytest.raises(IntegrationError, match="blocking token-based API access"):
        asyncio.run(_argo(None, _cognito).get_json("/api/version"))
    with pytest.raises(IntegrationError, match="session cookie has expired"):
        asyncio.run(_argo("AWSELBAuthSessionCookie-0=old", _cognito).get_json("/api/version"))


def test_api_stores_cookie_encrypted_and_never_returns_it():
    with TestClient(app) as c:
        tok = c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        body = {"name": "argo-sso", "kind": "argocd", "base_url": "https://argo.example.com", "secret": "t0k3n-value",
                "sso_cookie": "argocd.token=PERSONAL; AWSELBAuthSessionCookie-0=SECRETCOOKIE"}
        r = c.post("/api/connections", json=body, headers=h)
        assert r.status_code == 201 and r.json()["sso_cookie_set"] is True
        assert "SECRETCOOKIE" not in r.text and "SECRETCOOKIE" not in c.get("/api/connections", headers=h).text
        # a cookie without any ALB session cookie is rejected with guidance
        bad = c.put(f"/api/connections/{r.json()['id']}", json={**body, "sso_cookie": "foo=bar"}, headers=h)
        assert bad.status_code == 422 and "AWSELBAuthSessionCookie" in bad.text
        # clearing works
        cleared = c.put(f"/api/connections/{r.json()['id']}", json={**body, "sso_cookie": None, "clear_sso_cookie": True},
                        headers=h)
        assert cleared.json()["sso_cookie_set"] is False
        assert "SECRETCOOKIE" not in str(c.get("/api/audit", headers=h).json())
