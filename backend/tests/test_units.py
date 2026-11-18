import asyncio

import pytest

from app.ai.tools import TOOLS_BY_NAME, validate_input
from app.integrations.base import BaseIntegration, ConnectionConfig, IntegrationError
from app.integrations.git import classify_file, summarise_files
from app.integrations.jenkins import job_path
from app.integrations.log_analysis import analyse_log, slice_lines
from app.logging_config import redact_processor
from app.security.auth import Perm, hash_password, permissions_for, verify_password
from app.security.crypto import decrypt, encrypt

LOG = """Started by user admin
[Pipeline] { (Checkout)
Cloning repository https://github.com/acme/api
[Pipeline] { (Build)
+ npm ci
npm WARN deprecated request@2.88.2
npm ERR! code ERESOLVE
npm ERR! ERESOLVE unable to resolve dependency tree
[Pipeline] { (Deploy)
script returned exit code 1
Finished: FAILURE
"""


def test_log_analysis_finds_first_error_and_stage():
    r = analyse_log(LOG)
    assert r["error_count"] >= 3
    assert r["errors"][0]["line"] == 7
    assert r["failed_stage_guess"] == "Build"
    assert r["warning_count"] == 1
    assert [s["stage"] for s in r["stages"]] == ["Checkout", "Build", "Deploy"]


def test_slice_lines_paging():
    s = slice_lines(LOG, 2, 3)
    assert s["start_line"] == 2 and s["end_line"] == 4 and s["has_more"]


def test_job_path_folders():
    assert job_path("team/api service/main") == "/job/team/job/api%20service/job/main"
    with pytest.raises(IntegrationError):
        job_path("")


def test_git_risk_classification():
    assert "ci_pipeline" in classify_file("Jenkinsfile")
    assert "container" in classify_file("svc/Dockerfile")
    assert "dependencies" in classify_file("package.json")
    s = summarise_files([{"path": "Dockerfile", "additions": 3, "deletions": 1, "status": "modified"},
                         {"path": "certs/server.key", "additions": 1, "deletions": 0, "status": "added"}])
    assert "Possible secret/key material changed" in s["risk_flags"]


def test_password_hashing_and_rbac():
    h = hash_password("correct horse battery")
    assert verify_password("correct horse battery", h)
    assert not verify_password("wrong", h)
    assert Perm.MANAGE_INTEGRATIONS in permissions_for("admin")
    assert Perm.APPROVE_ACTIONS not in permissions_for("viewer")
    assert permissions_for("nonsense") == set()


def test_encryption_roundtrip():
    token = encrypt("s3cr3t-token")
    assert token and "s3cr3t" not in token
    assert decrypt(token) == "s3cr3t-token"


def test_redaction():
    out = redact_processor(None, "", {"api_key": "abc", "msg": "Authorization: Bearer abcdefghijklmnop"})
    assert out["api_key"] == "***"
    assert "abcdefghijklmnop" not in out["msg"]


def test_tool_input_validation():
    t = TOOLS_BY_NAME["jenkins_get_builds"]
    assert validate_input(t, {}) == "missing required field 'job'"
    assert validate_input(t, {"job": "x", "bogus": 1}) == "unknown field 'bogus'"
    args = {"job": "x", "limit": "5"}
    assert validate_input(t, args) is None and args["limit"] == 5
    assert validate_input(TOOLS_BY_NAME["git_list_pull_requests"], {"state": "weird"}).startswith("field 'state'")


def test_integrations_refuse_writes():
    class Dummy(BaseIntegration):
        kind, display_name = "dummy", "Dummy"

    d = Dummy(ConnectionConfig(name="d", kind="dummy", base_url="http://127.0.0.1:9"))
    with pytest.raises(IntegrationError, match="read-only"):
        asyncio.run(d._request("POST", "/x"))
