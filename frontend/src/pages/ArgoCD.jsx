import { useEffect, useMemo, useState } from "react";
import { ago, fmtTime, qs } from "../api.js";
import { Badge, ConnectionSelect, ErrorBox, Loading, useApi } from "../components/common.jsx";

function AppDetail({ connection, name, investigate }) {
  const [tab, setTab] = useState("status");
  const { data, error, loading } = useApi(`/api/argocd/app${qs({ connection, app: name })}`);
  const drift = useApi(tab === "drift" ? `/api/argocd/drift${qs({ connection, app: name })}` : null);
  useEffect(() => setTab("status"), [name]);
  if (loading) return <Loading text="Loading application" />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const op = data.last_operation;
  const unhealthy = data.resources.filter((r) => (r.health && r.health !== "Healthy") || r.status !== "Synced");

  return (
    <div className="card">
      <div className="page-head" style={{ marginBottom: 8 }}>
        <h2 style={{ margin: 0 }}>{data.name}</h2>
        <Badge value={data.sync_status} /><Badge value={data.health_status} />
        {data.auto_sync && <span className="badge info">auto-sync</span>}
        <span className="spacer" />
        <button className="btn ai" onClick={() => investigate(
          `Investigate Argo CD application "${data.name}" (connection "${connection}"): sync status ${data.sync_status}, health ${data.health_status}. Find the root cause using app status, events, drift and deployment history, correlate with recent Git commits and Jenkins builds, and suggest a fix.`)}>
          ✦ Analyze with AI
        </button>
      </div>
      <div className="sub" style={{ marginBottom: 10 }}>
        {data.project} · <span className="mono">{data.repo_url}</span> · {data.path} @ {data.target_revision} → {data.dest_namespace} on {data.dest_server}
      </div>
      <div className="tabs">
        {[["status", "Status"], ["history", `History (${data.history.length})`], ["events", `Events (${data.events.length})`], ["drift", "Drift"]].map(([k, l]) => (
          <button key={k} className={`tab ${tab === k ? "active" : ""}`} onClick={() => setTab(k)}>{l}</button>
        ))}
      </div>
      {tab === "status" && (
        <div>
          {data.health_message && <div className="alert warn">{data.health_message}</div>}
          {data.conditions.map((c, i) => <div key={i} className="alert bad"><b>{c.type}:</b> {c.message}</div>)}
          {op && (
            <>
              <h3>Last sync operation</h3>
              <table><tbody>
                <tr><th>Phase</th><td><Badge value={op.phase} /></td></tr>
                <tr><th>Revision</th><td className="mono">{op.revision?.slice(0, 12) || "—"}</td></tr>
                <tr><th>Finished</th><td>{fmtTime(op.finished_at)}</td></tr>
                <tr><th>Message</th><td>{op.message || "—"}</td></tr>
              </tbody></table>
            </>
          )}
          {data.failed_sync_resources.length > 0 && (<>
            <h3>Failed sync resources</h3>
            <table><tbody>{data.failed_sync_resources.map((r, i) => (
              <tr key={i}><td>{r.kind}/{r.name}</td><td><Badge value={r.status} /></td><td>{r.message}</td></tr>
            ))}</tbody></table>
          </>)}
          <h3>Resources {unhealthy.length ? `(${unhealthy.length} need attention)` : ""}</h3>
          <div style={{ maxHeight: 340, overflow: "auto" }}>
            <table><thead><tr><th>Resource</th><th>Namespace</th><th>Sync</th><th>Health</th><th>Message</th></tr></thead>
              <tbody>{[...unhealthy, ...data.resources.filter((r) => !unhealthy.includes(r))].map((r, i) => (
                <tr key={i}><td className="mono">{r.kind}/{r.name}</td><td>{r.namespace}</td><td><Badge value={r.status} /></td>
                  <td><Badge value={r.health} /></td><td className="sub">{r.health_message}</td></tr>
              ))}</tbody></table>
          </div>
        </div>
      )}
      {tab === "history" && (
        <table><thead><tr><th>ID</th><th>Revision</th><th>Deployed</th><th>By</th></tr></thead>
          <tbody>{data.history.map((h) => (
            <tr key={h.id}><td>{h.id}</td><td className="mono">{String(h.revision || "").slice(0, 12)}</td><td>{fmtTime(h.deployed_at)}</td><td>{h.initiated_by || "—"}</td></tr>
          ))}</tbody></table>
      )}
      {tab === "events" && (
        data.events.length ? <table><thead><tr><th>Type</th><th>Reason</th><th>Object</th><th>Message</th><th>Seen</th></tr></thead>
          <tbody>{data.events.map((e, i) => (
            <tr key={i}><td><Badge value={e.type} tone={e.type === "Warning" ? "warn" : ""} /></td><td>{e.reason}</td><td className="mono">{e.object}</td>
              <td>{e.message}</td><td className="sub">{ago(e.last_seen)}{e.count > 1 ? ` ×${e.count}` : ""}</td></tr>
          ))}</tbody></table> : <div className="empty">No events</div>
      )}
      {tab === "drift" && (drift.loading ? <Loading text="Computing drift" /> : drift.error ? <ErrorBox error={drift.error} /> : drift.data && (
        drift.data.drifted_resources === 0 ? <div className="alert ok">No configuration drift: live state matches Git.</div> :
          drift.data.resources.map((r, i) => (
            <div key={i} className="card" style={{ marginBottom: 10, background: "var(--panel-2)" }}>
              <div className="btn-row"><b className="mono">{r.kind}/{r.name}</b><span className="sub">{r.namespace}</span>
                {r.missing_in_cluster && <span className="badge bad">missing in cluster</span>}
                {r.extra_in_cluster && <span className="badge warn">not in Git (would be pruned)</span>}</div>
              {r.diff?.length > 0 && (
                <table style={{ marginTop: 6 }}><thead><tr><th>Field</th><th>Desired (Git)</th><th>Live</th></tr></thead>
                  <tbody>{r.diff.slice(0, 50).map((d, j) => (
                    <tr key={j}><td className="mono">{d.path}</td><td className="mono">{JSON.stringify(d.desired)}</td><td className="mono">{JSON.stringify(d.live)}</td></tr>
                  ))}</tbody></table>
              )}
            </div>
          ))
      ))}
    </div>
  );
}

export default function ArgoCD({ connections, investigate }) {
  const [connection, setConnection] = useState(null);
  const [selected, setSelected] = useState(null);
  const [onlyProblems, setOnlyProblems] = useState(false);
  const [filter, setFilter] = useState("");
  const apps = useApi(connection ? `/api/argocd/apps${qs({ connection })}` : null);
  useEffect(() => setSelected(null), [connection]);
  const visible = useMemo(() => (apps.data || []).filter((a) =>
    (!filter || a.name.includes(filter)) &&
    (!onlyProblems || a.sync_status !== "Synced" || a.health_status !== "Healthy")), [apps.data, filter, onlyProblems]);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Argo CD</h1>
        <ConnectionSelect connections={connections} kinds={["argocd"]} value={connection} onChange={setConnection} />
        <span className="spacer" />
        <button className="btn" onClick={apps.reload} disabled={!connection}>Refresh</button>
      </div>
      <div className="split">
        <div className="card" style={{ padding: 0 }}>
          <div style={{ padding: 10 }}>
            <input type="text" placeholder="Search applications…" value={filter} onChange={(e) => setFilter(e.target.value)} />
            <label className="check" style={{ margin: "8px 0 0" }}><input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} />Only out-of-sync / unhealthy</label>
          </div>
          {apps.loading && <Loading />}
          <div style={{ padding: "0 10px" }}><ErrorBox error={apps.error} /></div>
          <div className="list">
            {visible.map((a) => (
              <div key={a.name} className={`list-item ${selected === a.name ? "selected" : ""}`} onClick={() => setSelected(a.name)}>
                <span className="name">{a.name}</span>
                <Badge value={a.sync_status} /><Badge value={a.health_status} />
              </div>
            ))}
            {apps.data && !visible.length && <div className="empty">No applications</div>}
          </div>
        </div>
        <div>
          {!selected ? <div className="card empty">Select an application.</div>
            : <AppDetail connection={connection} name={selected} investigate={investigate} />}
        </div>
      </div>
    </div>
  );
}
