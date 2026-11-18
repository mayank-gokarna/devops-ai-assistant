from fastapi.testclient import TestClient

from app.main import app


def _login(c, username="admin", password="test-admin-password"):
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_end_to_end_admin_flow():
    with TestClient(app) as c:
        assert c.get("/api/health").json()["status"] == "ok"
        assert c.get("/api/connections").status_code == 401
        h = _login(c)

        # Create a connection; secret must never come back in plain text.
        body = {"name": "jenkins-prod", "kind": "jenkins", "base_url": "https://jenkins.example.com/",
                "username": "bot", "secret": "supersecrettoken123", "options": {}}
        r = c.post("/api/connections", json=body, headers=h)
        assert r.status_code == 201, r.text
        conn = r.json()
        assert conn["base_url"] == "https://jenkins.example.com"
        assert "supersecrettoken123" not in r.text and conn["secret_masked"].endswith("n123")

        # Update without secret keeps the stored one.
        r = c.put(f"/api/connections/{conn['id']}", json={**body, "secret": ""}, headers=h)
        assert r.json()["secret_set"] is True

        # Viewer: can view, cannot manage integrations or approve actions.
        r = c.post("/api/users", json={"username": "vera", "password": "viewer-password-1", "role": "viewer"},
                   headers=h)
        assert r.status_code == 201
        vh = _login(c, "vera", "viewer-password-1")
        lst = c.get("/api/connections", headers=vh).json()
        assert lst[0]["name"] == "jenkins-prod" and "username" not in lst[0]
        assert c.post("/api/connections", json={**body, "name": "x"}, headers=vh).status_code == 403
        assert c.get("/api/audit", headers=vh).status_code == 403

        # LLM settings: API key stored encrypted and masked.
        r = c.put("/api/settings/llm", json={"provider": "anthropic", "model": "claude-opus-5-5",
                                              "effort": "high", "max_tokens": 32000, "api_key": "sk-ant-test-abcd1234"},
                  headers=h)
        assert r.status_code == 200 and r.json()["api_key_masked"] == "****1234"

        # Chat session lifecycle.
        s = c.post("/api/chat/sessions", headers=vh).json()
        assert c.get(f"/api/chat/sessions/{s['id']}", headers=h).status_code == 404  # other user's session

        # Actions: unknown action rejected; nothing executes without approval + server flag.
        acts = c.get("/api/actions", headers=h).json()
        assert acts["allow_write_actions"] is False and acts["items"] == []

        audit = c.get("/api/audit", headers=h).json()
        assert any(e["action"] == "connection.created" for e in audit)
        assert "supersecrettoken123" not in str(audit)


def test_approval_blocked_when_writes_disabled():
    import asyncio

    from app.db import SessionLocal, User
    from app.services import actions

    with TestClient(app):
        with SessionLocal() as db:
            req = actions.propose(db, "jenkins.trigger_build", "jenkins-prod", {"job": "api/main"}, "retry", "tester")
            admin = db.query(User).filter_by(username="admin").one()
            res = asyncio.run(actions.decide(db, req, admin, approve=True))
            assert res.status == "blocked"
