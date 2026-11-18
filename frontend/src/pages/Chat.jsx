import { useCallback, useEffect, useRef, useState } from "react";
import { api, ago, streamChat } from "../api.js";
import { Badge, ErrorBox, Markdown } from "../components/common.jsx";

const SUGGESTIONS = [
  "Which Jenkins jobs are failing right now, and why?",
  "Show Argo CD applications that are out of sync or unhealthy",
  "What changed in the last 24 hours that could have broken the build?",
  "Investigate the last failed build and suggest a fix",
  "Is there configuration drift in any Argo CD application?",
];

function ToolTrace({ tools }) {
  if (!tools?.length) return null;
  return (
    <div className="tool-trace">
      {tools.map((t) => (
        <details key={t.id}>
          <summary>
            <span aria-hidden>{t.preview === undefined ? "⏳" : t.is_error ? "⚠" : "✓"}</span>
            <span className="mono">{t.name}</span>
            <span className="sub trunc" style={{ flex: 1 }}>
              {t.input && Object.keys(t.input).length ? Object.entries(t.input).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" ") : ""}
            </span>
            {t.size != null && <span className="sub">{(t.size / 1024).toFixed(1)} KB</span>}
          </summary>
          {t.preview !== undefined && <pre>{t.preview}{t.size > (t.preview?.length || 0) ? "\n…" : ""}</pre>}
        </details>
      ))}
    </div>
  );
}

function AssistantMessage({ m, live }) {
  return (
    <div className="msg assistant">
      <div className="bubble">
        {m.notes?.map((n, i) => <div key={i} className="status-line">{n}</div>)}
        {live && m.thinking && <div className="thinking">{m.thinking}</div>}
        <ToolTrace tools={m.tools} />
        {m.text ? <Markdown text={m.text} /> : live && <div className="sub dots">Investigating</div>}
        {m.error && <div className="alert bad" style={{ marginTop: 8 }}>{m.error}</div>}
      </div>
      {!live && (
        <div className="meta">
          {m.model}{m.usage ? ` · ${m.usage.input_tokens + (m.usage.cache_read_input_tokens || 0)} in / ${m.usage.output_tokens} out tokens` : ""}
          {m.ts ? ` · ${ago(m.ts)}` : ""}
        </div>
      )}
    </div>
  );
}

export default function Chat({ pendingPrompt, clearPending, connections, go }) {
  const [sessions, setSessions] = useState([]);
  const [current, setCurrent] = useState(null); // {id, title, transcript}
  const [input, setInput] = useState("");
  const [live, setLive] = useState(null);
  const [error, setError] = useState(null);
  const scrollRef = useRef(null);
  const abortRef = useRef(null);

  const loadSessions = useCallback(() => api.get("/api/chat/sessions").then(setSessions).catch((e) => setError(e.message)), []);
  useEffect(() => { loadSessions(); }, [loadSessions]);
  useEffect(() => { scrollRef.current?.scrollTo(0, scrollRef.current.scrollHeight); }, [current, live]);

  const open = async (id) => {
    setError(null);
    try { setCurrent(await api.get(`/api/chat/sessions/${id}`)); } catch (e) { setError(e.message); }
  };
  const newSession = async () => {
    const s = await api.post("/api/chat/sessions");
    setCurrent(s);
    loadSessions();
    return s;
  };
  const remove = async (id, e) => {
    e.stopPropagation();
    if (!window.confirm("Delete this investigation?")) return;
    await api.del(`/api/chat/sessions/${id}`);
    if (current?.id === id) setCurrent(null);
    loadSessions();
  };

  const send = useCallback(async (text, sessionOverride) => {
    const msg = (text ?? input).trim();
    if (!msg || live) return;
    setError(null);
    setInput("");
    let session = sessionOverride || current;
    if (!session) session = await newSession();
    setCurrent((c) => ({ ...(c || session), transcript: [...((c || session).transcript || []), { role: "user", text: msg, ts: new Date().toISOString() }] }));
    const acc = { text: "", thinking: "", tools: [], notes: [] };
    setLive({ ...acc });
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      await streamChat(session.id, msg, (ev) => {
        if (ev.type === "text") acc.text += ev.text;
        else if (ev.type === "thinking") acc.thinking += ev.text;
        else if (ev.type === "tool_call") acc.tools = [...acc.tools.filter((t) => t.id !== ev.id), { id: ev.id, name: ev.name, input: ev.input }];
        else if (ev.type === "tool_result") acc.tools = acc.tools.map((t) => (t.id === ev.id ? { ...t, ...ev } : t));
        else if (ev.type === "status") acc.notes = [...acc.notes, ev.text];
        else if (ev.type === "error") acc.error = ev.text;
        setLive({ ...acc });
      }, ctrl.signal);
    } catch (e) {
      if (e.name !== "AbortError") setError(e.message);
    } finally {
      setLive(null);
      abortRef.current = null;
      await open(session.id);
      loadSessions();
    }
  }, [input, live, current]); // eslint-disable-line react-hooks/exhaustive-deps

  // Prompt handed over from "Analyze with AI" buttons elsewhere in the app: always a fresh investigation.
  useEffect(() => {
    if (!pendingPrompt) return;
    const p = pendingPrompt;
    clearPending();
    newSession().then((s) => send(p, s));
  }, [pendingPrompt]); // eslint-disable-line react-hooks/exhaustive-deps

  const transcript = current?.transcript || [];
  const noConnections = connections.length === 0;

  return (
    <div className="chat">
      <aside className="chat-sessions">
        <div className="head"><button className="btn primary" style={{ width: "100%" }} onClick={() => { setCurrent(null); setInput(""); }}>+ New investigation</button></div>
        <div className="items">
          {sessions.map((s) => (
            <div key={s.id} className={`item ${current?.id === s.id ? "active" : ""}`} onClick={() => open(s.id)}>
              <span className="t" title={s.title}>{s.title}</span>
              <span className="sub" style={{ fontSize: 11 }}>{ago(s.updated_at)}</span>
              <button className="btn sm danger" style={{ padding: "0 6px" }} onClick={(e) => remove(s.id, e)} aria-label="Delete">×</button>
            </div>
          ))}
          {!sessions.length && <div className="empty">No investigations yet</div>}
        </div>
      </aside>
      <section className="chat-main">
        <div className="messages" ref={scrollRef}>
          <ErrorBox error={error} />
          {!transcript.length && !live && (
            <div style={{ maxWidth: 720, margin: "8vh auto 0", textAlign: "center" }}>
              <h1 style={{ fontSize: 22, marginBottom: 6 }}>What should we investigate?</h1>
              <p className="sub">I can read Jenkins builds and logs, Git commits and pull requests, and Argo CD applications, then
                correlate them to find root causes. I never change anything — actions need human approval.</p>
              {noConnections && <div className="alert warn">No integrations configured yet. <a href="#/integrations" onClick={() => go("integrations")}>Add Jenkins, Git or Argo CD credentials</a> first.</div>}
              <div className="suggestions">
                {SUGGESTIONS.map((s) => <button key={s} className="suggestion" onClick={() => send(s)}>{s}</button>)}
              </div>
            </div>
          )}
          {transcript.map((m, i) => m.role === "user"
            ? <div key={i} className="msg user"><div className="bubble">{m.text}</div><div className="meta">{m.user || "you"} · {ago(m.ts)}</div></div>
            : <AssistantMessage key={i} m={m} />)}
          {live && <AssistantMessage m={live} live />}
        </div>
        <div className="composer">
          <div className="composer-inner">
            <textarea rows={2} placeholder="Ask about a failing build, a deployment, recent changes… (Enter to send, Shift+Enter for newline)"
              value={input} onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
            {live
              ? <button className="btn" onClick={() => abortRef.current?.abort()}>Stop viewing</button>
              : <button className="btn primary" onClick={() => send()} disabled={!input.trim()}>Send</button>}
          </div>
          <div className="sub" style={{ maxWidth: 980, margin: "6px auto 0", fontSize: 12 }}>
            <Badge value="read-only" tone="ok" /> The assistant can only read data. AI output can be wrong — verify before acting.
          </div>
        </div>
      </section>
    </div>
  );
}
