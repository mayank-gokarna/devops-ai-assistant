import { useEffect, useState } from "react";
import { ago, qs } from "../api.js";
import { Badge, ConnectionSelect, Diff, ErrorBox, Loading, useApi } from "../components/common.jsx";

function ChangeDetail({ data, title, url, onAnalyze }) {
  const [openFile, setOpenFile] = useState(null);
  const s = data.summary;
  return (
    <div className="card">
      <div className="page-head" style={{ marginBottom: 8 }}>
        <h2 style={{ margin: 0 }} className="trunc">{title}</h2>
        <span className="spacer" />
        <button className="btn ai" onClick={onAnalyze}>✦ Analyze risk with AI</button>
        {url && <a className="btn" href={url} target="_blank" rel="noreferrer">Open ↗</a>}
      </div>
      {(data.message || data.body) && <pre style={{ whiteSpace: "pre-wrap", margin: "0 0 10px" }}>{data.message || data.body}</pre>}
      <div className="btn-row" style={{ marginBottom: 10 }}>
        <span className="badge">{s.files_changed} files</span>
        <span className="badge ok">+{s.additions}</span>
        <span className="badge bad">−{s.deletions}</span>
        {s.risk_flags.map((f) => <span key={f} className="badge warn">⚠ {f}</span>)}
      </div>
      <table><tbody>
        {data.files.map((f) => (
          <tr key={f.path} className="clickable" onClick={() => setOpenFile(openFile === f.path ? null : f.path)}>
            <td>
              <div className="btn-row">
                <span className="mono" style={{ wordBreak: "break-all" }}>{f.path}</span>
                <Badge value={f.status} tone="" />
                {f.categories.map((c) => <span key={c} className="badge info">{c}</span>)}
                <span className="sub">+{f.additions} −{f.deletions}</span>
              </div>
              {openFile === f.path && <div style={{ marginTop: 8 }} onClick={(e) => e.stopPropagation()}><Diff patch={f.patch} /></div>}
            </td>
          </tr>
        ))}
      </tbody></table>
    </div>
  );
}

export default function Git({ connections, investigate }) {
  const [connection, setConnection] = useState(null);
  const [repo, setRepo] = useState("");
  const [branch, setBranch] = useState("");
  const [tab, setTab] = useState("commits");
  const [selected, setSelected] = useState(null); // {type:'commit'|'pr', id}
  const repos = useApi(connection ? `/api/git/repos${qs({ connection })}` : null);
  const branches = useApi(connection && repo ? `/api/git/branches${qs({ connection, repo })}` : null);
  const commits = useApi(connection && repo && tab === "commits" ? `/api/git/commits${qs({ connection, repo, branch })}` : null);
  const pulls = useApi(connection && repo && tab === "pulls" ? `/api/git/pulls${qs({ connection, repo })}` : null);
  const detail = useApi(selected ? (selected.type === "commit"
    ? `/api/git/commit${qs({ connection, repo, sha: selected.id })}`
    : `/api/git/pull${qs({ connection, repo, number: selected.id })}`) : null);

  useEffect(() => { setRepo(""); setSelected(null); }, [connection]);
  useEffect(() => { if (!repo && repos.data?.length) setRepo(repos.data[0].full_name); }, [repos.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setSelected(null); setBranch(""); }, [repo]);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Git</h1>
        <ConnectionSelect connections={connections} kinds={["github", "gitlab"]} value={connection} onChange={setConnection} />
        {repos.data && (
          <select value={repo} onChange={(e) => setRepo(e.target.value)} style={{ width: "auto", maxWidth: 320 }} aria-label="Repository">
            {repos.data.map((r) => <option key={r.full_name} value={r.full_name}>{r.full_name}{r.pinned ? " ★" : ""}</option>)}
          </select>
        )}
        {tab === "commits" && branches.data && (
          <select value={branch} onChange={(e) => setBranch(e.target.value)} style={{ width: "auto" }} aria-label="Branch">
            <option value="">default branch</option>
            {branches.data.map((b) => <option key={b}>{b}</option>)}
          </select>
        )}
      </div>
      <ErrorBox error={repos.error} />
      <div className="split">
        <div className="card" style={{ padding: 0 }}>
          <div className="tabs" style={{ padding: "0 10px", marginBottom: 0 }}>
            <button className={`tab ${tab === "commits" ? "active" : ""}`} onClick={() => setTab("commits")}>Commits</button>
            <button className={`tab ${tab === "pulls" ? "active" : ""}`} onClick={() => setTab("pulls")}>Pull requests</button>
          </div>
          {(commits.loading || pulls.loading) && <Loading />}
          <div style={{ padding: "0 10px" }}><ErrorBox error={commits.error || pulls.error} /></div>
          <div className="list">
            {tab === "commits" && commits.data?.map((c) => (
              <div key={c.sha} className={`list-item ${selected?.id === c.sha ? "selected" : ""}`} onClick={() => setSelected({ type: "commit", id: c.sha })}>
                <span className="mono">{c.short_sha}</span>
                <span className="name" title={c.message}>{c.message.split("\n")[0]}</span>
                <span className="sub" style={{ fontSize: 11 }}>{c.author} · {ago(c.date)}</span>
              </div>
            ))}
            {tab === "pulls" && pulls.data?.map((p) => (
              <div key={p.number} className={`list-item ${selected?.id === p.number ? "selected" : ""}`} onClick={() => setSelected({ type: "pr", id: p.number })}>
                <span className="mono">#{p.number}</span>
                <span className="name" title={p.title}>{p.title}</span>
                <Badge value={p.state} />
              </div>
            ))}
          </div>
        </div>
        <div>
          {!selected && <div className="card empty">Select a commit or pull request to see the diff and risk analysis.</div>}
          {selected && detail.loading && <Loading />}
          <ErrorBox error={detail.error} />
          {selected && detail.data && (
            <ChangeDetail data={detail.data}
              title={selected.type === "commit" ? `Commit ${detail.data.sha.slice(0, 10)} · ${detail.data.author}` : `#${detail.data.number} ${detail.data.title}`}
              url={detail.data.url}
              onAnalyze={() => investigate(selected.type === "commit"
                ? `Review commit ${detail.data.sha} in ${repo} (connection "${connection}"). Explain what it changes, identify risks (build, deployment, config, dependencies, secrets) and check whether any Jenkins build or Argo CD deployment of this revision failed.`
                : `Review pull request #${detail.data.number} in ${repo} (connection "${connection}"). Explain the change, identify risks that could break CI/CD or deployments, and check related Jenkins builds / Argo CD apps.`)} />
          )}
        </div>
      </div>
    </div>
  );
}
