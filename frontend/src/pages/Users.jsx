import { useState } from "react";
import { api } from "../api.js";
import { Badge, ErrorBox, Loading, Modal, useApi } from "../components/common.jsx";

const ROLE_HELP = {
  viewer: "View dashboards, logs, commits, apps; use the AI assistant.",
  operator: "Viewer + approve/reject proposed actions + audit log.",
  admin: "Everything, including integrations, AI model settings and users.",
};

function UserForm({ existing, onClose, onSaved }) {
  const [form, setForm] = useState({ username: existing?.username || "", password: "", role: existing?.role || "viewer", is_active: existing?.is_active ?? true });
  const [error, setError] = useState(null);
  const save = async () => {
    try {
      const body = { ...form, password: form.password || null };
      if (existing) await api.put(`/api/users/${existing.id}`, body); else await api.post("/api/users", body);
      onSaved();
    } catch (e) { setError(e.message); }
  };
  return (
    <Modal title={existing ? `Edit ${existing.username}` : "Add user"} onClose={onClose}>
      <ErrorBox error={error} />
      <label className="field"><span>Username</span><input type="text" disabled={!!existing} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></label>
      <label className="field"><span>{existing ? "New password (leave blank to keep)" : "Password (min 10 chars)"}</span>
        <input type="password" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
      <label className="field"><span>Role</span>
        <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
          {Object.keys(ROLE_HELP).map((r) => <option key={r}>{r}</option>)}
        </select>
        <div className="help">{ROLE_HELP[form.role]}</div>
      </label>
      <label className="check"><input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />Active</label>
      <div className="btn-row"><span style={{ flex: 1 }} /><button className="btn" onClick={onClose}>Cancel</button><button className="btn primary" onClick={save}>Save</button></div>
    </Modal>
  );
}

function PasswordForm({ onClose }) {
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [msg, setMsg] = useState(null);
  const save = async () => {
    try { await api.post("/api/auth/password", { current_password: cur, new_password: next }); setMsg({ ok: true, text: "Password changed" }); }
    catch (e) { setMsg({ ok: false, text: e.message }); }
  };
  return (
    <Modal title="Change my password" onClose={onClose}>
      {msg && <div className={`alert ${msg.ok ? "ok" : "bad"}`}>{msg.text}</div>}
      <label className="field"><span>Current password</span><input type="password" value={cur} onChange={(e) => setCur(e.target.value)} /></label>
      <label className="field"><span>New password (min 10 chars)</span><input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} /></label>
      <div className="btn-row"><span style={{ flex: 1 }} /><button className="btn" onClick={onClose}>Close</button><button className="btn primary" onClick={save}>Change</button></div>
    </Modal>
  );
}

export default function Users({ user }) {
  const { data, error, loading, reload } = useApi("/api/users");
  const [editing, setEditing] = useState(null);
  const [pw, setPw] = useState(false);
  const remove = async (u) => {
    if (!window.confirm(`Remove user ${u.username}?`)) return;
    await api.del(`/api/users/${u.id}`);
    reload();
  };
  return (
    <div className="page">
      <div className="page-head">
        <h1>Users &amp; roles</h1><span className="spacer" />
        <button className="btn" onClick={() => setPw(true)}>Change my password</button>
        <button className="btn primary" onClick={() => setEditing({})}>+ Add user</button>
      </div>
      <ErrorBox error={error} />
      {loading && !data && <Loading />}
      <div className="card">
        <table><thead><tr><th>User</th><th>Role</th><th>Status</th><th>Permissions</th><th></th></tr></thead>
          <tbody>{data?.filter((u) => !u.username.includes("#deleted")).map((u) => (
            <tr key={u.id}>
              <td><b>{u.username}</b>{u.id === user.id && <span className="sub"> (you)</span>}</td>
              <td><Badge value={u.role} tone={u.role === "admin" ? "info" : u.role === "operator" ? "accent" : ""} /></td>
              <td><Badge value={u.is_active ? "active" : "disabled"} tone={u.is_active ? "ok" : ""} /></td>
              <td className="sub">{u.permissions.join(", ")}</td>
              <td><div className="btn-row">
                <button className="btn sm" onClick={() => setEditing({ existing: u })}>Edit</button>
                {u.id !== user.id && <button className="btn sm danger" onClick={() => remove(u)}>Remove</button>}
              </div></td>
            </tr>
          ))}</tbody></table>
      </div>
      {editing && <UserForm existing={editing.existing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); reload(); }} />}
      {pw && <PasswordForm onClose={() => setPw(false)} />}
    </div>
  );
}
