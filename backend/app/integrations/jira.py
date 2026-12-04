"""Jira integration (read-only). Supports Jira Cloud (email + API token) and Jira Server / Data Center
(personal access token)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .base import BaseIntegration, IntegrationError

_SEARCH_FIELDS = "summary,status,priority,issuetype,assignee,reporter,created,updated,labels,components,fixVersions,resolution"


class JiraIntegration(BaseIntegration):
    kind = "jira"
    display_name = "Jira"

    @property
    def is_cloud(self) -> bool:
        dep = (self.cfg.options.get("deployment") or "").lower()
        return dep == "cloud" or (dep != "server" and ".atlassian.net" in self.cfg.base_url)

    def auth(self):
        if self.cfg.username and self.cfg.secret:
            return (self.cfg.username, self.cfg.secret)  # Cloud: email + API token
        return None

    def auth_headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.cfg.secret and not self.cfg.username:
            h["Authorization"] = f"Bearer {self.cfg.secret}"  # Server/DC personal access token
        return h

    async def test_connection(self) -> str:
        me = await self.get_json("/rest/api/2/myself")
        info = await self.get_json("/rest/api/2/serverInfo")
        kind = "Cloud" if self.is_cloud else info.get("deploymentType", "Server")
        return f"Connected to Jira {kind} {info.get('version', '')} as {me.get('displayName') or me.get('name')}"

    def _browse(self, key: str) -> str:
        return f"{self.cfg.base_url.rstrip('/')}/browse/{key}"

    def _norm(self, i: dict[str, Any]) -> dict[str, Any]:
        f = i.get("fields") or {}
        name = lambda x: (x or {}).get("displayName") or (x or {}).get("name")  # noqa: E731
        return {
            "key": i.get("key"), "summary": f.get("summary"), "type": name(f.get("issuetype")),
            "status": name(f.get("status")), "priority": name(f.get("priority")),
            "resolution": name(f.get("resolution")), "assignee": name(f.get("assignee")),
            "reporter": name(f.get("reporter")), "created": f.get("created"), "updated": f.get("updated"),
            "labels": f.get("labels") or [], "components": [c.get("name") for c in f.get("components") or []],
            "fix_versions": [v.get("name") for v in f.get("fixVersions") or []], "url": self._browse(i.get("key", "")),
        }

    async def search(self, jql: str, limit: int = 20) -> dict[str, Any]:
        params = {"jql": jql, "maxResults": min(max(limit, 1), 100), "fields": _SEARCH_FIELDS}
        # Jira Cloud retired /search in favour of /search/jql; Server/DC still uses /search.
        paths = ["/rest/api/3/search/jql", "/rest/api/2/search"] if self.is_cloud else ["/rest/api/2/search"]
        last: IntegrationError | None = None
        for p in paths:
            try:
                data = await self.get_json(p, **params)
                issues = [self._norm(i) for i in data.get("issues", [])]
                return {"jql": jql, "count": len(issues), "total": data.get("total"), "issues": issues}
            except IntegrationError as exc:
                last = exc
                if exc.status_code not in (404, 410):
                    raise
        raise last  # type: ignore[misc]

    async def get_issue(self, key: str) -> dict[str, Any]:
        data = await self.get_json(f"/rest/api/2/issue/{quote(key)}", expand="changelog",
                                   fields=_SEARCH_FIELDS + ",description,comment,issuelinks")
        f = data.get("fields") or {}
        out = self._norm(data)
        desc = f.get("description") or ""
        out["description"] = desc[:4000] + ("... [truncated]" if len(desc) > 4000 else "")
        comments = (f.get("comment") or {}).get("comments") or []
        out["comments"] = [{"author": (c.get("author") or {}).get("displayName"), "created": c.get("created"),
                            "body": (c.get("body") or "")[:1500]} for c in comments[-10:]]
        out["links"] = [{"type": (l.get("type") or {}).get("name"),
                         "issue": (l.get("outwardIssue") or l.get("inwardIssue") or {}).get("key")}
                        for l in f.get("issuelinks") or []]
        history = (data.get("changelog") or {}).get("histories") or []
        out["recent_changes"] = [{"when": h.get("created"), "who": (h.get("author") or {}).get("displayName"),
                                  "changes": [f"{it.get('field')}: {it.get('fromString')} -> {it.get('toString')}"
                                              for it in h.get("items", [])]} for h in history[-15:]]
        return out

    async def projects(self, limit: int = 100) -> list[dict[str, Any]]:
        if self.is_cloud:
            data = await self.get_json("/rest/api/2/project/search", maxResults=min(limit, 100))
            items = data.get("values", [])
        else:
            items = await self.get_json("/rest/api/2/project")
        return [{"key": p.get("key"), "name": p.get("name"), "type": p.get("projectTypeKey")} for p in items[:limit]]
