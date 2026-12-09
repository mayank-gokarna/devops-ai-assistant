"""The MCP server, exercised in-process with the MCP SDK's own client."""

import asyncio

from mcp import Client

from app.db import SessionLocal, init_db
from app.main import bootstrap_admin
from app.mcp_server import EXPOSED_TOOLS, MCPAuthError, build_server, user_from_token


def _with_client(server, fn):
    async def go():
        async with Client(server) as c:
            return await fn(c)
    return asyncio.run(go())


def setup_module():
    init_db()
    bootstrap_admin()


def test_lists_read_only_tools_without_propose_action():
    tools = _with_client(build_server(stdio_username="admin"), lambda c: c.list_tools()).tools
    names = {t.name for t in tools}
    assert "jenkins_analyze_build" in names and "argocd_get_drift" in names
    assert "propose_action" not in names and len(tools) == len(EXPOSED_TOOLS)
    assert all(t.annotations.read_only_hint for t in tools)


def test_call_tool_runs_with_validation_and_audit():
    async def calls(c):
        return await c.call_tool("list_connections", {}), await c.call_tool("jenkins_get_builds", {})

    ok, bad = _with_client(build_server(stdio_username="admin"), calls)
    assert not ok.is_error and ok.content[0].text.startswith("{")
    assert bad.is_error and "missing required field 'job'" in bad.content[0].text
    from sqlalchemy import text
    with SessionLocal() as db:
        assert db.execute(text("select count(*) from audit_events where action = 'mcp.tool'")).scalar() >= 2


def test_unknown_user_is_refused():
    res = _with_client(build_server(stdio_username="nobody"), lambda c: c.call_tool("list_connections", {}))
    assert res.is_error and "not found" in res.content[0].text


def test_token_checks():
    for token in (None, "", "not-a-jwt"):
        try:
            user_from_token(token)
        except MCPAuthError:
            continue
        raise AssertionError(f"token {token!r} accepted")
