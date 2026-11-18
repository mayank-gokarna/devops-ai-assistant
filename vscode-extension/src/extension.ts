/**
 * DevOps AI Assistant - VS Code companion extension.
 *
 * 1. Runs a small HTTP bridge on 127.0.0.1 that lets the DevOps AI backend use the language models
 *    VS Code exposes through the Language Model API (GitHub Copilot subscription - GPT, Claude and
 *    other models offered by Copilot). No Anthropic/OpenAI API key is needed.
 * 2. Opens the web app in VS Code's integrated Simple Browser, and can start the backend in a terminal.
 *
 * Security: the bridge listens on loopback only, requires a random bearer token (written to
 * ~/.devops-ai/bridge.json with owner-only permissions), and rejects any request carrying an Origin
 * header, so web pages - including the app itself - cannot call it from a browser.
 */
import * as crypto from "crypto";
import * as fs from "fs";
import * as http from "http";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";

const BRIDGE_DIR = path.join(os.homedir(), ".devops-ai");
const BRIDGE_FILE = path.join(BRIDGE_DIR, "bridge.json");
const MAX_BODY_BYTES = 20 * 1024 * 1024;

let server: http.Server | undefined;
let token = "";
let output: vscode.OutputChannel;

// ---- wire format shared with backend/app/ai/providers/vscode_bridge.py ---------------------------
interface WireTextPart { type: "text"; text: string }
interface WireToolCallPart { type: "tool_call"; id: string; name: string; input: Record<string, unknown> }
interface WireToolResultPart { type: "tool_result"; id: string; content: string; is_error?: boolean }
type WirePart = WireTextPart | WireToolCallPart | WireToolResultPart;
interface WireMessage { role: "user" | "assistant"; content: WirePart[] }
interface WireTool { name: string; description: string; input_schema: object }
interface ChatRequest { model?: string; system?: string; messages: WireMessage[]; tools?: WireTool[] }

// ---- model selection -----------------------------------------------------------------------------
async function allModels(): Promise<vscode.LanguageModelChat[]> {
  return vscode.lm.selectChatModels({ vendor: "copilot" });
}

async function pickModel(pref?: string): Promise<vscode.LanguageModelChat> {
  const models = await allModels();
  if (!models.length) {
    throw new Error("No GitHub Copilot chat models are available. Sign in to GitHub Copilot in VS Code (and check your organisation allows model access).");
  }
  const p = (pref || "").trim().toLowerCase();
  if (p && p !== "auto") {
    const exact = models.find((m) => m.id.toLowerCase() === p || m.family.toLowerCase() === p);
    const partial = models.find((m) => m.id.toLowerCase().includes(p) || m.family.toLowerCase().includes(p) || m.name.toLowerCase().includes(p));
    const hit = exact || partial;
    if (!hit) {
      throw new Error(`Model '${pref}' is not available. Available: ${models.map((m) => m.family).join(", ")}`);
    }
    return hit;
  }
  // "auto": prefer a Claude Sonnet model, then GPT-4.1, then whatever Copilot offers first.
  return (
    models.find((m) => /claude.*sonnet/i.test(m.family)) ||
    models.find((m) => /gpt-4\.1/i.test(m.family)) ||
    models[0]
  );
}

function describe(m: vscode.LanguageModelChat) {
  return { id: m.id, name: m.name, family: m.family, vendor: m.vendor, version: m.version, max_input_tokens: m.maxInputTokens };
}

// ---- message conversion --------------------------------------------------------------------------
function toVsMessages(req: ChatRequest): vscode.LanguageModelChatMessage[] {
  // The LM API has no system role: put the instructions at the start of the first user message.
  const out: vscode.LanguageModelChatMessage[] = [];
  let systemPending = req.system ? `<instructions>\n${req.system}\n</instructions>\n\n` : "";
  for (const m of req.messages) {
    if (m.role === "user") {
      const parts: (vscode.LanguageModelTextPart | vscode.LanguageModelToolResultPart)[] = [];
      for (const p of m.content) {
        if (p.type === "tool_result") {
          const text = p.is_error ? `ERROR: ${p.content}` : p.content;
          parts.push(new vscode.LanguageModelToolResultPart(p.id, [new vscode.LanguageModelTextPart(text)]));
        } else if (p.type === "text") {
          parts.push(new vscode.LanguageModelTextPart(systemPending + p.text));
          systemPending = "";
        }
      }
      out.push(vscode.LanguageModelChatMessage.User(parts));
    } else {
      const parts: (vscode.LanguageModelTextPart | vscode.LanguageModelToolCallPart)[] = [];
      for (const p of m.content) {
        if (p.type === "text" && p.text) parts.push(new vscode.LanguageModelTextPart(p.text));
        else if (p.type === "tool_call") parts.push(new vscode.LanguageModelToolCallPart(p.id, p.name, p.input || {}));
      }
      out.push(vscode.LanguageModelChatMessage.Assistant(parts));
    }
  }
  return out;
}

function errorMessage(err: unknown): string {
  if (err instanceof vscode.LanguageModelError) {
    if (err.code === vscode.LanguageModelError.NoPermissions.name) {
      return "VS Code has not been given permission to use Copilot models for this extension. Run 'DevOps AI: Authorize Copilot Access' and accept the prompt.";
    }
    if (err.code === vscode.LanguageModelError.Blocked.name) {
      return "Copilot blocked the request (quota/rate limit or content policy).";
    }
    if (err.code === vscode.LanguageModelError.NotFound.name) {
      return "The selected Copilot model is no longer available.";
    }
    return `Copilot error (${err.code}): ${err.message}`;
  }
  return err instanceof Error ? err.message : String(err);
}

// ---- HTTP bridge ---------------------------------------------------------------------------------
function readBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => {
      size += c.length;
      if (size > MAX_BODY_BYTES) { reject(new Error("Request too large")); req.destroy(); return; }
      chunks.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function json(res: http.ServerResponse, status: number, body: unknown) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
}

function authorised(req: http.IncomingMessage): boolean {
  const header = req.headers.authorization || "";
  const given = Buffer.from(header.replace(/^Bearer\s+/i, ""));
  const expected = Buffer.from(token);
  return given.length === expected.length && crypto.timingSafeEqual(given, expected);
}

async function handleChat(req: http.IncomingMessage, res: http.ServerResponse) {
  let body: ChatRequest;
  try {
    body = JSON.parse(await readBody(req));
    if (!Array.isArray(body.messages)) throw new Error("messages must be an array");
  } catch (e) {
    return json(res, 400, { error: errorMessage(e) });
  }
  const cts = new vscode.CancellationTokenSource();
  res.on("close", () => cts.cancel()); // backend disconnected
  res.writeHead(200, { "Content-Type": "application/x-ndjson" });
  const send = (o: unknown) => res.write(JSON.stringify(o) + "\n");
  try {
    const model = await pickModel(body.model);
    const tools: vscode.LanguageModelChatTool[] = (body.tools || []).map((t) => ({
      name: t.name, description: t.description, inputSchema: t.input_schema,
    }));
    send({ type: "model", model: describe(model) });
    const response = await model.sendRequest(
      toVsMessages(body),
      {
        justification: "DevOps AI Assistant uses this model to investigate your Jenkins, Git and Argo CD data (read-only).",
        tools,
        toolMode: tools.length ? vscode.LanguageModelChatToolMode.Auto : undefined,
      },
      cts.token,
    );
    for await (const part of response.stream) {
      if (part instanceof vscode.LanguageModelTextPart) send({ type: "text", text: part.value });
      else if (part instanceof vscode.LanguageModelToolCallPart) send({ type: "tool_call", id: part.callId, name: part.name, input: part.input });
    }
    send({ type: "done" });
  } catch (e) {
    output.appendLine(`[chat] error: ${errorMessage(e)}`);
    send({ type: "error", message: errorMessage(e) });
  } finally {
    cts.dispose();
    res.end();
  }
}

async function route(req: http.IncomingMessage, res: http.ServerResponse) {
  // Browsers always send Origin on cross-site requests; this bridge is for the local backend only.
  if (req.headers.origin) return json(res, 403, { error: "Browser requests are not allowed" });
  if (!authorised(req)) return json(res, 401, { error: "Invalid bridge token" });
  const url = (req.url || "").split("?")[0];
  try {
    if (req.method === "GET" && url === "/v1/health") return json(res, 200, { ok: true, vscode: vscode.version });
    if (req.method === "GET" && url === "/v1/models") {
      const models = await allModels();
      return json(res, 200, { models: models.map(describe), default: models.length ? describe(await pickModel()) : null });
    }
    if (req.method === "POST" && url === "/v1/chat") return handleChat(req, res);
    return json(res, 404, { error: "Not found" });
  } catch (e) {
    return json(res, 500, { error: errorMessage(e) });
  }
}

function writeBridgeFile(port: number) {
  fs.mkdirSync(BRIDGE_DIR, { recursive: true });
  const data = { url: `http://127.0.0.1:${port}`, token, pid: process.pid, vscode: vscode.version, started_at: new Date().toISOString() };
  fs.writeFileSync(BRIDGE_FILE, JSON.stringify(data, null, 2), { encoding: "utf8", mode: 0o600 });
}

function removeBridgeFile() {
  try {
    const cur = JSON.parse(fs.readFileSync(BRIDGE_FILE, "utf8"));
    if (cur.token === token) fs.unlinkSync(BRIDGE_FILE); // only remove our own entry
  } catch { /* already gone */ }
}

async function startBridge(): Promise<number> {
  await stopBridge();
  token = crypto.randomBytes(32).toString("hex");
  const base = vscode.workspace.getConfiguration("devopsAi").get<number>("bridgePort", 47821);
  for (let port = base; port < base + 10; port++) {
    const srv = http.createServer((req, res) => { void route(req, res); });
    const ok = await new Promise<boolean>((resolve) => {
      srv.once("error", () => resolve(false));
      srv.listen(port, "127.0.0.1", () => resolve(true));
    });
    if (ok) {
      server = srv;
      writeBridgeFile(port);
      output.appendLine(`[bridge] listening on http://127.0.0.1:${port} (config: ${BRIDGE_FILE})`);
      return port;
    }
  }
  throw new Error(`No free port for the Copilot bridge in ${base}-${base + 9}`);
}

async function stopBridge() {
  if (!server) return;
  removeBridgeFile();
  await new Promise<void>((r) => server!.close(() => r()));
  server = undefined;
}

// ---- commands ------------------------------------------------------------------------------------
async function appReachable(url: string): Promise<boolean> {
  try {
    const r = await fetch(`${url.replace(/\/$/, "")}/api/health`, { signal: AbortSignal.timeout(2000) });
    return r.ok;
  } catch {
    return false;
  }
}

function findBackendDir(): string | undefined {
  for (const f of vscode.workspace.workspaceFolders || []) {
    for (const candidate of [path.join(f.uri.fsPath, "backend"), f.uri.fsPath]) {
      if (fs.existsSync(path.join(candidate, "app", "main.py"))) return candidate;
    }
  }
  return undefined;
}

function startServer() {
  const cfg = vscode.workspace.getConfiguration("devopsAi");
  const backend = findBackendDir();
  let cmd = cfg.get<string>("serverCommand", "");
  if (!cmd) {
    if (!backend) {
      void vscode.window.showErrorMessage("Open the devops-ai-agent folder (with backend/app/main.py) or set 'devopsAi.serverCommand'.");
      return;
    }
    const py = process.platform === "win32" ? ".\\.venv\\Scripts\\python" : ".venv/bin/python";
    const port = new URL(cfg.get<string>("appUrl", "http://localhost:8000")).port || "8000";
    cmd = `${py} -m uvicorn app.main:app --host 127.0.0.1 --port ${port}`;
  }
  const term = vscode.window.createTerminal({
    name: "DevOps AI Server",
    cwd: backend,
    env: { DEVOPS_DATA_DIR: "../data", DEVOPS_STATIC_DIR: "../frontend/dist", DEVOPS_LOG_JSON: "false" },
  });
  term.show(true);
  term.sendText(cmd);
}

async function openAssistant() {
  if (!server) await startBridge();
  const url = vscode.workspace.getConfiguration("devopsAi").get<string>("appUrl", "http://localhost:8000");
  if (!(await appReachable(url))) {
    const choice = await vscode.window.showWarningMessage(`DevOps AI Assistant is not running at ${url}.`, "Start Server", "Open Anyway");
    if (choice === "Start Server") {
      startServer();
      for (let i = 0; i < 30 && !(await appReachable(url)); i++) await new Promise((r) => setTimeout(r, 1000));
    } else if (choice !== "Open Anyway") {
      return;
    }
  }
  await vscode.commands.executeCommand("simpleBrowser.show", url);
}

async function listModels() {
  const models = await allModels();
  if (!models.length) {
    void vscode.window.showWarningMessage("No Copilot models available - sign in to GitHub Copilot.");
    return;
  }
  const pick = await vscode.window.showQuickPick(
    models.map((m) => ({ label: m.family, description: `${m.name} · ${m.maxInputTokens.toLocaleString()} input tokens`, detail: m.id })),
    { title: "Copilot models available to DevOps AI (use the family name as the Model ID in the app)" },
  );
  if (pick) {
    await vscode.env.clipboard.writeText(pick.label);
    void vscode.window.showInformationMessage(`Copied '${pick.label}' - paste it as Model ID under Integrations -> AI Model.`);
  }
}

async function authorize() {
  // A tiny request made from a user action, so VS Code shows its consent prompt for this extension.
  try {
    const model = await pickModel();
    const cts = new vscode.CancellationTokenSource();
    const r = await model.sendRequest([vscode.LanguageModelChatMessage.User("Reply with the single word: OK")],
      { justification: "DevOps AI Assistant needs access to Copilot models to analyse CI/CD data." }, cts.token);
    let text = "";
    for await (const t of r.text) text += t;
    void vscode.window.showInformationMessage(`Copilot access OK (${model.name}): ${text.trim().slice(0, 40)}`);
  } catch (e) {
    void vscode.window.showErrorMessage(errorMessage(e));
  }
}

export async function activate(context: vscode.ExtensionContext) {
  output = vscode.window.createOutputChannel("DevOps AI");
  context.subscriptions.push(
    output,
    vscode.commands.registerCommand("devopsAi.open", openAssistant),
    vscode.commands.registerCommand("devopsAi.startServer", startServer),
    vscode.commands.registerCommand("devopsAi.listModels", listModels),
    vscode.commands.registerCommand("devopsAi.authorize", authorize),
    vscode.commands.registerCommand("devopsAi.restartBridge", async () => {
      const port = await startBridge();
      void vscode.window.showInformationMessage(`Copilot bridge restarted on port ${port}.`);
    }),
    { dispose: () => { void stopBridge(); } },
  );
  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  status.text = "$(pulse) DevOps AI";
  status.tooltip = "Open DevOps AI Assistant";
  status.command = "devopsAi.open";
  status.show();
  context.subscriptions.push(status);
  try {
    await startBridge();
  } catch (e) {
    output.appendLine(`[bridge] failed to start: ${errorMessage(e)}`);
  }
}

export async function deactivate() {
  await stopBridge();
}
