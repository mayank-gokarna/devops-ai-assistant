"""Read-only browsing endpoints used by the Jenkins / Git / Argo CD views and the dashboard."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..ai.tools import ToolContext, build_timeline
from ..db import User, get_db
from ..integrations.base import IntegrationError
from ..integrations.git import ensure_repo
from ..integrations.log_analysis import clean
from ..security.auth import Perm, require
from ..services.connections import list_connection_names, open_client

router = APIRouter(prefix="/api", tags=["explore"])
VIEW = Depends(require(Perm.VIEW))


# --- Jenkins ------------------------------------------------------------------------------------
@router.get("/jenkins/jobs")
async def jenkins_jobs(connection: str | None = None, folder: str | None = None, _: User = VIEW,
                       db: Session = Depends(get_db)):
    async with open_client(db, "jenkins", connection) as j:
        return await j.list_jobs(folder)


@router.get("/jenkins/builds")
async def jenkins_builds(job: str, connection: str | None = None, limit: int = Query(25, le=100), _: User = VIEW,
                         db: Session = Depends(get_db)):
    async with open_client(db, "jenkins", connection) as j:
        return await j.get_builds(job, limit)


@router.get("/jenkins/build")
async def jenkins_build(job: str, number: str = "lastBuild", connection: str | None = None, _: User = VIEW,
                        db: Session = Depends(get_db)):
    async with open_client(db, "jenkins", connection) as j:
        return await j.analyse_build(job, number)


@router.get("/jenkins/console", response_class=PlainTextResponse)
async def jenkins_console(job: str, number: str = "lastBuild", connection: str | None = None, _: User = VIEW,
                          db: Session = Depends(get_db)):
    async with open_client(db, "jenkins", connection) as j:
        return clean(await j.get_console(job, number))


@router.get("/jenkins/stage-log", response_class=PlainTextResponse)
async def jenkins_stage_log(job: str, number: str, node_id: str, connection: str | None = None, _: User = VIEW,
                            db: Session = Depends(get_db)):
    async with open_client(db, "jenkins", connection) as j:
        return clean(await j.get_stage_log(job, number, node_id))


# --- Git ----------------------------------------------------------------------------------------
@router.get("/git/repos")
async def git_repos(connection: str | None = None, _: User = VIEW, db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.list_repos(100)


@router.get("/git/branches")
async def git_branches(repo: str, connection: str | None = None, _: User = VIEW, db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.list_branches(repo)


@router.get("/git/commits")
async def git_commits(repo: str | None = None, branch: str | None = None, connection: str | None = None,
                      limit: int = Query(30, le=100), _: User = VIEW, db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.list_commits(ensure_repo(repo, g), branch, None, None, limit)


@router.get("/git/commit")
async def git_commit(sha: str, repo: str | None = None, connection: str | None = None, _: User = VIEW,
                     db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.get_commit(ensure_repo(repo, g), sha, patch_limit=20000)


@router.get("/git/pulls")
async def git_pulls(repo: str | None = None, state: str = "all", connection: str | None = None, _: User = VIEW,
                    db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.list_pull_requests(ensure_repo(repo, g), state, 30)


@router.get("/git/pull")
async def git_pull(number: int, repo: str | None = None, connection: str | None = None, _: User = VIEW,
                   db: Session = Depends(get_db)):
    async with open_client(db, "git", connection) as g:
        return await g.get_pull_request(ensure_repo(repo, g), number, patch_limit=20000)


# --- Argo CD ------------------------------------------------------------------------------------
@router.get("/argocd/apps")
async def argo_apps(connection: str | None = None, project: str | None = None, _: User = VIEW,
                    db: Session = Depends(get_db)):
    async with open_client(db, "argocd", connection) as c:
        return await c.list_apps(project)


@router.get("/argocd/app")
async def argo_app(app: str, connection: str | None = None, _: User = VIEW, db: Session = Depends(get_db)):
    async with open_client(db, "argocd", connection) as c:
        detail, history, events = await asyncio.gather(c.get_app(app), c.get_history(app), c.get_events(app))
        return {**detail, "history": history, "events": events}


@router.get("/argocd/drift")
async def argo_drift(app: str, connection: str | None = None, _: User = VIEW, db: Session = Depends(get_db)):
    async with open_client(db, "argocd", connection) as c:
        return await c.get_drift(app)


# --- Correlation / dashboard ---------------------------------------------------------------------
@router.get("/timeline")
async def timeline(jenkins_job: str | None = None, git_repo: str | None = None, argocd_app: str | None = None,
                   hours: int = 72, user: User = VIEW, db: Session = Depends(get_db)):
    args = {k: v for k, v in dict(jenkins_job=jenkins_job, git_repo=git_repo, argocd_app=argocd_app,
                                  hours=hours).items() if v}
    return await build_timeline(ToolContext(db=db, user=user), args)


@router.get("/dashboard")
async def dashboard(_: User = VIEW, db: Session = Depends(get_db)):
    names = list_connection_names(db)
    out: dict[str, Any] = {"connections": names, "jenkins": [], "argocd": [], "git": [], "errors": []}

    async def jenkins(name):
        async with open_client(db, "jenkins", name) as j:
            jobs = await j.list_jobs()
        failing = [x for x in jobs if x["status"] in ("failure", "unstable")]
        recent = sorted([x for x in jobs if x.get("last_build") and x["last_build"].get("timestamp")],
                        key=lambda x: x["last_build"]["timestamp"], reverse=True)[:10]
        out["jenkins"].append({"connection": name, "total": len(jobs), "failing": failing[:25],
                               "building": sum(1 for x in jobs if x["building"]),
                               "success": sum(1 for x in jobs if x["status"] == "success"), "recent": recent})

    async def argo(name):
        async with open_client(db, "argocd", name) as c:
            apps = await c.list_apps()
        problems = [a for a in apps if a["sync_status"] != "Synced" or a["health_status"] != "Healthy"
                    or (a["last_operation"] or {}).get("phase") in ("Failed", "Error")]
        out["argocd"].append({"connection": name, "total": len(apps), "problems": problems,
                              "healthy": sum(1 for a in apps if a["health_status"] == "Healthy"),
                              "out_of_sync": sum(1 for a in apps if a["sync_status"] == "OutOfSync")})

    async def git(name):
        async with open_client(db, "git", name) as g:
            repos = g.default_repos()[:3]
            for r in repos:
                out["git"].append({"connection": name, "repo": r, "commits": await g.list_commits(r, limit=5)})

    tasks = [(f"jenkins:{n}", jenkins(n)) for n in names.get("jenkins", [])]
    tasks += [(f"argocd:{n}", argo(n)) for n in names.get("argocd", [])]
    tasks += [(f"git:{n}", git(n)) for n in names.get("github", []) + names.get("gitlab", [])]
    results = await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)
    for (label, _), res in zip(tasks, results):
        if isinstance(res, Exception):
            out["errors"].append({"source": label, "message": str(res) if isinstance(res, IntegrationError)
                                  else f"{type(res).__name__}: {res}"})
    return out
