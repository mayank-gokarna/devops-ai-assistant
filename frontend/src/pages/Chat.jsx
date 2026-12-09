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

const AGENT_ICONS = { ci: "⚙", code: "⎇", deploy: "⟳", cloud: "☁", tickets: "✎" };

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

// The supervisor's plan for each round, then one card per specialist agent with its own tool calls.
function AgentBoard({ plans, agents, tools }) {
  if (!plans?.length && !agents?.length) return <ToolTrace tools={tools} />;
  const rounds = [...new Set([...(plans || []).map((p) => p.round), ...(agents || []).map((a) => a.round)])].sort();
  return (
    <div className="agent-board">
      {rounds.map((r) => {
        const plan = plans?.find((p) => p.round === r);
        const runs = (agents || []).filter((a) => a.round === r);
        return (
          <div key={r} className="agent-round">
            {plan && (
              <div className="supervisor-line">
                <span className="agent-chip supervisor">✦ Supervisor</span>
                <span className="sub">round {r}</span>
                <span className="plan-text">{plan.reasoning || (plan.tasks.length ? "Dispatching agents" : "No more evidence needed")}</span>
              </div>
            )}
            {runs.length > 0 && (
              <div className="agent-grid">
                {runs.map((a) => (
                  <div key={a.agent + r} className={`agent-card ${a.status}`}>
                    <div className="agent-head">
                      <span className="agent-chip">{AGENT_ICONS[a.agent] || "•"} {a.title}</span>
                      <span className="sub">{a.status === "done" ? "✓ done" : <span className="dots">working</span>}</span>
                    </div>
                    <div className="agent-task">{a.task}</div>
                    <ToolTrace tools={(tools || []).filter((t) => t.agent === a.agent && (t.round ?? a.round) === a.round)} />
                    {a.summary && <details className="agent-report"><summary className="sub">Report to supervisor</summary><Markdown text={a.summary} /></details>}
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function AssistantMessage({ m, live }) {
  return (
    <div className="msg assistant">
      <div className="bubble">
        {m.notes?.map((n, i) => <div key={i} className="status-line">{n}</div>)}
        {live && m.thinking && <div className="thinking">{m.thinkingAgent && <b>{m.thinkingAgent === "supervisor" ? "Supervisor" : "Synthesizer"}: </b>}{m.thinking}</div>}
        <AgentBoard plans={m.plans} agents={m.agents} tools={m.tools} />
        {m.text ? <Markdown text={m.text} /> : live && <div className="sub dots">{m.agents?.length ? "Agents investigating" : "Planning"}</div>}
        {m.error && <div className="alert bad" style={{ marginTop: 8 }}>{m.error}</div>}
      </div>
      {!live && (
        <div className="meta">
          {m.agents?.length ? `${new Set(m.agents.map((a) => a.agent)).size} agents · ` : ""}
          {m.model}{m.usage ? ` · ${(m.usage.input_tokens || 0) + (m.usage.cache_read_input_tokens || 0)} in / ${m.usage.output_tokens || 0} out tokens` : ""}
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
    const acc = { text: "", thinking: "", thinkingAgent: null, tools: [], notes: [], plans: [], agents: [] };
    let round = 0;
    setLive({ ...acc });
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      await streamChat(session.id, msg, (ev) => {
        if (ev.type === "text") acc.text += ev.text;
        else if (ev.type === "thinking") {
          if (ev.agent !== acc.thinkingAgent) { acc.thinking = ""; acc.thinkingAgent = ev.agent; }
          acc.thinking += ev.text;
        } else if (ev.type === "plan") { round = ev.round; acc.plans = [...acc.plans, ev]; }
        else if (ev.type === "agent_start") acc.agents = [...acc.agents, { ...ev, status: "running" }];
        else if (ev.type === "agent_done") acc.agents = acc.agents.map((a) => (a.agent === ev.agent && a.round === ev.round ? { ...a, status: "done", summary: ev.summary } : a));
        else if (ev.type === "tool_call") acc.tools = [...acc.tools.filter((t) => t.id !== ev.id), { id: ev.id, name: ev.name, input: ev.input, agent: ev.agent, round: ev.round ?? round }];
        else if (ev.type === "tool_result") acc.tools = acc.tools.map((t) => (t.id === ev.id ? { ...t, ...ev } : t));
        else if (ev.type === "status") acc.notes = [...acc.notes, ev.text];
        else if (ev.type === "error") acc.error = ev.text;
        setLive({ ...acc });
      }, ctrl.signal);
    } catch (e) {
      if (e.name !== "AbortError") setError(e.message);
    } finally {
      abortRef.current = null;
      // Swap the live message for the saved one in a single render, so the answer never blinks out.
      const saved = await api.get(`/api/chat/sessions/${session.id}`).catch((e) => { setError(e.message); return null; });
      if (saved) setCurrent(saved);
      setLive(null);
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
              <p className="sub">A supervisor agent plans the investigation and sends specialist agents (CI, code, deployment,
                cloud, tickets) to gather evidence in parallel, then the findings are merged into one answer. Every tool is
                read-only — any change needs human approval.</p>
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
