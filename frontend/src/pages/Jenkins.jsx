import { useEffect, useMemo, useState } from "react";
import { api, ago, fmtDuration, fmtTime, qs } from "../api.js";
import { Badge, ConnectionSelect, ErrorBox, Loading, LogViewer, useApi } from "../components/common.jsx";

function BuildDetail({ connection, job, number, investigate }) {
  const { data, error, loading } = useApi(`/api/jenkins/build${qs({ connection, job, number })}`);
  const [log, setLog] = useState(null);
  const [logErr, setLogErr] = useState(null);
  const [focus, setFocus] = useState(null);
  const [tab, setTab] = useState("summary");

  useEffect(() => {
    setLog(null); setLogErr(null); setFocus(null); setTab("summary");
    api.text(`/api/jenkins/console${qs({ connection, job, number })}`).then(setLog).catch((e) => setLogErr(e.message));
  }, [connection, job, number]);

  if (loading) return <Loading text="Loading build" />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const { build, stages, log_analysis: la } = data;
  const jump = (line) => { setFocus(line); setTab("log"); };

  return (
    <div className="card">
      <div className="page-head" style={{ marginBottom: 10 }}>
        <h2 style={{ margin: 0 }}>{job} #{build.number}</h2>
        <Badge value={build.result} />
        <span className="sub">{fmtTime(build.timestamp)} · {fmtDuration(build.duration_ms)}</span>
        <span className="spacer" />
        <button className="btn ai" onClick={() => investigate(
          `Investigate Jenkins build ${job} #${build.number} (connection "${connection}"). Find the root cause of the ${build.result || "current"} result, correlate it with recent Git changes and any related Argo CD deployment, and suggest a fix.`)}>
          ✦ Analyze with AI
        </button>
        {build.url && <a className="btn" href={build.url} target="_blank" rel="noreferrer">Open in Jenkins ↗</a>}
      </div>
      <div className="tabs">
        {["summary", "log"].map((t) => (
          <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
            {t === "summary" ? `Summary${la.error_count ? ` (${la.error_count} errors)` : ""}` : "Console log"}
          </button>
        ))}
      </div>
      {tab === "summary" && (
        <div>
          <div className="grid grid-4" style={{ marginBottom: 12 }}>
            <div className="stat card"><div className="label">Errors</div><div className="value" style={{ color: la.error_count ? "var(--bad)" : undefined }}>{la.error_count}</div></div>
            <div className="stat card"><div className="label">Warnings</div><div className="value">{la.warning_count}</div></div>
            <div className="stat card"><div className="label">Failed stage</div><div className="value" style={{ fontSize: 16 }}>{data.failed_stages[0]?.name || la.failed_stage_guess || "—"}</div></div>
            <div className="stat card"><div className="label">Log lines</div><div className="value">{la.total_lines.toLocaleString()}</div></div>
          </div>
          {stages.length > 0 && (<>
            <h3>Stages</h3>
            <div className="btn-row" style={{ marginBottom: 8 }}>
              {stages.map((s) => (
                <span key={s.id} title={s.error || ""} className={`badge ${s.status === "SUCCESS" ? "ok" : s.status === "FAILED" ? "bad" : s.status === "UNSTABLE" ? "warn" : ""}`}>
                  {s.name} · {fmtDuration(s.duration_ms)}
                </span>
              ))}
            </div>
            {data.failed_stages.filter((s) => s.error).map((s) => <div key={s.id} className="alert bad"><b>{s.name}:</b> {s.error}</div>)}
          </>)}
          <h3>Build info</h3>
          <table><tbody>
            <tr><th>Triggered by</th><td>{build.causes.join("; ") || "—"}</td></tr>
            <tr><th>Revision</th><td className="mono">{build.revision?.sha?.slice(0, 12) || "—"} {build.revision?.branches?.join(", ")}</td></tr>
            <tr><th>Repositories</th><td className="mono">{build.remote_urls.join(", ") || "—"}</td></tr>
            {Object.keys(build.parameters || {}).length > 0 && <tr><th>Parameters</th><td className="mono">{Object.entries(build.parameters).map(([k, v]) => `${k}=${v}`).join("  ")}</td></tr>}
          </tbody></table>
          {build.changes.length > 0 && (<>
            <h3>Changes in this build</h3>
            <table><tbody>{build.changes.map((c) => (
              <tr key={c.commit}><td className="mono">{c.commit?.slice(0, 8)}</td><td>{c.message}</td><td className="sub">{c.author}</td></tr>
            ))}</tbody></table>
          </>)}
          {la.errors.length > 0 && (<>
            <h3>Errors detected in log</h3>
            <table><thead><tr><th>Line</th><th>Type</th><th>Text</th></tr></thead><tbody>
              {la.errors.slice(0, 40).map((e, i) => (
                <tr key={i} className="clickable" onClick={() => jump(e.line)}>
                  <td className="mono">{e.line}</td><td><Badge value={e.category} tone="bad" /></td><td className="mono" style={{ wordBreak: "break-all" }}>{e.text}</td>
                </tr>
              ))}
            </tbody></table>
          </>)}
          {la.warnings.length > 0 && (
            <details style={{ marginTop: 12 }}>
              <summary className="sub" style={{ cursor: "pointer" }}>{la.warning_count} warnings</summary>
              <table><tbody>{la.warnings.map((w, i) => (
                <tr key={i} className="clickable" onClick={() => jump(w.line)}><td className="mono">{w.line}</td><td className="mono">{w.text}</td></tr>
              ))}</tbody></table>
            </details>
          )}
        </div>
      )}
      {tab === "log" && (logErr ? <ErrorBox error={logErr} /> : log == null ? <Loading text="Loading console" /> :
        <LogViewer text={log} findings={la} focusLine={focus} />)}
    </div>
  );
}

export default function Jenkins({ connections, investigate }) {
  const [connection, setConnection] = useState(null);
  const [filter, setFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [job, setJob] = useState(null);
  const [build, setBuild] = useState(null);
  const jobs = useApi(connection ? `/api/jenkins/jobs${qs({ connection })}` : null);
  const builds = useApi(connection && job ? `/api/jenkins/builds${qs({ connection, job })}` : null);

  useEffect(() => { setJob(null); setBuild(null); }, [connection]);
  useEffect(() => { setBuild(null); }, [job]);

  const visible = useMemo(() => (jobs.data || []).filter((j) =>
    (!filter || j.full_name.toLowerCase().includes(filter.toLowerCase())) && (!statusFilter || j.status === statusFilter)), [jobs.data, filter, statusFilter]);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Jenkins</h1>
        <ConnectionSelect connections={connections} kinds={["jenkins"]} value={connection} onChange={setConnection} />
        <span className="spacer" />
        <button className="btn" onClick={jobs.reload} disabled={!connection}>Refresh</button>
      </div>
      <div className="split">
        <div className="card" style={{ padding: 0 }}>
          <div style={{ padding: 10, display: "flex", gap: 6 }}>
            <input type="text" placeholder="Search jobs…" value={filter} onChange={(e) => setFilter(e.target.value)} />
            <select style={{ width: 120 }} value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="">All</option><option value="failure">Failing</option><option value="unstable">Unstable</option>
              <option value="success">Passing</option><option value="disabled">Disabled</option>
            </select>
          </div>
          {jobs.loading && <Loading text="Loading jobs" />}
          <div style={{ padding: "0 10px" }}><ErrorBox error={jobs.error} /></div>
          <div className="list">
            {visible.map((j) => (
              <div key={j.full_name} className={`list-item ${job === j.full_name ? "selected" : ""}`} onClick={() => setJob(j.full_name)}>
                <Badge value={j.building ? "BUILDING" : j.status} />
                <span className="name" title={j.full_name}>{j.full_name}</span>
                <span className="sub" style={{ fontSize: 11 }}>{ago(j.last_build?.timestamp)}</span>
              </div>
            ))}
            {jobs.data && !visible.length && <div className="empty">No jobs match</div>}
          </div>
        </div>
        <div className="grid" style={{ gap: 16 }}>
          {!job && <div className="card empty">Select a job to see its build history.</div>}
          {job && (
            <div className="card">
              <h2>Build history · <span className="mono">{job}</span></h2>
              {builds.loading && <Loading />}
              <ErrorBox error={builds.error} />
              {builds.data && (
                <div style={{ maxHeight: 300, overflow: "auto" }}>
                  <table>
                    <thead><tr><th>#</th><th>Result</th><th>Started</th><th>Duration</th><th>Cause</th><th>Commits</th></tr></thead>
                    <tbody>
                      {builds.data.map((b) => (
                        <tr key={b.number} className={`clickable ${build === b.number ? "selected" : ""}`} onClick={() => setBuild(b.number)}>
                          <td className="mono">{b.number}</td><td><Badge value={b.result} /></td><td>{fmtTime(b.timestamp)}</td>
                          <td>{fmtDuration(b.duration_ms)}</td><td className="sub trunc" style={{ maxWidth: 200 }}>{b.causes[0]}</td>
                          <td className="sub">{b.changes.length || ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
          {job && build != null && <BuildDetail connection={connection} job={job} number={build} investigate={investigate} />}
        </div>
      </div>
    </div>
  );
}
