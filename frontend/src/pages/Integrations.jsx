import { useEffect, useState } from "react";
import { api, ago, qs } from "../api.js";
import { Badge, ErrorBox, Loading, Modal, useApi } from "../components/common.jsx";

const ICONS = { jenkins: "J", github: "GH", gitlab: "GL", argocd: "A", aws: "AWS", jira: "JI", jfrog: "JF" };
const PROVIDER_LABELS = {
  anthropic: "Anthropic API (Claude) — API key",
  vscode_lm: "GitHub Copilot via VS Code — Copilot subscription",
  openai_compatible: "OpenAI-compatible endpoint (Ollama, vLLM…)",
};
const BASE_URL_LABELS = {
  anthropic: "Base URL (optional gateway/proxy)",
  vscode_lm: "Bridge URL (optional — auto-detected from the extension)",
  openai_compatible: "Base URL (e.g. http://localhost:11434/v1)",
};

function ConnectionForm({ kind, meta, existing, onClose, onSaved }) {
  const [form, setForm] = useState(() => ({
    name: existing?.name || `${kind}-main`,
    kind,
    base_url: existing?.base_url || meta.default_url || "",
    username: existing?.username || "",
    secret: "",
    verify_ssl: existing?.verify_ssl ?? true,
    enabled: existing?.enabled ?? true,
    options: existing?.options || {},
    sso_cookie: "",
    clear_sso_cookie: false,
  }));
  const [test, setTest] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const setOpt = (k, v) => setForm((f) => ({ ...f, options: { ...f.options, [k]: v } }));

  const payload = () => {
    const options = {};
    for (const o of meta.options) {
      const v = form.options[o.key];
      if (o.type === "list") {
        const arr = Array.isArray(v) ? v : String(v || "").split(",").map((s) => s.trim()).filter(Boolean);
        if (arr.length) options[o.key] = arr;
      } else if (v) options[o.key] = String(v).trim();
    }
    return { ...form, options, username: form.username || null, secret: form.secret || null,
             sso_cookie: form.sso_cookie.trim() || null };
  };

  const runTest = async () => {
    setBusy(true); setTest(null); setError(null);
    try { setTest(await api.post(`/api/connections/test${qs({ conn_id: existing?.id })}`, payload())); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const save = async () => {
    setBusy(true); setError(null);
    try {
      const saved = existing ? await api.put(`/api/connections/${existing.id}`, payload())
                             : await api.post("/api/connections", payload());
      const t = await api.post(`/api/connections/${saved.id}/test`);
      onSaved(t);
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };

  return (
    <Modal title={`${existing ? "Edit" : "Add"} ${meta.label} connection`} onClose={onClose}>
      <ErrorBox error={error} />
      <label className="field"><span>Connection name</span>
        <input type="text" value={form.name} onChange={(e) => set("name", e.target.value)} />
        <div className="help">Letters, numbers, dot, dash, underscore. Used to refer to it in chat (e.g. "jenkins-prod").</div>
      </label>
      {!meta.url_hidden && (
        <label className="field"><span>{kind === "github" || kind === "gitlab" ? "API URL" : "Server URL"}</span>
          <input type="url" placeholder={meta.url_placeholder} value={form.base_url} onChange={(e) => set("base_url", e.target.value)} />
        </label>
      )}
      {meta.username_label && (
        <label className="field"><span>{meta.username_label}</span>
          <input type="text" value={form.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" />
        </label>
      )}
      <label className="field"><span>{meta.secret_label}</span>
        <input type="password" autoComplete="new-password"
          placeholder={existing?.secret_set ? `Stored (${existing.secret_masked}) — leave blank to keep` : ""}
          value={form.secret} onChange={(e) => set("secret", e.target.value)} />
        <div className="help">{meta.secret_help} Stored encrypted; never shown again.</div>
      </label>
      {meta.options.map((o) => (
        <label className="field" key={o.key}><span>{o.label}</span>
          <input type="text" value={Array.isArray(form.options[o.key]) ? form.options[o.key].join(", ") : form.options[o.key] || ""}
            onChange={(e) => setOpt(o.key, e.target.value)} />
        </label>
      ))}
      <details className="card" style={{ padding: "8px 12px", marginBottom: 12, background: "var(--panel-2)" }}
        open={!!existing?.sso_cookie_set}>
        <summary style={{ cursor: "pointer", fontWeight: 500 }}>
          Behind an SSO sign-in page? (e.g. AWS Cognito) {existing?.sso_cookie_set && <Badge value="session cookie stored" tone="info" />}
        </summary>
        <div className="help" style={{ margin: "8px 0" }}>
          Temporary workaround when a login proxy blocks API tokens. Sign in to the site in your browser, open
          DevTools (F12) → <b>Network</b>, reload, click any request to this host, and copy the whole
          <b> Cookie</b> request header. Only <code>AWSELBAuthSessionCookie-*</code> values are kept; everything else
          (including the app's own login cookie) is discarded, so the API token above still controls access.
          The cookie expires with your SSO session; paste a fresh one when the test says it has expired.
        </div>
        <label className="field" style={{ marginBottom: 6 }}><span>Session cookie</span>
          <textarea rows={3} autoComplete="off" spellCheck={false} className="mono"
            placeholder={existing?.sso_cookie_set ? "Stored (encrypted) — leave blank to keep, or paste a fresh one" : "AWSELBAuthSessionCookie-0=...; AWSELBAuthSessionCookie-1=..."}
            value={form.sso_cookie} onChange={(e) => set("sso_cookie", e.target.value)} />
        </label>
        {existing?.sso_cookie_set && (
          <label className="check" style={{ marginBottom: 4 }}>
            <input type="checkbox" checked={form.clear_sso_cookie} onChange={(e) => set("clear_sso_cookie", e.target.checked)} />
            Remove the stored session cookie
          </label>
        )}
      </details>
      <label className="check"><input type="checkbox" checked={form.verify_ssl} onChange={(e) => set("verify_ssl", e.target.checked)} />
        Verify TLS certificates</label>
      <label className="check"><input type="checkbox" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
        Enabled</label>
      {test && <div className={`alert ${test.ok ? "ok" : "bad"}`}>{test.ok ? "✓ " : "✗ "}{test.message}</div>}
      <div className="btn-row">
        <button className="btn" onClick={runTest} disabled={busy || !form.base_url}>Test connection</button>
        <span style={{ flex: 1 }} />
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" onClick={save} disabled={busy || !form.name || !form.base_url}>
          {busy ? "Saving…" : "Save"}
        </button>
      </div>
    </Modal>
  );
}

function LLMSettings({ canManage }) {
  const { data, error, loading, reload } = useApi("/api/settings/llm");
  const [form, setForm] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data) setForm({ provider: data.provider, model: data.model, effort: data.effort, max_tokens: data.max_tokens,
                        base_url: data.base_url || "", api_key: "", fallbacks: data.fallbacks });
  }, [data]);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox error={error} />;
  if (!form) return null;
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      await api.put("/api/settings/llm", { ...form, max_tokens: Number(form.max_tokens), base_url: form.base_url || null,
                                           api_key: form.api_key || null });
      const t = await api.post("/api/settings/llm/test");
      setMsg(t); reload();
    } catch (e) { setMsg({ ok: false, message: e.message }); }
    finally { setBusy(false); }
  };
  const models = data.suggested_models[form.provider] || [];
  return (
    <div>
      <div className="grid grid-2" style={{ gap: 12 }}>
        <label className="field"><span>Provider</span>
          <select value={form.provider} disabled={!canManage} onChange={(e) => {
            const p = e.target.value;
            // Model IDs differ per provider - switch to that provider's first suggestion.
            setForm((f) => ({ ...f, provider: p, model: (data.suggested_models[p] || [])[0] || f.model }));
          }}>
            {data.providers.map((p) => <option key={p} value={p}>{PROVIDER_LABELS[p] || p}</option>)}
          </select>
        </label>
        <label className="field"><span>Model ID</span>
          <input type="text" list="model-suggestions" value={form.model} disabled={!canManage} onChange={(e) => set("model", e.target.value)} />
          <datalist id="model-suggestions">{models.map((m) => <option key={m} value={m} />)}</datalist>
        </label>
        {form.provider === "anthropic" && (
          <label className="field"><span>Effort (reasoning depth vs. cost/latency)</span>
            <select value={form.effort} disabled={!canManage} onChange={(e) => set("effort", e.target.value)}>
              {["low", "medium", "high", "xhigh", "max"].map((x) => <option key={x}>{x}</option>)}
            </select>
          </label>
        )}
        <label className="field"><span>Max output tokens</span>
          <input type="number" min={1024} max={128000} value={form.max_tokens} disabled={!canManage} onChange={(e) => set("max_tokens", e.target.value)} />
        </label>
        <label className="field"><span>{BASE_URL_LABELS[form.provider] || "Base URL"}</span>
          <input type="url" value={form.base_url} disabled={!canManage} onChange={(e) => set("base_url", e.target.value)} />
        </label>
        {form.provider !== "vscode_lm" && (
          <label className="field"><span>API key</span>
            <input type="password" autoComplete="new-password" disabled={!canManage}
              placeholder={data.api_key_set ? `Stored (${data.api_key_masked}, from ${data.api_key_source}) — leave blank to keep` : "Not set"}
              value={form.api_key} onChange={(e) => set("api_key", e.target.value)} />
          </label>
        )}
      </div>
      {form.provider === "vscode_lm" && (
        <div className="alert info">
          Uses the models of your <b>GitHub Copilot</b> subscription through VS Code — no API key needed.
          Requires the <b>DevOps AI Assistant (Copilot bridge)</b> extension running in VS Code on this machine.
          Model ID <code>auto</code> picks a Claude Sonnet model when Copilot offers one; run
          “DevOps AI: List Copilot Models” in VS Code to see the exact names. Usage counts against your Copilot plan's
          request limits.
        </div>
      )}
      {form.provider === "anthropic" && (
        <label className="check"><input type="checkbox" checked={form.fallbacks} disabled={!canManage} onChange={(e) => set("fallbacks", e.target.checked)} />
          Retry on a fallback model if the primary model declines a request (supported models only)</label>
      )}
      {msg && <div className={`alert ${msg.ok ? "ok" : "bad"}`}>{msg.ok ? "✓ " : "✗ "}{msg.message}</div>}
      {canManage && <button className="btn primary" onClick={save} disabled={busy}>{busy ? "Saving…" : "Save & test"}</button>}
    </div>
  );
}

export default function Integrations({ can, connections, refreshConnections }) {
  const { data: kinds, error } = useApi("/api/integrations/kinds");
  const [editing, setEditing] = useState(null); // {kind, existing}
  const [notice, setNotice] = useState(null);
  const canManage = can("manage_integrations");

  const testOne = async (c) => {
    try {
      const r = await api.post(`/api/connections/${c.id}/test`);
      setNotice({ ok: r.ok, message: `${c.name}: ${r.message}` });
    } catch (e) { setNotice({ ok: false, message: e.message }); }
    refreshConnections();
  };
  const remove = async (c) => {
    if (!window.confirm(`Delete connection "${c.name}"? Stored credentials will be removed.`)) return;
    try { await api.del(`/api/connections/${c.id}`); } catch (e) { setNotice({ ok: false, message: e.message }); }
    refreshConnections();
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Integrations</h1>
        <span className="sub">Connect Jenkins, Git and Argo CD. All access is read-only; credentials are encrypted at rest.</span>
      </div>
      <ErrorBox error={error} />
      {!canManage && <div className="alert info">You can view integrations. Only admins can add or change credentials.</div>}
      {notice && <div className={`alert ${notice.ok ? "ok" : "bad"}`}>{notice.message}</div>}

      <div className="grid grid-2">
        {kinds && Object.entries(kinds).map(([kind, meta]) => {
          const list = connections.filter((c) => c.kind === kind);
          return (
            <div className="card integration-card" key={kind}>
              <div className="row">
                <div className={`kind-icon kind-${kind}`}>{ICONS[kind]}</div>
                <div style={{ flex: 1 }}>
                  <div style={{ fontWeight: 600 }}>{meta.label}</div>
                  <div className="sub">{list.length ? `${list.length} connection${list.length > 1 ? "s" : ""}` : "Not connected"}</div>
                </div>
                {canManage && <button className="btn sm primary" onClick={() => setEditing({ kind })}>+ Add</button>}
              </div>
              {list.map((c) => (
                <div key={c.id} className="card" style={{ padding: 10, background: "var(--panel-2)" }}>
                  <div className="row">
                    <b className="trunc">{c.name}</b>
                    {!c.enabled && <Badge value="disabled" tone="" />}
                    {c.last_test_ok === true && <Badge value="connected" tone="ok" />}
                    {c.last_test_ok === false && <Badge value="failing" tone="bad" />}
                    {c.last_test_ok == null && <Badge value="untested" tone="warn" />}
                    {c.sso_cookie_set && <Badge value="SSO cookie" tone="info" />}
                    <span style={{ flex: 1 }} />
                    {canManage && <>
                      <button className="btn sm" onClick={() => testOne(c)}>Test</button>
                      <button className="btn sm" onClick={() => setEditing({ kind, existing: c })}>Edit</button>
                      <button className="btn sm danger" onClick={() => remove(c)}>Delete</button>
                    </>}
                  </div>
                  <div className="url">{c.kind === "aws"
                    ? `AWS · region ${c.options?.region || "us-east-1"}${c.options?.profile ? ` · profile ${c.options.profile}` : ""}${c.options?.role_arn ? " · assumes role" : ""}`
                    : c.base_url}{c.username ? ` · ${c.username}` : ""}{c.secret_masked ? ` · token ${c.secret_masked}` : ""}</div>
                  {c.last_test_message && <div className="sub" style={{ fontSize: 12 }}>{c.last_test_message} · {ago(c.last_tested_at)}</div>}
                  {c.options?.repositories?.length > 0 && <div className="sub" style={{ fontSize: 12 }}>Repos: {c.options.repositories.join(", ")}</div>}
                </div>
              ))}
            </div>
          );
        })}

        <div className="card integration-card">
          <div className="row">
            <div className="kind-icon kind-ai">AI</div>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 600 }}>AI Model</div>
              <div className="sub">LLM used by the assistant for analysis and chat</div>
            </div>
          </div>
          <LLMSettings canManage={canManage} />
        </div>
      </div>

      {editing && kinds && (
        <ConnectionForm kind={editing.kind} meta={kinds[editing.kind]} existing={editing.existing}
          onClose={() => setEditing(null)}
          onSaved={(t) => { setEditing(null); setNotice({ ok: t.ok, message: t.message }); refreshConnections(); }} />
      )}
    </div>
  );
}
