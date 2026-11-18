import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { marked } from "marked";
import DOMPurify from "dompurify";
import { api } from "../api.js";

// --- data loading hook ---------------------------------------------------------------------------
export function useApi(path, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: !!path });
  const reqId = useRef(0);
  const load = useCallback(async () => {
    if (!path) { setState({ data: null, error: null, loading: false }); return; }
    const id = ++reqId.current;
    setState((s) => ({ ...s, loading: true, error: null }));
    try {
      const data = await api.get(path);
      if (id === reqId.current) setState({ data, error: null, loading: false });
    } catch (e) {
      if (id === reqId.current) setState({ data: null, error: e.message, loading: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ...deps]);
  useEffect(() => { load(); }, [load]);
  return { ...state, reload: load };
}

// --- status badges -------------------------------------------------------------------------------
const TONES = {
  success: "ok", SUCCESS: "ok", Synced: "ok", Healthy: "ok", Succeeded: "ok", merged: "info", executed: "ok",
  failure: "bad", FAILURE: "bad", FAILED: "bad", Degraded: "bad", Failed: "bad", Error: "bad", failed: "bad",
  rejected: "bad", Missing: "bad",
  unstable: "warn", UNSTABLE: "warn", OutOfSync: "warn", Progressing: "warn", Suspended: "warn", pending: "warn",
  blocked: "warn", BUILDING: "accent", IN_PROGRESS: "accent", Running: "accent", open: "accent", opened: "accent",
  aborted: "", ABORTED: "", SUCCESSFUL: "ok",
};
export function Badge({ value, tone }) {
  if (value == null || value === "") return <span className="badge">—</span>;
  return <span className={`badge ${tone ?? TONES[value] ?? ""}`}>{String(value)}</span>;
}

export function ErrorBox({ error }) {
  return error ? <div className="alert bad">{error}</div> : null;
}

export function Loading({ text = "Loading" }) {
  return <div className="loading dots">{text}</div>;
}

// --- connection selector -------------------------------------------------------------------------
export function ConnectionSelect({ connections, kinds, value, onChange }) {
  const opts = (connections || []).filter((c) => kinds.includes(c.kind) && c.enabled);
  useEffect(() => {
    if (!value && opts.length) onChange(opts[0].name);
  }, [opts.length]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!opts.length) return <span className="badge warn">No connection configured</span>;
  return (
    <select value={value || ""} onChange={(e) => onChange(e.target.value)} aria-label="Connection">
      {opts.map((c) => <option key={c.id} value={c.name}>{c.name} ({c.kind})</option>)}
    </select>
  );
}

// --- markdown ------------------------------------------------------------------------------------
marked.setOptions({ gfm: true, breaks: false });
export function Markdown({ text }) {
  const html = useMemo(() => DOMPurify.sanitize(marked.parse(text || "")), [text]);
  return <div className="md" dangerouslySetInnerHTML={{ __html: html }} />;
}

// --- log viewer ----------------------------------------------------------------------------------
const ERR_RE = /(ERROR|FATAL|Exception|BUILD FAILED|Finished: FAILURE|npm ERR!|exit code [1-9]|Traceback|FAILED)/i;
const WARN_RE = /\b(WARN|WARNING|DEPRECATED)\b/i;

export function LogViewer({ text, findings, focusLine }) {
  const [filter, setFilter] = useState("");
  const [onlyProblems, setOnlyProblems] = useState(false);
  const ref = useRef(null);
  const lines = useMemo(() => (text || "").split("\n"), [text]);
  const errLines = useMemo(() => new Set((findings?.errors || []).map((f) => f.line)), [findings]);
  const warnLines = useMemo(() => new Set((findings?.warnings || []).map((f) => f.line)), [findings]);

  const rows = useMemo(() => {
    const f = filter.toLowerCase();
    const out = [];
    lines.forEach((l, i) => {
      const n = i + 1;
      const err = errLines.has(n) || (!findings && ERR_RE.test(l));
      const warn = !err && (warnLines.has(n) || (!findings && WARN_RE.test(l)));
      if (onlyProblems && !err && !warn) return;
      if (f && !l.toLowerCase().includes(f)) return;
      out.push({ n, l, cls: err ? "err" : warn ? "warn" : "" });
    });
    return out.slice(0, 20000);
  }, [lines, filter, onlyProblems, errLines, warnLines, findings]);

  useEffect(() => {
    if (!focusLine || !ref.current) return;
    const el = ref.current.querySelector(`[data-ln="${focusLine}"]`);
    if (el) el.scrollIntoView({ block: "center" });
  }, [focusLine, rows]);

  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: "console.log" });
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div>
      <div className="log-toolbar">
        <input type="text" placeholder="Filter lines…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <label className="check" style={{ margin: 0 }}>
          <input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} />
          Errors &amp; warnings only
        </label>
        <span className="sub">{lines.length.toLocaleString()} lines{rows.length >= 20000 ? " (showing first 20,000 matches)" : ""}</span>
        <span style={{ flex: 1 }} />
        <button className="btn sm" onClick={download}>Download</button>
      </div>
      <div className="log" ref={ref}>
        {rows.map((r) => (
          <div key={r.n} data-ln={r.n} className={`log-line ${r.cls} ${r.n === focusLine ? "hit" : ""}`}>
            <span className="ln">{r.n}</span><span>{r.l || " "}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

// --- diff ----------------------------------------------------------------------------------------
export function Diff({ patch }) {
  if (!patch) return <div className="sub">No textual diff (binary or too large).</div>;
  return (
    <div className="diff">
      {patch.split("\n").map((l, i) => (
        <div key={i} className={l.startsWith("@@") ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : ""}>{l || " "}</div>
      ))}
    </div>
  );
}

export function Modal({ title, onClose, children }) {
  useEffect(() => {
    const h = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-label={title}>
        <h2>{title}</h2>
        {children}
      </div>
    </div>
  );
}
