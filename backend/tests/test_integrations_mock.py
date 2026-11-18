"""Integration clients against mocked HTTP (httpx.MockTransport)."""

import asyncio
import json

import httpx

from app.integrations.argocd import ArgoCDIntegration
from app.integrations.base import ConnectionConfig
from app.integrations.jenkins import JenkinsIntegration


def _mount(integ, handler):
    integ._client = httpx.AsyncClient(base_url=integ.cfg.base_url, transport=httpx.MockTransport(handler))
    return integ


def test_jenkins_analyse_build():
    def handler(req: httpx.Request):
        p = req.url.path
        if p == "/job/team/job/api/lastFailedBuild/api/json":
            return httpx.Response(200, json={"number": 42, "result": "FAILURE", "timestamp": 1700000000000,
                                             "duration": 1000, "actions": [{"causes": [{"shortDescription": "push"}]}],
                                             "changeSets": [{"items": [{"commitId": "abc", "msg": "bump deps",
                                                                        "author": {"fullName": "Dev"}}]}]})
        if p == "/job/team/job/api/42/consoleText":
            return httpx.Response(200, text="[Pipeline] { (Test)\nERROR: tests failed\nFinished: FAILURE\n")
        if p == "/job/team/job/api/42/wfapi/describe":
            return httpx.Response(200, json={"stages": [{"id": "7", "name": "Test", "status": "FAILED"}]})
        return httpx.Response(404)

    j = _mount(JenkinsIntegration(ConnectionConfig("j", "jenkins", "http://jenkins")), handler)
    r = asyncio.run(j.analyse_build("team/api", "lastFailedBuild"))
    assert r["build"]["number"] == 42 and r["build"]["changes"][0]["message"] == "bump deps"
    assert r["failed_stages"][0]["name"] == "Test"
    assert r["log_analysis"]["failed_stage_guess"] == "Test"


def test_argocd_app_and_drift():
    app = {"metadata": {"name": "api"}, "spec": {"project": "default", "source": {"repoURL": "r", "path": "k8s"}},
           "status": {"sync": {"status": "OutOfSync"}, "health": {"status": "Degraded"},
                      "operationState": {"phase": "Failed", "message": "one or more objects failed",
                                         "syncResult": {"resources": [{"kind": "Deployment", "name": "api",
                                                                       "status": "SyncFailed", "message": "bad"}]}}}}
    managed = {"items": [{"kind": "ConfigMap", "name": "cfg",
                          "targetState": json.dumps({"data": {"LOG": "info"}}),
                          "liveState": json.dumps({"data": {"LOG": "debug"}})}]}

    def handler(req):
        if req.url.path == "/api/v1/applications/api":
            return httpx.Response(200, json=app)
        if req.url.path == "/api/v1/applications/api/managed-resources":
            return httpx.Response(200, json=managed)
        return httpx.Response(404)

    a = _mount(ArgoCDIntegration(ConnectionConfig("a", "argocd", "http://argo")), handler)
    detail = asyncio.run(a.get_app("api"))
    assert detail["health_status"] == "Degraded" and detail["failed_sync_resources"][0]["name"] == "api"
    drift = asyncio.run(a.get_drift("api"))
    assert drift["drifted_resources"] == 1
    assert drift["resources"][0]["diff"] == [{"path": "data.LOG", "desired": "info", "live": "debug"}]
