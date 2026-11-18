import { useCallback, useEffect, useState } from "react";
import { api, auth, setUnauthorizedHandler } from "./api.js";
import { ErrorBox } from "./components/common.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import Chat from "./pages/Chat.jsx";
import Jenkins from "./pages/Jenkins.jsx";
import Git from "./pages/Git.jsx";
import ArgoCD from "./pages/ArgoCD.jsx";
import Integrations from "./pages/Integrations.jsx";
import Approvals from "./pages/Approvals.jsx";
import Users from "./pages/Users.jsx";
import Audit from "./pages/Audit.jsx";

const PAGES = [
  { id: "dashboard", label: "Dashboard", icon: "◧", section: "Overview" },
  { id: "chat", label: "AI Assistant", icon: "✦" },
  { id: "jenkins", label: "Jenkins", icon: "⚙", section: "Explore" },
  { id: "git", label: "Git", icon: "⎇" },
  { id: "argocd", label: "Argo CD", icon: "⟳" },
  { id: "integrations", label: "Integrations", icon: "⚿", section: "Configure" },
  { id: "approvals", label: "Approvals", icon: "✓" },
  { id: "users", label: "Users", icon: "☺", perm: "manage_users" },
  { id: "audit", label: "Audit log", icon: "☰", perm: "view_audit" },
];

function Login({ onLogin }) {
  const [username, setU] = useState("");
  const [password, setP] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.post("/api/auth/login", { username, password });
      auth.set(r.access_token);
      onLogin(r.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="login">
      <form className="card" onSubmit={submit}>
        <div className="brand" style={{ color: "inherit", padding: "0 0 14px" }}>
          <div className="brand-mark" style={{ color: "#fff" }}>⚡</div>
          <span>DevOps AI Assistant</span>
        </div>
        <h1>Sign in</h1>
        <p className="sub" style={{ marginTop: 0 }}>Investigate pipelines, repositories and deployments.</p>
        <ErrorBox error={error} />
        <label className="field"><span>Username</span>
          <input type="text" autoFocus value={username} onChange={(e) => setU(e.target.value)} autoComplete="username" />
        </label>
        <label className="field"><span>Password</span>
          <input type="password" value={password} onChange={(e) => setP(e.target.value)} autoComplete="current-password" />
        </label>
        <button className="btn primary" style={{ width: "100%" }} disabled={busy || !username || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}

const pageFromHash = () => {
  const id = window.location.hash.replace(/^#\/?/, "").split("?")[0];
  return PAGES.some((p) => p.id === id) ? id : "dashboard";
};

export default function App() {
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(!!auth.token);
  const [page, setPage] = useState(pageFromHash());
  const [connections, setConnections] = useState([]);
  const [pendingPrompt, setPendingPrompt] = useState(null);
  const [pendingActions, setPendingActions] = useState(0);

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null));
    if (auth.token) {
      api.get("/api/auth/me").then(setUser).catch(() => auth.set(null)).finally(() => setChecking(false));
    }
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const refreshConnections = useCallback(() => {
    api.get("/api/connections").then(setConnections).catch(() => setConnections([]));
    api.get("/api/actions").then((r) => setPendingActions(r.items.filter((a) => a.status === "pending").length)).catch(() => {});
  }, []);
  useEffect(() => { if (user) refreshConnections(); }, [user, refreshConnections]);

  const go = (id) => { window.location.hash = `/${id}`; setPage(id); };
  const investigate = (prompt) => { setPendingPrompt(prompt); go("chat"); };
  const can = (perm) => !!user?.permissions?.includes(perm);

  if (checking) return <div className="loading dots">Loading</div>;
  if (!user) return <Login onLogin={setUser} />;

  const ctx = { user, can, connections, refreshConnections, investigate, go };
  return (
    <div className="layout">
      <nav className="sidebar">
        <div className="brand"><div className="brand-mark">⚡</div><span>DevOps AI</span></div>
        {PAGES.filter((p) => !p.perm || can(p.perm)).map((p) => (
          <div key={p.id} style={{ display: "contents" }}>
            {p.section && <div className="nav-section">{p.section}</div>}
            <button className={`nav-item ${page === p.id ? "active" : ""}`} onClick={() => go(p.id)}>
              <span aria-hidden>{p.icon}</span>{p.label}
              {p.id === "approvals" && pendingActions > 0 && <span className="count">{pendingActions}</span>}
            </button>
          </div>
        ))}
        <div className="sidebar-foot">
          <div><b style={{ color: "#fff" }}>{user.username}</b> · {user.role}</div>
          <div className="sub" style={{ color: "#6f7f90" }}>Read-only mode</div>
          <button onClick={() => { auth.set(null); setUser(null); }}>Sign out</button>
        </div>
      </nav>
      <main className="main">
        {page === "dashboard" && <Dashboard {...ctx} />}
        {page === "chat" && <Chat {...ctx} pendingPrompt={pendingPrompt} clearPending={() => setPendingPrompt(null)} />}
        {page === "jenkins" && <Jenkins {...ctx} />}
        {page === "git" && <Git {...ctx} />}
        {page === "argocd" && <ArgoCD {...ctx} />}
        {page === "integrations" && <Integrations {...ctx} />}
        {page === "approvals" && <Approvals {...ctx} />}
        {page === "users" && can("manage_users") && <Users {...ctx} />}
        {page === "audit" && can("view_audit") && <Audit {...ctx} />}
      </main>
    </div>
  );
}
