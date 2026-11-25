import { ago } from "../api.js";
import { Badge, ErrorBox, Loading, useApi } from "../components/common.jsx";

export default function Dashboard({ connections, investigate, go }) {
  const { data, error, loading, reload } = useApi("/api/dashboard", [connections.length]);

  const totals = (data?.jenkins || []).reduce((a, j) => ({ jobs: a.jobs + j.total, failing: a.failing + j.failing.length, building: a.building + j.building }), { jobs: 0, failing: 0, building: 0 });
  const argo = (data?.argocd || []).reduce((a, x) => ({ apps: a.apps + x.total, problems: a.problems + x.problems.length, oos: a.oos + x.out_of_sync }), { apps: 0, problems: 0, oos: 0 });

  return (
    <div className="page">
      <div className="page-head">
        <h1>Dashboard</h1>
        <span className="sub">Live status across your CI/CD systems</span>
        <span className="spacer" />
        <button className="btn ai" onClick={() => investigate("Give me a health overview: which Jenkins jobs are failing, which Argo CD apps are out of sync or unhealthy, and whether recent Git changes explain them. Prioritise by impact.")}>✦ AI health check</button>
        <button className="btn" onClick={reload}>Refresh</button>
      </div>
      {connections.length === 0 && (
        <div className="alert info">No integrations yet. <a href="#/integrations" onClick={() => go("integrations")}>Open Integrations</a> to add Jenkins, GitHub, Argo CD, AWS, Jira and JFrog credentials.</div>
      )}
      <ErrorBox error={error} />
      {data?.errors?.map((e) => <div key={e.source} className="alert warn"><b>{e.source}:</b> {e.message}</div>)}
      {loading && !data && <Loading text="Collecting status" />}
      {data && (
        <>
          <div className="grid grid-4" style={{ marginBottom: 16 }}>
            <div className="card stat"><div className="label">Jenkins jobs</div><div className="value">{totals.jobs}</div></div>
            <div className="card stat"><div className="label">Failing / unstable jobs</div><div className="value" style={{ color: totals.failing ? "var(--bad)" : "var(--ok)" }}>{totals.failing}</div></div>
            <div className="card stat"><div className="label">Argo CD apps</div><div className="value">{argo.apps}</div></div>
            <div className="card stat"><div className="label">Apps needing attention</div><div className="value" style={{ color: argo.problems ? "var(--warn)" : "var(--ok)" }}>{argo.problems}</div></div>
          </div>
          <div className="grid grid-2">
            <div className="card">
              <h2>Failing Jenkins jobs</h2>
              {data.jenkins.flatMap((j) => j.failing.map((f) => ({ ...f, connection: j.connection }))).slice(0, 15).map((f) => (
                <div key={f.connection + f.full_name} className="list-item" style={{ cursor: "default" }}>
                  <Badge value={f.status} />
                  <span className="name mono" title={f.full_name}>{f.full_name}</span>
                  <span className="sub" style={{ fontSize: 11 }}>#{f.last_build?.number} · {ago(f.last_build?.timestamp)}</span>
                  <button className="btn sm ai" onClick={() => investigate(`Investigate why Jenkins job "${f.full_name}" (connection "${f.connection}") is ${f.status}. Analyze the latest failed build, find the root cause, check recent commits, and suggest a fix.`)}>✦ Analyze</button>
                </div>
              ))}
              {!totals.failing && <div className="empty">{data.jenkins.length ? "All jobs passing 🎉" : "No Jenkins connection"}</div>}
            </div>
            <div className="card">
              <h2>Argo CD applications needing attention</h2>
              {data.argocd.flatMap((x) => x.problems.map((p) => ({ ...p, connection: x.connection }))).slice(0, 15).map((a) => (
                <div key={a.connection + a.name} className="list-item" style={{ cursor: "default" }}>
                  <span className="name">{a.name}</span>
                  <Badge value={a.sync_status} /><Badge value={a.health_status} />
                  {a.last_operation?.phase && a.last_operation.phase !== "Succeeded" && <Badge value={a.last_operation.phase} />}
                  <button className="btn sm ai" onClick={() => investigate(`Investigate Argo CD application "${a.name}" (connection "${a.connection}"): it is ${a.sync_status} / ${a.health_status}. Find the root cause and suggest a fix.`)}>✦ Analyze</button>
                </div>
              ))}
              {!argo.problems && <div className="empty">{data.argocd.length ? "All applications synced and healthy" : "No Argo CD connection"}</div>}
            </div>
            <div className="card">
              <h2>Recent Jenkins activity</h2>
              <table><tbody>
                {data.jenkins.flatMap((j) => j.recent).sort((a, b) => (b.last_build.timestamp > a.last_build.timestamp ? 1 : -1)).slice(0, 12).map((r) => (
                  <tr key={r.full_name}><td className="mono trunc" style={{ maxWidth: 280 }}>{r.full_name}</td><td>#{r.last_build.number}</td>
                    <td><Badge value={r.building ? "BUILDING" : r.last_build.result} /></td><td className="sub">{ago(r.last_build.timestamp)}</td></tr>
                ))}
              </tbody></table>
              {!data.jenkins.length && <div className="empty">No Jenkins connection</div>}
            </div>
            <div className="card">
              <h2>Recent commits</h2>
              {data.git.map((g) => (
                <div key={g.connection + g.repo}>
                  <h3>{g.repo}</h3>
                  {g.commits.map((c) => (
                    <div key={c.sha} className="list-item" style={{ cursor: "default" }}>
                      <span className="mono">{c.short_sha}</span><span className="name">{c.message.split("\n")[0]}</span>
                      <span className="sub" style={{ fontSize: 11 }}>{c.author} · {ago(c.date)}</span>
                    </div>
                  ))}
                </div>
              ))}
              {!data.git.length && <div className="empty">Set default repositories on a Git connection to see commits here.</div>}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
