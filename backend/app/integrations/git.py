"""Git hosting integrations (GitHub / GitHub Enterprise, GitLab). Read-only."""

from __future__ import annotations

import fnmatch
from typing import Any
from urllib.parse import quote

from .base import BaseIntegration, IntegrationError

# Files whose changes most often break builds / deployments.
RISKY_PATTERNS: dict[str, list[str]] = {
    "ci_pipeline": ["Jenkinsfile*", "*.jenkinsfile", ".gitlab-ci.yml", ".github/workflows/*", "azure-pipelines.yml"],
    "container": ["Dockerfile*", "*.dockerfile", "docker-compose*.yml", ".dockerignore"],
    "kubernetes": ["*.yaml", "*.yml", "kustomization.yaml", "*/k8s/*", "*/manifests/*"],
    "helm": ["Chart.yaml", "values*.yaml", "*/templates/*"],
    "argocd": ["*application*.yaml", "*/argocd/*", "*appset*.yaml"],
    "terraform": ["*.tf", "*.tfvars", "*.hcl"],
    "dependencies": ["requirements*.txt", "pyproject.toml", "poetry.lock", "package.json", "package-lock.json",
                     "yarn.lock", "pnpm-lock.yaml", "pom.xml", "build.gradle*", "go.mod", "go.sum", "Gemfile*",
                     "*.csproj", "Cargo.toml"],
    "config": ["*.properties", "*.env", "*.ini", "*.conf", "*.toml", "*.json", "settings*.py", "application*.yml"],
    "secrets_risk": ["*.pem", "*.key", "*id_rsa*", "*.p12", "*secret*", "*credentials*"],
}


def classify_file(path: str) -> list[str]:
    name = path.rsplit("/", 1)[-1]
    cats = []
    for cat, pats in RISKY_PATTERNS.items():
        if any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in pats):
            cats.append(cat)
    return cats


def summarise_files(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Annotate changed files with risk categories and produce a risk summary."""
    by_cat: dict[str, list[str]] = {}
    for f in files:
        f["categories"] = classify_file(f["path"])
        for c in f["categories"]:
            by_cat.setdefault(c, []).append(f["path"])
    total_add = sum(f.get("additions", 0) or 0 for f in files)
    total_del = sum(f.get("deletions", 0) or 0 for f in files)
    flags = []
    if "secrets_risk" in by_cat:
        flags.append("Possible secret/key material changed")
    if {"ci_pipeline", "container"} & by_cat.keys():
        flags.append("Build pipeline or container definition changed")
    if {"kubernetes", "helm", "argocd"} & by_cat.keys():
        flags.append("Deployment manifests changed")
    if "dependencies" in by_cat:
        flags.append("Dependencies changed")
    if any(f.get("status") in ("removed", "deleted") for f in files):
        flags.append("Files deleted")
    if total_add + total_del > 1000:
        flags.append("Large change set (>1000 lines)")
    return {"files_changed": len(files), "additions": total_add, "deletions": total_del,
            "categories": by_cat, "risk_flags": flags}


def _cap_patch(patch: str | None, limit: int) -> tuple[str | None, bool]:
    if patch is None or len(patch) <= limit:
        return patch, False
    return patch[:limit] + f"\n... [patch truncated: {len(patch) - limit} more chars]", True


class GitProviderBase(BaseIntegration):
    """Common interface implemented by GitHub and GitLab."""

    def default_repos(self) -> list[str]:
        return list(self.cfg.options.get("repositories") or [])

    async def list_repos(self, limit: int = 50) -> list[dict[str, Any]]: ...
    async def list_branches(self, repo: str) -> list[str]: ...
    async def list_commits(self, repo: str, branch: str | None = None, since: str | None = None,
                           path: str | None = None, limit: int = 20) -> list[dict[str, Any]]: ...
    async def get_commit(self, repo: str, sha: str, patch_limit: int = 4000) -> dict[str, Any]: ...
    async def list_pull_requests(self, repo: str, state: str = "all", limit: int = 20) -> list[dict[str, Any]]: ...
    async def get_pull_request(self, repo: str, number: int, patch_limit: int = 4000) -> dict[str, Any]: ...
    async def compare(self, repo: str, base: str, head: str, patch_limit: int = 3000) -> dict[str, Any]: ...
    async def get_file(self, repo: str, path: str, ref: str | None = None) -> str: ...


class GitHubIntegration(GitProviderBase):
    kind = "github"
    display_name = "GitHub"

    def auth_headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.cfg.secret:
            h["Authorization"] = f"Bearer {self.cfg.secret}"
        return h

    async def test_connection(self) -> str:
        if self.cfg.secret:
            me = await self.get_json("/user")
            return f"Connected to GitHub as {me.get('login')}"
        await self.get_json("/rate_limit")
        return "Connected to GitHub anonymously (public repositories only, low rate limits)"

    async def list_repos(self, limit: int = 50) -> list[dict[str, Any]]:
        org = self.cfg.options.get("organization")
        path = f"/orgs/{quote(org)}/repos" if org else "/user/repos"
        data = await self.get_json(path, per_page=min(limit, 100), sort="pushed")
        repos = [{"full_name": r["full_name"], "default_branch": r.get("default_branch"),
                  "private": r.get("private"), "pushed_at": r.get("pushed_at"), "url": r.get("html_url")} for r in data]
        known = {r["full_name"] for r in repos}
        repos = [{"full_name": n, "default_branch": None, "pinned": True} for n in self.default_repos() if n not in known] + repos
        return repos

    async def list_branches(self, repo: str) -> list[str]:
        data = await self.get_json(f"/repos/{repo}/branches", per_page=100)
        return [b["name"] for b in data]

    async def list_commits(self, repo, branch=None, since=None, path=None, limit=20):
        data = await self.get_json(f"/repos/{repo}/commits", sha=branch, since=since, path=path, per_page=min(limit, 100))
        return [{
            "sha": c["sha"], "short_sha": c["sha"][:8],
            "message": c["commit"]["message"][:500],
            "author": (c["commit"].get("author") or {}).get("name"),
            "date": (c["commit"].get("author") or {}).get("date"),
            "url": c.get("html_url"),
        } for c in data]

    def _files(self, files: list[dict[str, Any]], patch_limit: int) -> list[dict[str, Any]]:
        out = []
        for f in files or []:
            patch, truncated = _cap_patch(f.get("patch"), patch_limit)
            out.append({"path": f["filename"], "status": f.get("status"), "additions": f.get("additions"),
                        "deletions": f.get("deletions"), "patch": patch, "patch_truncated": truncated,
                        "previous_path": f.get("previous_filename")})
        return out

    async def get_commit(self, repo, sha, patch_limit=4000):
        c = await self.get_json(f"/repos/{repo}/commits/{sha}")
        files = self._files(c.get("files"), patch_limit)
        return {"sha": c["sha"], "message": c["commit"]["message"], "author": c["commit"]["author"]["name"],
                "date": c["commit"]["author"]["date"], "url": c.get("html_url"),
                "parents": [p["sha"] for p in c.get("parents", [])], "files": files, "summary": summarise_files(files)}

    async def list_pull_requests(self, repo, state="all", limit=20):
        data = await self.get_json(f"/repos/{repo}/pulls", state=state, sort="updated", direction="desc",
                                   per_page=min(limit, 100))
        return [{"number": p["number"], "title": p["title"], "state": "merged" if p.get("merged_at") else p["state"],
                 "author": p["user"]["login"], "source_branch": p["head"]["ref"], "target_branch": p["base"]["ref"],
                 "updated_at": p.get("updated_at"), "merged_at": p.get("merged_at"), "url": p.get("html_url"),
                 "merge_commit_sha": p.get("merge_commit_sha")} for p in data]

    async def get_pull_request(self, repo, number, patch_limit=4000):
        p = await self.get_json(f"/repos/{repo}/pulls/{int(number)}")
        files = await self.get_json(f"/repos/{repo}/pulls/{int(number)}/files", per_page=100)
        files = self._files(files, patch_limit)
        return {"number": p["number"], "title": p["title"], "body": (p.get("body") or "")[:3000],
                "state": "merged" if p.get("merged_at") else p["state"], "author": p["user"]["login"],
                "source_branch": p["head"]["ref"], "target_branch": p["base"]["ref"],
                "merged_at": p.get("merged_at"), "merge_commit_sha": p.get("merge_commit_sha"),
                "url": p.get("html_url"), "files": files, "summary": summarise_files(files)}

    async def compare(self, repo, base, head, patch_limit=3000):
        c = await self.get_json(f"/repos/{repo}/compare/{quote(base, safe='')}...{quote(head, safe='')}")
        files = self._files(c.get("files"), patch_limit)
        return {"status": c.get("status"), "ahead_by": c.get("ahead_by"), "behind_by": c.get("behind_by"),
                "commits": [{"sha": x["sha"][:8], "message": x["commit"]["message"][:200],
                             "author": x["commit"]["author"]["name"]} for x in c.get("commits", [])],
                "files": files, "summary": summarise_files(files)}

    async def get_file(self, repo, path, ref=None):
        resp = await self._request("GET", f"/repos/{repo}/contents/{quote(path)}",
                                   params={"ref": ref} if ref else None,
                                   headers={"Accept": "application/vnd.github.raw+json"})
        return resp.text


class GitLabIntegration(GitProviderBase):
    kind = "gitlab"
    display_name = "GitLab"

    def auth_headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.cfg.secret} if self.cfg.secret else {}

    @staticmethod
    def _pid(repo: str) -> str:
        return quote(repo, safe="")  # 'group/project' or numeric id

    async def test_connection(self) -> str:
        me = await self.get_json("/api/v4/user")
        return f"Connected to GitLab as {me.get('username')}"

    async def list_repos(self, limit: int = 50):
        group = self.cfg.options.get("organization")
        path = f"/api/v4/groups/{quote(group, safe='')}/projects" if group else "/api/v4/projects"
        data = await self.get_json(path, membership=None if group else "true", order_by="last_activity_at",
                                   per_page=min(limit, 100), include_subgroups="true" if group else None)
        repos = [{"full_name": p["path_with_namespace"], "default_branch": p.get("default_branch"),
                  "private": p.get("visibility") != "public", "pushed_at": p.get("last_activity_at"),
                  "url": p.get("web_url")} for p in data]
        known = {r["full_name"] for r in repos}
        return [{"full_name": n, "default_branch": None, "pinned": True} for n in self.default_repos() if n not in known] + repos

    async def list_branches(self, repo):
        data = await self.get_json(f"/api/v4/projects/{self._pid(repo)}/repository/branches", per_page=100)
        return [b["name"] for b in data]

    async def list_commits(self, repo, branch=None, since=None, path=None, limit=20):
        data = await self.get_json(f"/api/v4/projects/{self._pid(repo)}/repository/commits", ref_name=branch,
                                   since=since, path=path, per_page=min(limit, 100))
        return [{"sha": c["id"], "short_sha": c["short_id"], "message": c["message"][:500],
                 "author": c.get("author_name"), "date": c.get("committed_date"), "url": c.get("web_url")} for c in data]

    @staticmethod
    def _files(diffs: list[dict[str, Any]], patch_limit: int) -> list[dict[str, Any]]:
        out = []
        for d in diffs or []:
            patch, truncated = _cap_patch(d.get("diff"), patch_limit)
            status = "added" if d.get("new_file") else "removed" if d.get("deleted_file") else \
                "renamed" if d.get("renamed_file") else "modified"
            adds = sum(1 for ln in (d.get("diff") or "").splitlines() if ln.startswith("+") and not ln.startswith("+++"))
            dels = sum(1 for ln in (d.get("diff") or "").splitlines() if ln.startswith("-") and not ln.startswith("---"))
            out.append({"path": d.get("new_path"), "status": status, "additions": adds, "deletions": dels,
                        "patch": patch, "patch_truncated": truncated, "previous_path": d.get("old_path")})
        return out

    async def get_commit(self, repo, sha, patch_limit=4000):
        pid = self._pid(repo)
        c = await self.get_json(f"/api/v4/projects/{pid}/repository/commits/{sha}")
        diffs = await self.get_json(f"/api/v4/projects/{pid}/repository/commits/{sha}/diff", per_page=100)
        files = self._files(diffs, patch_limit)
        return {"sha": c["id"], "message": c["message"], "author": c.get("author_name"),
                "date": c.get("committed_date"), "url": c.get("web_url"), "parents": c.get("parent_ids", []),
                "files": files, "summary": summarise_files(files)}

    async def list_pull_requests(self, repo, state="all", limit=20):
        st = {"open": "opened", "closed": "closed", "merged": "merged"}.get(state, "all")
        data = await self.get_json(f"/api/v4/projects/{self._pid(repo)}/merge_requests", state=st,
                                   order_by="updated_at", per_page=min(limit, 100))
        return [{"number": m["iid"], "title": m["title"], "state": m["state"], "author": m["author"]["username"],
                 "source_branch": m["source_branch"], "target_branch": m["target_branch"],
                 "updated_at": m.get("updated_at"), "merged_at": m.get("merged_at"), "url": m.get("web_url"),
                 "merge_commit_sha": m.get("merge_commit_sha")} for m in data]

    async def get_pull_request(self, repo, number, patch_limit=4000):
        pid = self._pid(repo)
        m = await self.get_json(f"/api/v4/projects/{pid}/merge_requests/{int(number)}")
        diffs = await self.get_json(f"/api/v4/projects/{pid}/merge_requests/{int(number)}/diffs", per_page=100)
        files = self._files(diffs, patch_limit)
        return {"number": m["iid"], "title": m["title"], "body": (m.get("description") or "")[:3000],
                "state": m["state"], "author": m["author"]["username"], "source_branch": m["source_branch"],
                "target_branch": m["target_branch"], "merged_at": m.get("merged_at"),
                "merge_commit_sha": m.get("merge_commit_sha"), "url": m.get("web_url"),
                "files": files, "summary": summarise_files(files)}

    async def compare(self, repo, base, head, patch_limit=3000):
        c = await self.get_json(f"/api/v4/projects/{self._pid(repo)}/repository/compare", **{"from": base, "to": head})
        files = self._files(c.get("diffs"), patch_limit)
        return {"commits": [{"sha": x["short_id"], "message": x["message"][:200], "author": x.get("author_name")}
                            for x in c.get("commits", [])],
                "files": files, "summary": summarise_files(files)}

    async def get_file(self, repo, path, ref=None):
        return await self.get_text(f"/api/v4/projects/{self._pid(repo)}/repository/files/{quote(path, safe='')}/raw",
                                   ref=ref or "HEAD")


def ensure_repo(repo: str | None, integ: GitProviderBase) -> str:
    if repo:
        return repo
    defaults = integ.default_repos()
    if defaults:
        return defaults[0]
    raise IntegrationError("No repository given and no default repository configured on this connection")
