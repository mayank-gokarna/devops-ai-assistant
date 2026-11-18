"""Jenkins REST API client (read-only, plus an approval-gated build trigger)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from .base import BaseIntegration, IntegrationError
from .log_analysis import analyse_log, slice_lines

_JOB_FIELDS = "name,fullName,url,color,_class,description,lastBuild[number,result,timestamp,duration,building]"


def job_path(full_name: str) -> str:
    """'folder/sub/job' -> '/job/folder/job/sub/job/job'."""
    parts = [p for p in full_name.strip("/").split("/") if p]
    if not parts:
        raise IntegrationError("Job name is required")
    return "".join(f"/job/{quote(p, safe='')}" for p in parts)


def _ts(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _status_from_color(color: str | None) -> str:
    if not color:
        return "unknown"
    base = color.replace("_anime", "")
    return {
        "blue": "success", "green": "success", "red": "failure", "yellow": "unstable",
        "aborted": "aborted", "disabled": "disabled", "notbuilt": "not_built", "grey": "not_built",
    }.get(base, base)


class JenkinsIntegration(BaseIntegration):
    kind = "jenkins"
    display_name = "Jenkins"
    WRITE_METHODS = {"trigger_build"}

    def auth(self):
        if self.cfg.username and self.cfg.secret:
            return (self.cfg.username, self.cfg.secret)  # user + API token (basic auth)
        return None

    async def test_connection(self) -> str:
        data = await self.get_json("/api/json", tree="mode,nodeDescription,useSecurity")
        who = await self.get_json("/me/api/json", tree="fullName,id")
        return f"Connected to Jenkins ({data.get('nodeDescription', 'controller')}) as {who.get('fullName') or who.get('id')}"

    # --- jobs --------------------------------------------------------------------------------
    async def list_jobs(self, folder: str | None = None, depth: int = 3) -> list[dict[str, Any]]:
        """Flattened job list, descending into folders / multibranch projects up to ``depth`` levels."""
        tree = "jobs[" + _JOB_FIELDS + "]"
        for _ in range(depth - 1):
            tree = "jobs[" + _JOB_FIELDS + "," + tree + "]"
        prefix = job_path(folder) if folder else ""
        data = await self.get_json(f"{prefix}/api/json", tree=tree)
        out: list[dict[str, Any]] = []

        def walk(jobs: list[dict[str, Any]]):
            for j in jobs or []:
                cls = j.get("_class", "")
                is_folder = "jobs" in j and ("Folder" in cls or "MultiBranch" in cls or "OrganizationFolder" in cls)
                if is_folder:
                    walk(j.get("jobs", []))
                    continue
                lb = j.get("lastBuild") or {}
                out.append({
                    "name": j.get("name"),
                    "full_name": j.get("fullName") or j.get("name"),
                    "url": j.get("url"),
                    "type": cls.split(".")[-1],
                    "status": _status_from_color(j.get("color")),
                    "building": bool(lb.get("building")) or (j.get("color") or "").endswith("_anime"),
                    "last_build": {
                        "number": lb.get("number"),
                        "result": lb.get("result"),
                        "timestamp": _ts(lb.get("timestamp")),
                        "duration_ms": lb.get("duration"),
                    } if lb else None,
                })

        walk(data.get("jobs", []))
        return out

    async def get_builds(self, job: str, limit: int = 20) -> list[dict[str, Any]]:
        tree = (f"builds[number,result,timestamp,duration,building,url,displayName,"
                f"actions[causes[shortDescription,userId],lastBuiltRevision[SHA1,branch[name]],remoteUrls],"
                f"changeSets[items[commitId,msg,author[fullName],timestamp]]]{{0,{int(limit)}}}")
        data = await self.get_json(f"{job_path(job)}/api/json", tree=tree)
        return [self._norm_build(b) for b in data.get("builds", [])]

    async def get_build(self, job: str, number: int | str = "lastBuild") -> dict[str, Any]:
        data = await self.get_json(f"{job_path(job)}/{number}/api/json")
        return self._norm_build(data, detailed=True)

    def _norm_build(self, b: dict[str, Any], detailed: bool = False) -> dict[str, Any]:
        causes, revision, remotes, params = [], None, [], {}
        for a in b.get("actions") or []:
            if not isinstance(a, dict):
                continue
            for c in a.get("causes") or []:
                causes.append(c.get("shortDescription"))
            if a.get("lastBuiltRevision"):
                r = a["lastBuiltRevision"]
                revision = {"sha": r.get("SHA1"), "branches": [x.get("name") for x in r.get("branch") or []]}
            remotes += a.get("remoteUrls") or []
            for p in a.get("parameters") or []:
                name = p.get("name", "")
                params[name] = "***" if p.get("_class", "").endswith("PasswordParameterValue") else p.get("value")
        changes = []
        for cs in b.get("changeSets") or []:
            for it in cs.get("items") or []:
                changes.append({
                    "commit": it.get("commitId"),
                    "message": (it.get("msg") or "")[:300],
                    "author": (it.get("author") or {}).get("fullName"),
                })
        out = {
            "number": b.get("number"),
            "display_name": b.get("displayName"),
            "result": b.get("result") or ("BUILDING" if b.get("building") else None),
            "building": b.get("building", False),
            "timestamp": _ts(b.get("timestamp")),
            "duration_ms": b.get("duration"),
            "url": b.get("url"),
            "causes": causes,
            "revision": revision,
            "remote_urls": sorted(set(remotes)),
            "changes": changes,
        }
        if detailed:
            out["parameters"] = params
            out["description"] = b.get("description")
        return out

    # --- pipeline stages ---------------------------------------------------------------------
    async def get_stages(self, job: str, number: int | str = "lastBuild") -> list[dict[str, Any]]:
        """Pipeline stages via the Pipeline Stage View (wfapi) plugin."""
        try:
            data = await self.get_json(f"{job_path(job)}/{number}/wfapi/describe")
        except IntegrationError as exc:
            if exc.status_code == 404:
                return []  # freestyle job or plugin missing
            raise
        stages = []
        for s in data.get("stages", []):
            stages.append({
                "id": s.get("id"),
                "name": s.get("name"),
                "status": s.get("status"),
                "start": _ts(s.get("startTimeMillis")),
                "duration_ms": s.get("durationMillis"),
                "error": (s.get("error") or {}).get("message"),
            })
        return stages

    async def get_stage_log(self, job: str, number: int | str, node_id: str) -> str:
        """Combined log of all steps in one pipeline stage."""
        desc = await self.get_json(f"{job_path(job)}/{number}/execution/node/{quote(str(node_id))}/wfapi/describe")
        chunks = []
        for flow in desc.get("stageFlowNodes", []):
            fid = flow.get("id")
            try:
                lg = await self.get_json(f"{job_path(job)}/{number}/execution/node/{fid}/wfapi/log")
            except IntegrationError:
                continue
            header = f"--- step: {flow.get('name')} [{flow.get('status')}] {flow.get('parameterDescription') or ''}"
            chunks.append(header + "\n" + (lg.get("text") or ""))
        return "\n".join(chunks)

    # --- console -----------------------------------------------------------------------------
    async def get_console(self, job: str, number: int | str = "lastBuild") -> str:
        return await self.get_text(f"{job_path(job)}/{number}/consoleText")

    async def analyse_build(self, job: str, number: int | str = "lastBuild") -> dict[str, Any]:
        build = await self.get_build(job, number)
        console = await self.get_console(job, build["number"])
        stages = await self.get_stages(job, build["number"])
        analysis = analyse_log(console)
        failed_stages = [s for s in stages if s["status"] in ("FAILED", "UNSTABLE", "ABORTED")]
        return {"build": build, "stages": stages, "failed_stages": failed_stages, "log_analysis": analysis}

    async def console_slice(self, job: str, number: int | str, start: int, count: int) -> dict[str, Any]:
        return slice_lines(await self.get_console(job, number), start, count)

    # --- WRITE (approval-gated; see app.services.actions) ---------------------------------------
    async def trigger_build(self, job: str, parameters: dict[str, Any] | None = None) -> str:
        crumb_headers = {}
        try:
            c = await self.get_json("/crumbIssuer/api/json")
            crumb_headers = {c["crumbRequestField"]: c["crumb"]}
        except IntegrationError:
            pass
        endpoint = "buildWithParameters" if parameters else "build"
        resp = await self._request("POST", f"{job_path(job)}/{endpoint}", params=parameters or None,
                                   headers=crumb_headers, _write_ok=True)
        return f"Build queued for {job} (queue: {resp.headers.get('Location', 'n/a')})"
