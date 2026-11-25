"""Tools the AI can call. Every tool is READ-ONLY, except ``propose_action`` which only records a
request for a human to approve - it never changes anything itself.

Each tool = JSON schema (provider-neutral) + async handler. Providers convert the schema to their
native format.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import User
from ..integrations.base import IntegrationError
from ..integrations.git import ensure_repo
from ..services import actions as action_service
from ..services.connections import list_connection_names, open_client


@dataclass
class ToolContext:
    db: Session
    user: User


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[Any]]


@dataclass
class Tool:
    name: str
    description: str
    properties: dict[str, Any]
    required: list[str]
    handler: Handler

    @property
    def input_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": self.properties, "required": self.required,
                "additionalProperties": False}


CONN = {"type": "string", "description": "Connection name. Omit to use the first configured connection of this type."}
JOB = {"type": "string", "description": "Full Jenkins job name including folders, e.g. 'team/service/main'."}
BUILD = {"type": "string", "description": "Build number, or 'lastBuild', 'lastFailedBuild', 'lastSuccessfulBuild'. Default lastBuild."}
REPO = {"type": "string", "description": "Repository 'owner/repo' (GitHub) or 'group/project' (GitLab). Omit to use the connection's default."}
APP = {"type": "string", "description": "Argo CD application name."}


# --- handlers ---------------------------------------------------------------------------------
async def _list_connections(ctx, a):
    return list_connection_names(ctx.db)


async def _jenkins_list_jobs(ctx, a):
    async with open_client(ctx.db, "jenkins", a.get("connection")) as j:
        jobs = await j.list_jobs(a.get("folder"))
    status = a.get("status")
    if status:
        jobs = [x for x in jobs if x["status"] == status]
    return {"count": len(jobs), "jobs": jobs[: int(a.get("limit", 200))]}


async def _jenkins_builds(ctx, a):
    async with open_client(ctx.db, "jenkins", a.get("connection")) as j:
        return await j.get_builds(a["job"], int(a.get("limit", 15)))


async def _jenkins_analyze(ctx, a):
    async with open_client(ctx.db, "jenkins", a.get("connection")) as j:
        return await j.analyse_build(a["job"], a.get("build") or "lastBuild")


async def _jenkins_console(ctx, a):
    async with open_client(ctx.db, "jenkins", a.get("connection")) as j:
        return await j.console_slice(a["job"], a.get("build") or "lastBuild",
                                     int(a.get("start_line", 1)), min(int(a.get("line_count", 400)), 2000))


async def _jenkins_stage_log(ctx, a):
    async with open_client(ctx.db, "jenkins", a.get("connection")) as j:
        text = await j.get_stage_log(a["job"], a["build"], a["stage_id"])
    from ..integrations.log_analysis import analyse_log

    return {"analysis": analyse_log(text), "log_head": text[:20000]}


async def _git_repos(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.list_repos(int(a.get("limit", 50)))


async def _git_commits(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.list_commits(ensure_repo(a.get("repo"), g), a.get("branch"), a.get("since"), a.get("path"),
                                    int(a.get("limit", 20)))


async def _git_commit(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.get_commit(ensure_repo(a.get("repo"), g), a["sha"])


async def _git_prs(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.list_pull_requests(ensure_repo(a.get("repo"), g), a.get("state", "all"), int(a.get("limit", 20)))


async def _git_pr(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.get_pull_request(ensure_repo(a.get("repo"), g), int(a["number"]))


async def _git_compare(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return await g.compare(ensure_repo(a.get("repo"), g), a["base"], a["head"])


async def _git_file(ctx, a):
    async with open_client(ctx.db, "git", a.get("connection")) as g:
        return {"path": a["path"], "ref": a.get("ref"), "content": await g.get_file(ensure_repo(a.get("repo"), g), a["path"], a.get("ref"))}


async def _argo_apps(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        apps = await c.list_apps(a.get("project"))
    if a.get("only_problems"):
        apps = [x for x in apps if x["sync_status"] != "Synced" or x["health_status"] != "Healthy"
                or (x["last_operation"] or {}).get("phase") in ("Failed", "Error")]
    return apps


async def _argo_app(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        return await c.get_app(a["app"])


async def _argo_history(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        return await c.get_history(a["app"])


async def _argo_events(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        return await c.get_events(a["app"])


async def _argo_drift(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        return await c.get_drift(a["app"])


async def _argo_tree(ctx, a):
    async with open_client(ctx.db, "argocd", a.get("connection")) as c:
        return {"unhealthy_resources": await c.get_resource_tree(a["app"])}


async def build_timeline(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    """Merge Jenkins builds, Git commits and Argo CD deployments into one chronological timeline."""
    hours = int(a.get("hours", 72))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    events: list[dict[str, Any]] = []
    errors: list[str] = []

    async def jenkins():
        if not a.get("jenkins_job"):
            return
        async with open_client(ctx.db, "jenkins", a.get("jenkins_connection")) as j:
            for b in await j.get_builds(a["jenkins_job"], 30):
                events.append({"time": b["timestamp"], "source": "jenkins",
                               "event": f"Build #{b['number']} {b['result']}",
                               "revision": (b.get("revision") or {}).get("sha"),
                               "detail": "; ".join(c["message"] for c in b["changes"][:3])})

    async def git():
        if not a.get("git_repo"):
            return
        async with open_client(ctx.db, "git", a.get("git_connection")) as g:
            for c in await g.list_commits(a["git_repo"], a.get("git_branch"), since.isoformat(), None, 50):
                events.append({"time": c["date"], "source": "git", "event": f"Commit {c['short_sha']} by {c['author']}",
                               "revision": c["sha"], "detail": c["message"].splitlines()[0] if c["message"] else ""})

    async def argo():
        if not a.get("argocd_app"):
            return
        async with open_client(ctx.db, "argocd", a.get("argocd_connection")) as c:
            for h in await c.get_history(a["argocd_app"]):
                events.append({"time": h["deployed_at"], "source": "argocd",
                               "event": f"Deployed revision {str(h['revision'])[:8]}", "revision": h["revision"],
                               "detail": f"by {h['initiated_by'] or 'unknown'}"})
            app = await c.get_app(a["argocd_app"])
            op = app.get("last_operation") or {}
            if op.get("phase") and op.get("phase") != "Succeeded":
                events.append({"time": op.get("finished_at") or op.get("started_at"), "source": "argocd",
                               "event": f"Sync {op['phase']}", "revision": op.get("revision"), "detail": op.get("message")})

    for name, coro in (("jenkins", jenkins()), ("git", git()), ("argocd", argo())):
        try:
            await coro
        except IntegrationError as exc:
            errors.append(f"{name}: {exc}")

    def parse(t):
        try:
            return datetime.fromisoformat(str(t).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None

    events = [e for e in events if (p := parse(e["time"])) is None or p >= since]
    events.sort(key=lambda e: parse(e["time"]) or datetime.min.replace(tzinfo=timezone.utc))
    # Correlate revisions shared across systems (commit built by Jenkins / deployed by Argo CD).
    revs: dict[str, set[str]] = {}
    for e in events:
        if e.get("revision"):
            revs.setdefault(str(e["revision"])[:8], set()).add(e["source"])
    links = [{"revision": r, "seen_in": sorted(s)} for r, s in revs.items() if len(s) > 1]
    return {"window_hours": hours, "events": events, "cross_system_revisions": links, "errors": errors}


async def _propose_action(ctx, a):
    req = action_service.propose(ctx.db, a["action_type"], a.get("connection"), a.get("params") or {},
                                 a.get("rationale", ""), requested_by=f"ai (for {ctx.user.username})")
    return {"action_request_id": req.id, "status": req.status,
            "note": "Recorded for human review only. Nothing has been executed. An operator must approve it in the "
                    "Approvals page."}


TOOLS: list[Tool] = [
    Tool("list_connections", "List configured integration connections (Jenkins, GitHub/GitLab, Argo CD) by type.",
         {}, [], _list_connections),
    Tool("jenkins_list_jobs", "List Jenkins jobs (folders are flattened) with current status and last build.",
         {"connection": CONN, "folder": {"type": "string", "description": "Only list jobs under this folder."},
          "status": {"type": "string", "enum": ["success", "failure", "unstable", "aborted", "disabled", "not_built"]},
          "limit": {"type": "integer"}}, [], _jenkins_list_jobs),
    Tool("jenkins_get_builds", "Recent build history for a job: result, time, duration, causes, git revision, changesets.",
         {"connection": CONN, "job": JOB, "limit": {"type": "integer"}}, ["job"], _jenkins_builds),
    Tool("jenkins_analyze_build",
         "Primary tool for build failures. Returns build metadata, pipeline stages (with failed stages), and a scan "
         "of the full console log: error/warning lines with line numbers, error excerpts, and the log tail.",
         {"connection": CONN, "job": JOB, "build": BUILD}, ["job"], _jenkins_analyze),
    Tool("jenkins_get_console", "Read a window of the raw console log by line range (use line numbers from "
         "jenkins_analyze_build). Page with start_line; has_more tells you if there is more.",
         {"connection": CONN, "job": JOB, "build": BUILD, "start_line": {"type": "integer"},
          "line_count": {"type": "integer", "description": "Max 2000."}}, ["job"], _jenkins_console),
    Tool("jenkins_get_stage_log", "Log of a single pipeline stage (stage id from jenkins_analyze_build stages).",
         {"connection": CONN, "job": JOB, "build": {"type": "string"}, "stage_id": {"type": "string"}},
         ["job", "build", "stage_id"], _jenkins_stage_log),
    Tool("git_list_repos", "List repositories visible to the Git connection (default repos first).",
         {"connection": CONN, "limit": {"type": "integer"}}, [], _git_repos),
    Tool("git_list_commits", "Recent commits, optionally for a branch, since an ISO time, or touching a path.",
         {"connection": CONN, "repo": REPO, "branch": {"type": "string"},
          "since": {"type": "string", "description": "ISO-8601 timestamp"}, "path": {"type": "string"},
          "limit": {"type": "integer"}}, [], _git_commits),
    Tool("git_get_commit", "A commit with changed files, diffs (patches capped per file) and a risk summary "
         "(pipeline/container/k8s/helm/dependency/config/secret changes).",
         {"connection": CONN, "repo": REPO, "sha": {"type": "string"}}, ["sha"], _git_commit),
    Tool("git_list_pull_requests", "Pull/merge requests ordered by last update.",
         {"connection": CONN, "repo": REPO, "state": {"type": "string", "enum": ["open", "closed", "merged", "all"]},
          "limit": {"type": "integer"}}, [], _git_prs),
    Tool("git_get_pull_request", "A pull/merge request with description, changed files, diffs and risk summary.",
         {"connection": CONN, "repo": REPO, "number": {"type": "integer"}}, ["number"], _git_pr),
    Tool("git_compare", "Diff between two refs (e.g. last successful build SHA vs failing build SHA): commits, "
         "files, diffs and risk summary.",
         {"connection": CONN, "repo": REPO, "base": {"type": "string"}, "head": {"type": "string"}},
         ["base", "head"], _git_compare),
    Tool("git_get_file", "Read a file at a ref (e.g. Jenkinsfile, Dockerfile, values.yaml).",
         {"connection": CONN, "repo": REPO, "path": {"type": "string"}, "ref": {"type": "string"}},
         ["path"], _git_file),
    Tool("argocd_list_apps", "Argo CD applications with sync status, health, last operation and conditions.",
         {"connection": CONN, "project": {"type": "string"},
          "only_problems": {"type": "boolean", "description": "Only OutOfSync / unhealthy / failed-sync apps."}},
         [], _argo_apps),
    Tool("argocd_get_app", "Detailed app status: resources, failed sync results, conditions, last operation.",
         {"connection": CONN, "app": APP}, ["app"], _argo_app),
    Tool("argocd_get_history", "Deployment history of an app (revision, time, initiator), newest first.",
         {"connection": CONN, "app": APP}, ["app"], _argo_history),
    Tool("argocd_get_events", "Kubernetes events for the app's resources (pull errors, crash loops, scheduling).",
         {"connection": CONN, "app": APP}, ["app"], _argo_events),
    Tool("argocd_get_drift", "Configuration drift: resources whose live state differs from Git, with field diffs.",
         {"connection": CONN, "app": APP}, ["app"], _argo_drift),
    Tool("argocd_get_unhealthy_resources", "Resource tree nodes that are not Healthy (pods, deployments...) with messages.",
         {"connection": CONN, "app": APP}, ["app"], _argo_tree),
    Tool("build_incident_timeline",
         "Correlate systems: one chronological timeline of Jenkins builds, Git commits and Argo CD deployments/sync "
         "failures, plus revisions seen in more than one system. Provide any subset of job/repo/app.",
         {"jenkins_job": JOB, "jenkins_connection": CONN, "git_repo": REPO, "git_branch": {"type": "string"},
          "git_connection": CONN, "argocd_app": APP, "argocd_connection": CONN,
          "hours": {"type": "integer", "description": "Look-back window, default 72."}}, [], build_timeline),
    Tool("propose_action",
         "Propose a state-changing action (re-run a Jenkins job, sync an Argo CD app) for HUMAN APPROVAL. This does "
         "NOT execute anything. Only use when the user explicitly asks for the action to be prepared.",
         {"action_type": {"type": "string", "enum": list(action_service.ACTIONS)},
          "connection": CONN,
          "params": {"type": "object", "description": "jenkins.trigger_build: {job, parameters?}; argocd.sync: {app, revision?, prune?}"},
          "rationale": {"type": "string"}}, ["action_type", "params", "rationale"], _propose_action),
]
# --- AWS / Jira / JFrog (read-only) ------------------------------------------------------------
REGION = {"type": "string", "description": "AWS region override, e.g. eu-west-1. Omit for the connection's region."}


async def _aws(ctx, a, method, *args, **kw):
    async with open_client(ctx.db, "aws", a.get("connection")) as c:
        if a.get("region"):
            c.region = a["region"]
        return await getattr(c, method)(*args, **kw)


async def _aws_whoami(ctx, a):
    return await _aws(ctx, a, "whoami")


async def _aws_ecr(ctx, a):
    if not a.get("repository"):
        return await _aws(ctx, a, "ecr_repositories")
    return await _aws(ctx, a, "ecr_images", a["repository"], a.get("tag"))


async def _aws_eks(ctx, a):
    if a.get("cluster"):
        return {"cluster": a["cluster"], "nodegroups": await _aws(ctx, a, "eks_nodegroups", a["cluster"])}
    return await _aws(ctx, a, "eks_clusters")


async def _aws_alarms(ctx, a):
    return await _aws(ctx, a, "alarms", a.get("state", "ALARM"), a.get("prefix"))


async def _aws_logs(ctx, a):
    if not a.get("log_group"):
        return await _aws(ctx, a, "log_groups", a.get("prefix"))
    return await _aws(ctx, a, "search_logs", a["log_group"], a.get("pattern"), int(a.get("minutes", 60)),
                      int(a.get("limit", 100)))


async def _aws_cloudtrail(ctx, a):
    return await _aws(ctx, a, "cloudtrail_events", int(a.get("hours", 24)), a.get("resource_name"), a.get("username"),
                      a.get("event_name"), bool(a.get("include_reads", False)))


async def _aws_cfn(ctx, a):
    return await _aws(ctx, a, "cloudformation", a.get("stack"))


async def _aws_ec2(ctx, a):
    return await _aws(ctx, a, "ec2_instances", a.get("name"), a.get("state"))


async def _aws_tg(ctx, a):
    return await _aws(ctx, a, "target_health", a["load_balancer"])


async def _jira_search(ctx, a):
    async with open_client(ctx.db, "jira", a.get("connection")) as j:
        return await j.search(a["jql"], int(a.get("limit", 20)))


async def _jira_issue(ctx, a):
    async with open_client(ctx.db, "jira", a.get("connection")) as j:
        return await j.get_issue(a["key"])


async def _jira_projects(ctx, a):
    async with open_client(ctx.db, "jira", a.get("connection")) as j:
        return await j.projects()


async def _jfrog_repos(ctx, a):
    async with open_client(ctx.db, "jfrog", a.get("connection")) as f:
        return await f.repositories(a.get("type"), a.get("package_type"))


async def _jfrog_browse(ctx, a):
    async with open_client(ctx.db, "jfrog", a.get("connection")) as f:
        return await f.browse(a["repo"], a.get("path", ""))


async def _jfrog_search(ctx, a):
    async with open_client(ctx.db, "jfrog", a.get("connection")) as f:
        return await f.search_artifacts(a["name"], a.get("repos"))


async def _jfrog_docker(ctx, a):
    async with open_client(ctx.db, "jfrog", a.get("connection")) as f:
        return await f.docker_tags(a["repo"], a["image"])


async def _jfrog_builds(ctx, a):
    async with open_client(ctx.db, "jfrog", a.get("connection")) as f:
        return await f.builds(a.get("name"), a.get("number"))


TOOLS += [
    Tool("aws_whoami", "Which AWS account, identity and region the AWS connection uses.",
         {"connection": CONN, "region": REGION}, [], _aws_whoami),
    Tool("aws_ecr_images", "ECR: without 'repository' lists repositories; with it lists recent images (tags, digest, "
         "push time, scan findings); with 'tag' checks whether that exact tag exists (ImagePullBackOff checks).",
         {"connection": CONN, "region": REGION, "repository": {"type": "string"}, "tag": {"type": "string"}},
         [], _aws_ecr),
    Tool("aws_eks", "EKS: without 'cluster' lists clusters (status, version, health issues); with 'cluster' lists "
         "its node groups (status, scaling, health issues).",
         {"connection": CONN, "region": REGION, "cluster": {"type": "string"}}, [], _aws_eks),
    Tool("aws_cloudwatch_alarms", "CloudWatch alarms by state (default ALARM) with reason and since when.",
         {"connection": CONN, "region": REGION,
          "state": {"type": "string", "enum": ["ALARM", "INSUFFICIENT_DATA", "OK", "ANY"]},
          "prefix": {"type": "string", "description": "Alarm name prefix"}}, [], _aws_alarms),
    Tool("aws_cloudwatch_logs", "CloudWatch Logs: without 'log_group' lists log groups (use 'prefix'); with it searches "
         "recent events using a CloudWatch filter pattern (e.g. 'ERROR' or '?Exception ?Timeout').",
         {"connection": CONN, "region": REGION, "log_group": {"type": "string"}, "prefix": {"type": "string"},
          "pattern": {"type": "string"}, "minutes": {"type": "integer", "description": "Look-back, default 60"},
          "limit": {"type": "integer"}}, [], _aws_logs),
    Tool("aws_cloudtrail_events", "CloudTrail: recent AWS API activity - by default only changes (non-read events). "
         "Filter by ONE of resource_name, username or event_name. Use to answer 'what changed in AWS?'.",
         {"connection": CONN, "region": REGION, "hours": {"type": "integer"}, "resource_name": {"type": "string"},
          "username": {"type": "string"}, "event_name": {"type": "string"}, "include_reads": {"type": "boolean"}},
         [], _aws_cloudtrail),
    Tool("aws_cloudformation", "CloudFormation: without 'stack' lists failed/rolled-back/in-progress stacks; with "
         "'stack' returns recent events and the failed ones with reasons.",
         {"connection": CONN, "region": REGION, "stack": {"type": "string"}}, [], _aws_cfn),
    Tool("aws_ec2_instances", "EC2 instances (optionally by Name tag substring and state) with state reason.",
         {"connection": CONN, "region": REGION, "name": {"type": "string"},
          "state": {"type": "string",
                    "enum": ["pending", "running", "stopping", "stopped", "shutting-down", "terminated"]}},
         [], _aws_ec2),
    Tool("aws_elb_target_health", "Health of every target behind an ALB/NLB (by load balancer name), with reasons.",
         {"connection": CONN, "region": REGION, "load_balancer": {"type": "string"}}, ["load_balancer"], _aws_tg),
    Tool("jira_search", "Search Jira issues with JQL, e.g. project = OPS AND statusCategory != Done ORDER BY updated "
         "DESC, or text ~ \"payment-service\" AND created >= -7d.",
         {"connection": CONN, "jql": {"type": "string"}, "limit": {"type": "integer"}}, ["jql"], _jira_search),
    Tool("jira_get_issue", "A Jira issue with description, last comments, links and recent field changes.",
         {"connection": CONN, "key": {"type": "string", "description": "Issue key, e.g. OPS-123"}}, ["key"],
         _jira_issue),
    Tool("jira_list_projects", "Jira projects visible to the connection.", {"connection": CONN}, [], _jira_projects),
    Tool("jfrog_list_repos", "Artifactory repositories (filter by type local/remote/virtual and package type).",
         {"connection": CONN, "type": {"type": "string", "enum": ["local", "remote", "virtual", "federated"]},
          "package_type": {"type": "string", "description": "e.g. docker, maven, npm, pypi, helm"}}, [], _jfrog_repos),
    Tool("jfrog_browse", "List a folder or show a file's details (size, created/modified, sha256) in a repository.",
         {"connection": CONN, "repo": {"type": "string"}, "path": {"type": "string"}}, ["repo"], _jfrog_browse),
    Tool("jfrog_search_artifacts", "Find artifacts by file name (wildcards allowed, e.g. app-1.4.*.jar).",
         {"connection": CONN, "name": {"type": "string"},
          "repos": {"type": "string", "description": "Comma-separated repo keys"}}, ["name"], _jfrog_search),
    Tool("jfrog_docker_tags", "Tags of a Docker image in an Artifactory Docker repository; found=false if the image "
         "does not exist (use for ImagePullBackOff / 'manifest unknown').",
         {"connection": CONN, "repo": {"type": "string"},
          "image": {"type": "string", "description": "e.g. team/payment-service"}}, ["repo", "image"], _jfrog_docker),
    Tool("jfrog_build_info", "Artifactory build info: no args = recent builds; 'name' = its runs; 'name'+'number' = "
         "details (VCS revision, CI URL, published artifacts).",
         {"connection": CONN, "name": {"type": "string"}, "number": {"type": "string"}}, [], _jfrog_builds),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}

_JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list}


def validate_input(tool: Tool, args: Any) -> str | None:
    """Minimal schema validation (inputs may be truncated/mistyped when streamed). Returns an error or None."""
    if not isinstance(args, dict):
        return "tool input must be a JSON object"
    for r in tool.required:
        if r not in args:
            return f"missing required field '{r}'"
    for k, v in args.items():
        spec = tool.properties.get(k)
        if spec is None:
            return f"unknown field '{k}'"
        typ = _JSON_TYPES.get(spec.get("type", ""))
        if typ is int and isinstance(v, str) and v.isdigit():
            args[k] = int(v)
            continue
        if typ and (not isinstance(v, typ) or (typ is int and isinstance(v, bool))):
            return f"field '{k}' must be {spec['type']}"
        if "enum" in spec and v not in spec["enum"]:
            return f"field '{k}' must be one of {spec['enum']}"
    return None


async def run_tool(name: str, args: Any, ctx: ToolContext) -> tuple[str, bool]:
    """Execute a tool. Returns (result_text, is_error). Large results are cut with an explicit marker."""
    tool = TOOLS_BY_NAME.get(name)
    if not tool:
        return f"Unknown tool '{name}'", True
    err = validate_input(tool, args)
    if err:
        return f"Invalid input for {name}: {err}", True
    try:
        result = await asyncio.wait_for(tool.handler(ctx, args), timeout=120)
    except IntegrationError as exc:
        return str(exc), True
    except asyncio.TimeoutError:
        return f"{name} timed out after 120s", True
    except Exception as exc:  # noqa: BLE001
        return f"{name} failed: {type(exc).__name__}: {exc}", True
    text = json.dumps(result, default=str, ensure_ascii=False)
    limit = get_settings().tool_result_max_chars
    if len(text) > limit:
        text = (text[:limit] + f"\n...[RESULT TRUNCATED: {len(text) - limit} of {len(text)} chars omitted. "
                "Narrow the query (smaller limit, specific build/line range/path) to see the rest.]")
    return text, False
