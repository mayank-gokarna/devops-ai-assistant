import { useState } from "react";
import { api, fmtTime } from "../api.js";
import { Badge, ErrorBox, Loading, useApi } from "../components/common.jsx";

export default function Approvals({ can, refreshConnections }) {
  const { data, error, loading, reload } = useApi("/api/actions");
  const [msg, setMsg] = useState(null);
  const canApprove = can("approve_actions");

  const decide = async (a, approve) => {
    const verb = approve ? "APPROVE and execute" : "reject";
    if (!window.confirm(`${verb} ${a.action_type} with ${JSON.stringify(a.params)} on "${a.connection}"?`)) return;
    try {
      const r = await api.post(`/api/actions/${a.id}/decision`, { approve });
      setMsg({ ok: r.status === "executed" || r.status === "rejected", text: `#${r.id}: ${r.status}${r.result ? ` — ${r.result}` : ""}` });
    } catch (e) { setMsg({ ok: false, text: e.message }); }
    reload();
    refreshConnections();
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Action approvals</h1>
        <span className="sub">State-changing actions proposed by the AI or users. Nothing runs without explicit approval.</span>
      </div>
      {data && !data.allow_write_actions && (
        <div className="alert info">Read-only mode: write actions are disabled on this server. Approved actions are recorded as <b>blocked</b> and not executed.
          An administrator can enable them with <code>DEVOPS_ALLOW_WRITE_ACTIONS=true</code>.</div>
      )}
      {msg && <div className={`alert ${msg.ok ? "ok" : "warn"}`}>{msg.text}</div>}
      <ErrorBox error={error} />
      {loading && !data && <Loading />}
      {data && (
        <div className="card">
          {!data.items.length ? <div className="empty">No actions have been proposed. Ask the assistant to "prepare a re-run" or "prepare a sync" to create one.</div> : (
            <table>
              <thead><tr><th>#</th><th>Action</th><th>Target</th><th>Rationale</th><th>Requested</th><th>Status</th><th></th></tr></thead>
              <tbody>
                {data.items.map((a) => (
                  <tr key={a.id}>
                    <td>{a.id}</td>
                    <td><b>{data.available[a.action_type] || a.action_type}</b><div className="sub mono">{a.action_type}</div></td>
                    <td className="mono">{a.connection}<div>{JSON.stringify(a.params)}</div></td>
                    <td style={{ maxWidth: 360 }}>{a.rationale}</td>
                    <td className="sub">{a.requested_by}<div>{fmtTime(a.created_at)}</div></td>
                    <td><Badge value={a.status} />{a.decided_by && <div className="sub">by {a.decided_by}</div>}{a.result && <div className="sub">{a.result}</div>}</td>
                    <td>
                      {a.status === "pending" && canApprove && (
                        <div className="btn-row">
                          <button className="btn sm primary" onClick={() => decide(a, true)}>Approve</button>
                          <button className="btn sm danger" onClick={() => decide(a, false)}>Reject</button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
