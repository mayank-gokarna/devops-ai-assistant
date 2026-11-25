"""JFrog Artifactory integration (read-only, GET requests only)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from .base import BaseIntegration, ConnectionConfig, IntegrationError

A = "/artifactory/api"


class JFrogIntegration(BaseIntegration):
    kind = "jfrog"
    display_name = "JFrog Artifactory"

    def __init__(self, cfg: ConnectionConfig):
        # Accept both https://x.jfrog.io and https://x.jfrog.io/artifactory
        base = cfg.base_url.rstrip("/")
        if base.endswith("/artifactory"):
            base = base[: -len("/artifactory")]
        super().__init__(replace(cfg, base_url=base))

    def auth(self):
        if self.cfg.username and self.cfg.secret:
            return (self.cfg.username, self.cfg.secret)
        return None

    def auth_headers(self) -> dict[str, str]:
        if self.cfg.secret and not self.cfg.username:
            return {"Authorization": f"Bearer {self.cfg.secret}"}  # access / identity token
        return {}

    async def test_connection(self) -> str:
        ping = (await self.get_text(f"{A}/system/ping")).strip()
        if ping != "OK":
            raise IntegrationError(f"JFrog '{self.cfg.name}': unexpected ping response: {ping[:100]}")
        try:
            v = await self.get_json(f"{A}/system/version")
            version = v.get("version", "")
        except IntegrationError:
            version = ""  # version endpoint may need admin rights on some setups
        await self.get_json(f"{A}/repositories")  # proves the token can read
        return f"Connected to Artifactory {version}".strip()

    async def repositories(self, repo_type: str | None = None, package_type: str | None = None) -> list[dict[str, Any]]:
        data = await self.get_json(f"{A}/repositories", type=repo_type, packageType=package_type)
        return [{"key": r.get("key"), "type": r.get("type"), "package_type": r.get("packageType"),
                 "url": r.get("url"), "description": r.get("description")} for r in data]

    async def browse(self, repo: str, path: str = "") -> dict[str, Any]:
        p = quote(path.strip("/"), safe="/")
        data = await self.get_json(f"{A}/storage/{quote(repo)}/{p}" if p else f"{A}/storage/{quote(repo)}")
        if "children" in data:
            return {"repo": repo, "path": path or "/", "folder": True,
                    "children": [{"name": c.get("uri", "").lstrip("/"), "folder": c.get("folder")}
                                 for c in data.get("children", [])][:500]}
        return {"repo": repo, "path": path, "folder": False, "size": data.get("size"), "created": data.get("created"),
                "created_by": data.get("createdBy"), "last_modified": data.get("lastModified"),
                "modified_by": data.get("modifiedBy"), "sha256": (data.get("checksums") or {}).get("sha256"),
                "mime_type": data.get("mimeType")}

    async def search_artifacts(self, name: str, repos: str | None = None, limit: int = 50) -> dict[str, Any]:
        data = await self.get_json(f"{A}/search/artifact", name=name, repos=repos)
        uris = [r.get("uri") for r in data.get("results", [])]
        prefix = f"{self.cfg.base_url}{A}/storage/"
        paths = [u.replace(prefix, "") if u else u for u in uris]
        return {"name": name, "repos": repos, "count": len(paths), "artifacts": paths[:limit],
                "truncated": len(paths) > limit}

    async def docker_tags(self, repo: str, image: str) -> dict[str, Any]:
        try:
            data = await self.get_json(f"{A}/docker/{quote(repo)}/v2/{quote(image, safe='/')}/tags/list")
        except IntegrationError as exc:
            if exc.status_code == 404:
                return {"repo": repo, "image": image, "found": False, "tags": []}
            raise
        tags = data.get("tags") or []
        return {"repo": repo, "image": image, "found": True, "count": len(tags), "tags": tags[-200:]}

    async def builds(self, name: str | None = None, number: str | None = None, limit: int = 20) -> dict[str, Any]:
        if not name:
            data = await self.get_json(f"{A}/build")
            items = sorted(data.get("builds", []), key=lambda b: b.get("lastStarted", ""), reverse=True)
            return {"builds": [{"name": b.get("uri", "").lstrip("/"), "last_started": b.get("lastStarted")}
                               for b in items[:limit]]}
        enc = quote(name, safe="")
        if not number:
            data = await self.get_json(f"{A}/build/{enc}")
            runs = sorted(data.get("buildsNumbers", []), key=lambda b: b.get("started", ""), reverse=True)
            return {"build": name, "runs": [{"number": b.get("uri", "").lstrip("/"), "started": b.get("started")}
                                            for b in runs[:limit]]}
        info = (await self.get_json(f"{A}/build/{enc}/{quote(str(number), safe='')}")).get("buildInfo", {})
        modules = info.get("modules") or []
        return {
            "build": name, "number": info.get("number"), "started": info.get("started"),
            "duration_ms": info.get("durationMillis"), "agent": (info.get("agent") or {}).get("name"),
            "ci_url": info.get("url"), "vcs": [{"revision": v.get("revision"), "url": v.get("url"), "branch": v.get("branch")}
                                              for v in info.get("vcs") or []],
            "modules": [{"id": m.get("id"), "artifacts": [a.get("name") for a in m.get("artifacts") or []][:20],
                         "dependencies": len(m.get("dependencies") or [])} for m in modules[:20]],
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
