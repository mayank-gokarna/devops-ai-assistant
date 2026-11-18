import { useState } from "react";
import { fmtTime, qs } from "../api.js";
import { ErrorBox, Loading, useApi } from "../components/common.jsx";

export default function Audit() {
  const [action, setAction] = useState("");
  const { data, error, loading, reload } = useApi(`/api/audit${qs({ action })}`);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Audit log</h1>
        <select value={action} onChange={(e) => setAction(e.target.value)} style={{ width: "auto" }}>
          <option value="">All events</option><option value="auth">Sign-ins</option><option value="connection">Connections</option>
          <option value="settings">Settings</option><option value="chat">AI chat</option><option value="action">Actions</option><option value="user">Users</option>
        </select>
        <span className="spacer" /><button className="btn" onClick={reload}>Refresh</button>
      </div>
      <ErrorBox error={error} />
      {loading && !data && <Loading />}
      <div className="card">
        <table><thead><tr><th>Time</th><th>Actor</th><th>Event</th><th>Target</th><th>Details</th></tr></thead>
          <tbody>{data?.map((e) => (
            <tr key={e.id}><td className="sub" style={{ whiteSpace: "nowrap" }}>{fmtTime(e.ts)}</td><td>{e.actor}</td><td className="mono">{e.action}</td>
              <td className="mono trunc" style={{ maxWidth: 240 }}>{e.target}</td><td className="mono sub">{Object.keys(e.details || {}).length ? JSON.stringify(e.details) : ""}</td></tr>
          ))}</tbody></table>
      </div>
    </div>
  );
}
