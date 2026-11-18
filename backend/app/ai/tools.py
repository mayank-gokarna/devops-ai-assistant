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
