"""Argo CD REST API client (read-only, plus an approval-gated sync)."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from .base import BaseIntegration


def _summarise_app(a: dict[str, Any]) -> dict[str, Any]:
    md, spec, st = a.get("metadata", {}), a.get("spec", {}), a.get("status", {})
    src = spec.get("source") or (spec.get("sources") or [{}])[0]
    op = st.get("operationState") or {}
    return {
        "name": md.get("name"),
        "namespace": md.get("namespace"),
        "project": spec.get("project"),
        "repo_url": src.get("repoURL"),
        "path": src.get("path") or src.get("chart"),
        "target_revision": src.get("targetRevision"),
        "dest_server": (spec.get("destination") or {}).get("server") or (spec.get("destination") or {}).get("name"),
        "dest_namespace": (spec.get("destination") or {}).get("namespace"),
        "sync_status": (st.get("sync") or {}).get("status"),
        "synced_revision": (st.get("sync") or {}).get("revision"),
        "health_status": (st.get("health") or {}).get("status"),
        "health_message": (st.get("health") or {}).get("message"),
        "auto_sync": bool((spec.get("syncPolicy") or {}).get("automated")),
        "last_operation": {
            "phase": op.get("phase"),
            "message": (op.get("message") or "")[:500],
            "started_at": op.get("startedAt"),
            "finished_at": op.get("finishedAt"),
            "revision": (op.get("syncResult") or {}).get("revision"),
        } if op else None,
        "conditions": [{"type": c.get("type"), "message": (c.get("message") or "")[:500]}
                       for c in st.get("conditions") or []],
        "reconciled_at": st.get("reconciledAt"),
    }


class ArgoCDIntegration(BaseIntegration):
    kind = "argocd"
    display_name = "Argo CD"
    WRITE_METHODS = {"sync_app"}

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.cfg.secret}"} if self.cfg.secret else {}

    async def test_connection(self) -> str:
        info = await self.get_json("/api/version")
        await self.get_json("/api/v1/applications", fields="items.metadata.name")
        return f"Connected to Argo CD {info.get('Version', '')}"

    def _project_filter(self) -> list[str] | None:
        return self.cfg.options.get("projects") or None

    async def list_apps(self, project: str | None = None) -> list[dict[str, Any]]:
        projects = [project] if project else self._project_filter()
        params = {"projects": projects} if projects else {}
        resp = await self._request("GET", "/api/v1/applications", params=params)
        return [_summarise_app(a) for a in resp.json().get("items") or []]

    async def get_app(self, name: str) -> dict[str, Any]:
        a = await self.get_json(f"/api/v1/applications/{quote(name)}")
        summary = _summarise_app(a)
        st = a.get("status", {})
        op = st.get("operationState") or {}
        summary["resources"] = [{
            "kind": r.get("kind"), "name": r.get("name"), "namespace": r.get("namespace"),
            "status": r.get("status"), "health": (r.get("health") or {}).get("status"),
            "health_message": (r.get("health") or {}).get("message"), "requires_pruning": r.get("requiresPruning"),
        } for r in st.get("resources") or []]
        summary["failed_sync_resources"] = [{
            "kind": r.get("kind"), "name": r.get("name"), "namespace": r.get("namespace"),
            "status": r.get("status"), "message": (r.get("message") or "")[:500], "hook_phase": r.get("hookPhase"),
        } for r in (op.get("syncResult") or {}).get("resources") or []
            if r.get("status") not in ("Synced", "Pruned") or r.get("hookPhase") in ("Failed", "Error")]
        return summary

    async def get_history(self, name: str) -> list[dict[str, Any]]:
        a = await self.get_json(f"/api/v1/applications/{quote(name)}")
        hist = (a.get("status") or {}).get("history") or []
        out = []
        for h in reversed(hist):
            src = h.get("source") or (h.get("sources") or [{}])[0]
            out.append({"id": h.get("id"), "revision": h.get("revision") or (h.get("revisions") or [None])[0],
                        "deployed_at": h.get("deployedAt"), "started_at": h.get("deployStartedAt"),
                        "initiated_by": (h.get("initiatedBy") or {}).get("username")
                        or ("automated" if (h.get("initiatedBy") or {}).get("automated") else None),
                        "repo_url": src.get("repoURL"), "path": src.get("path") or src.get("chart"),
                        "target_revision": src.get("targetRevision")})
        return out

    async def get_events(self, name: str, limit: int = 50) -> list[dict[str, Any]]:
        data = await self.get_json(f"/api/v1/applications/{quote(name)}/events")
        items = sorted(data.get("items") or [], key=lambda e: e.get("lastTimestamp") or e.get("eventTime") or "",
                       reverse=True)
        return [{"type": e.get("type"), "reason": e.get("reason"), "message": (e.get("message") or "")[:500],
                 "object": f"{(e.get('involvedObject') or {}).get('kind')}/{(e.get('involvedObject') or {}).get('name')}",
                 "count": e.get("count"), "last_seen": e.get("lastTimestamp") or e.get("eventTime")}
                for e in items[:limit]]

    async def get_drift(self, name: str, max_diff_chars: int = 3000) -> dict[str, Any]:
        """Out-of-sync resources with a compact live-vs-desired diff (configuration drift)."""
        data = await self.get_json(f"/api/v1/applications/{quote(name)}/managed-resources")
        drift = []
        for r in data.get("items") or []:
            # Prefer Argo's normalized/predicted states (defaults applied) to avoid false-positive drift.
            target = r.get("predictedLiveState") or r.get("targetState")
            live = r.get("normalizedLiveState") or r.get("liveState")
            if target == live:
                continue
            entry = {"kind": r.get("kind"), "name": r.get("name"), "namespace": r.get("namespace"),
                     "missing_in_cluster": live in (None, "null", ""),
                     "extra_in_cluster": target in (None, "null", "")}
            try:
                t = json.loads(target) if target and target != "null" else {}
                lv = json.loads(live) if live and live != "null" else {}
                entry["diff"] = _shallow_diff(t, lv, max_diff_chars)
            except (ValueError, TypeError):
                entry["diff"] = None
            drift.append(entry)
        return {"app": name, "drifted_resources": len(drift), "resources": drift}

    async def get_resource_tree(self, name: str) -> list[dict[str, Any]]:
        data = await self.get_json(f"/api/v1/applications/{quote(name)}/resource-tree")
        return [{"kind": n.get("kind"), "name": n.get("name"), "namespace": n.get("namespace"),
                 "health": (n.get("health") or {}).get("status"), "message": (n.get("health") or {}).get("message"),
                 "images": (n.get("images") or [])[:5]}
                for n in data.get("nodes") or [] if (n.get("health") or {}).get("status") not in (None, "Healthy")]

    # --- WRITE (approval-gated; see app.services.actions) ---------------------------------------
    async def sync_app(self, name: str, revision: str | None = None, prune: bool = False) -> str:
        body: dict[str, Any] = {"prune": prune}
        if revision:
            body["revision"] = revision
        await self._request("POST", f"/api/v1/applications/{quote(name)}/sync", json=body, _write_ok=True)
        return f"Sync started for {name}" + (f" at {revision}" if revision else "")


def _shallow_diff(desired: dict[str, Any], live: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """Field-level diff of desired vs live, ignoring status/metadata noise."""
    ignore = {"status", "metadata.managedFields", "metadata.resourceVersion", "metadata.uid",
              "metadata.creationTimestamp", "metadata.generation", "metadata.annotations"}
    diffs: list[dict[str, Any]] = []
    budget = [limit]

    def walk(a: Any, b: Any, path: str):
        if path in ignore or budget[0] <= 0:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                walk(a.get(k), b.get(k), f"{path}.{k}" if path else k)
        elif a != b:
            item = {"path": path, "desired": a, "live": b}
            budget[0] -= len(json.dumps(item, default=str))
            diffs.append(item)

    walk(desired, live, "")
    return diffs
