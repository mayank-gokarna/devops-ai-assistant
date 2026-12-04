"""AWS, Jira and JFrog integrations - offline (botocore Stubber / httpx MockTransport)."""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from botocore.stub import Stubber
from fastapi.testclient import TestClient

from app.integrations.aws import AWSIntegration
from app.integrations.base import ConnectionConfig, IntegrationError
from app.integrations.jfrog import JFrogIntegration
from app.integrations.jira import JiraIntegration
from app.main import app


# ---------------------------------------------------------------- AWS
def _aws():
    return AWSIntegration(ConnectionConfig("aws-main", "aws", "aws://", username="AKIAEXAMPLEEXAMPLE",
                                           secret="fake-secret", options={"region": "eu-west-1"}))


def test_aws_whoami_and_ecr_tag_lookup():
    a = _aws()
    sts = a._client("sts")
    ecr = a._client("ecr")
    with Stubber(sts) as s1, Stubber(ecr) as s2:
        s1.add_response("get_caller_identity", {"Account": "123456789012", "Arn": "arn:aws:iam::123456789012:user/ro",
                                                "UserId": "AIDA"})
        s2.add_response("describe_images", {"imageDetails": [{
            "repositoryName": "api", "imageDigest": "sha256:abc", "imageTags": ["1.2.3"], "imageSizeInBytes": 52_000_000,
            "imagePushedAt": datetime(2026, 11, 20, tzinfo=timezone.utc)}]},
            {"repositoryName": "api", "imageIds": [{"imageTag": "1.2.3"}]})
        s2.add_client_error("describe_images", service_error_code="ImageNotFoundException", service_message="not found",
                            expected_params={"repositoryName": "api", "imageIds": [{"imageTag": "9.9.9"}]})
        assert "123456789012" in asyncio.run(a.test_connection())
        found = asyncio.run(a.ecr_images("api", "1.2.3"))
        assert found["found"] and found["images"][0]["tags"] == ["1.2.3"] and found["images"][0]["size_mb"] == 52.0
        assert asyncio.run(a.ecr_images("api", "9.9.9")) == {"repository": "api", "tag": "9.9.9", "found": False}


def test_aws_blocks_writes_and_secret_reads_before_any_request():
    a = _aws()
    for service, op, kw in [("secretsmanager", "get_secret_value", {"SecretId": "x"}),
                            ("ec2", "terminate_instances", {"InstanceIds": ["i-1"]}),
                            ("cloudwatch", "put_metric_data", {"Namespace": "x", "MetricData": []}),
                            ("ecr", "get_authorization_token", {})]:
        with pytest.raises(IntegrationError, match="read-only"):
            asyncio.run(a._call(service, op, **kw))


def test_aws_access_denied_message():
    a = _aws()
    with Stubber(a._client("cloudwatch")) as s:
        s.add_client_error("describe_alarms", service_error_code="AccessDenied", service_message="no")
        with pytest.raises(IntegrationError, match="ReadOnlyAccess"):
            asyncio.run(a.alarms())


# ---------------------------------------------------------------- Jira
def _mount(integ, handler):
    integ._client = httpx.AsyncClient(base_url=integ.cfg.base_url, headers=dict(integ._client.headers),
                                      auth=integ.auth(), transport=httpx.MockTransport(handler))
    return integ


def test_jira_cloud_uses_search_jql_and_basic_auth():
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.path == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": [{"key": "OPS-7", "fields": {
                "summary": "payment-service 500s", "status": {"name": "In Progress"}, "priority": {"name": "High"},
                "assignee": {"displayName": "Dev"}}}]})
        return httpx.Response(404)

    j = _mount(JiraIntegration(ConnectionConfig("jira", "jira", "https://acme.atlassian.net", username="me@acme.com",
                                                secret="tok")), handler)
    r = asyncio.run(j.search("project = OPS"))
    assert r["issues"][0]["key"] == "OPS-7" and r["issues"][0]["url"] == "https://acme.atlassian.net/browse/OPS-7"
    assert seen[0].headers["authorization"].startswith("Basic ")


def test_jira_server_uses_bearer_pat():
    def handler(req):
        assert req.headers["authorization"] == "Bearer pat"
        assert req.url.path == "/rest/api/2/search"
        return httpx.Response(200, json={"issues": [], "total": 0})

    j = _mount(JiraIntegration(ConnectionConfig("jira", "jira", "https://jira.acme.local", secret="pat")), handler)
    assert asyncio.run(j.search("project = OPS"))["count"] == 0


# ---------------------------------------------------------------- JFrog
def test_jfrog_url_normalised_and_docker_tags():
    def handler(req):
        assert req.headers["authorization"] == "Bearer tok"
        if req.url.path == "/artifactory/api/docker/docker-local/v2/team/api/tags/list":
            return httpx.Response(200, json={"name": "team/api", "tags": ["1.0.0", "1.1.0"]})
        return httpx.Response(404)

    f = JFrogIntegration(ConnectionConfig("jf", "jfrog", "https://acme.jfrog.io/artifactory/", secret="tok"))
    assert f.cfg.base_url == "https://acme.jfrog.io"
    f = _mount(f, handler)
    assert asyncio.run(f.docker_tags("docker-local", "team/api"))["tags"] == ["1.0.0", "1.1.0"]
    assert asyncio.run(f.docker_tags("docker-local", "team/missing"))["found"] is False


def test_jfrog_refuses_non_get():
    f = JFrogIntegration(ConnectionConfig("jf", "jfrog", "https://acme.jfrog.io", secret="tok"))
    with pytest.raises(IntegrationError, match="read-only"):
        asyncio.run(f._request("POST", "/artifactory/api/search/aql"))


# ---------------------------------------------------------------- API
def test_create_aws_connection_without_url():
    with TestClient(app) as c:
        tok = c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        r = c.post("/api/connections", headers=h, json={"name": "aws-ro", "kind": "aws", "base_url": "",
                                                         "options": {"region": "eu-west-1", "profile": "readonly"}})
        assert r.status_code == 201, r.text
        assert r.json()["base_url"] == "aws://"
        assert {"aws", "jira", "jfrog"} <= set(c.get("/api/integrations/kinds", headers=h).json())
        # other kinds still require an http(s) URL
        bad = c.post("/api/connections", headers=h, json={"name": "jira-x", "kind": "jira", "base_url": ""})
        assert bad.status_code == 422
