# DevOps AI Assistant

A standalone web app that connects to **Jenkins**, **GitHub**, **Argo CD**, **AWS**, **Jira** and
**JFrog Artifactory**, and uses an LLM
(Claude by default) to investigate CI/CD failures, deployment problems and configuration drift. It
correlates build failures, code changes and deployment events, explains errors in plain English, and
suggests fixes.

It is **read-only by design**. The assistant cannot trigger builds, sync applications or change
repositories. It can only *propose* an action, which a human must approve. On top of that, execution is
switched off server-wide unless you enable it.

<p align="center">
  <img src="docs/media/demo.gif" alt="Demo: the AI investigates a failing Jenkins build, then the console log and Argo CD drift views" width="100%">
</p>
<p align="center"><sub>One click on <b>✦ Analyze</b>: the AI calls Jenkins, Git and Argo CD tools, then explains the root cause and suggests a fix. (Sample data.)</sub></p>

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/media/dashboard.png" alt="Dashboard"><p align="center"><b>Dashboard</b>: failing jobs, unhealthy apps and recent commits</p></td>
    <td width="50%"><img src="docs/media/ai-investigation.png" alt="AI investigation"><p align="center"><b>AI investigation</b>: visible tool trace and a structured root-cause report</p></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/media/jenkins-log.png" alt="Jenkins console log"><p align="center"><b>Jenkins</b>: log viewer that highlights errors and jumps to them</p></td>
    <td width="50%"><img src="docs/media/argocd-drift.png" alt="Argo CD drift"><p align="center"><b>Argo CD</b>: field-level drift between Git and the live cluster</p></td>
  </tr>
</table>

---

## Features

| Area | What you get |
|---|---|
| **Dashboard** | Failing/unstable Jenkins jobs, Argo CD apps that are out of sync or unhealthy, recent builds and commits, and an "Analyze" button on each item |
| **AI Assistant (chat)** | Streaming answers, a visible tool trace (each API call the AI made and what it returned), saved investigations, and suggested prompts |
| **Jenkins** | Jobs (folders flattened), build history, pipeline stages, failed stage, build causes, revision and changesets, parameters (passwords masked), and a full console **log viewer** that highlights errors and warnings, filters, jumps to a line and downloads |
| **Git** | Repo and branch selectors, commits, pull/merge requests, per-file diffs, and **risk tags** (pipeline, container, k8s, helm, dependencies, config, secret material) |
| **Argo CD** | Apps with sync and health, failed sync resources, conditions, resources, deployment history, Kubernetes events, and **drift** (field-level diff of Git vs live) |
| **AWS** (AI tools) | ECR images and tag checks, EKS clusters and node groups, CloudWatch alarms and log search, CloudTrail "what changed", CloudFormation failures, EC2 instances, load balancer target health. Read-only, with write calls and secret reads blocked |
| **Jira** (AI tools) | JQL search, issue details (description, comments, links, recent changes) and projects. Jira Cloud and Server/Data Center |
| **JFrog Artifactory** (AI tools) | Repositories, browse paths, artifact search, Docker image tags (does this tag exist?) and build info (which build/commit produced an artifact) |
| **Integrations tab** | Add, edit, test and delete connections for Jenkins, GitHub/GitHub Enterprise, Argo CD, AWS, Jira and JFrog. Set up the AI model: provider, model ID, effort, max tokens, API key and base URL |
| **Approvals** | Human-in-the-loop queue for state-changing actions |
| **Security** | Encrypted credentials (Fernet), JWT auth, RBAC (viewer / operator / admin), audit log, structured JSON logs with secret redaction |

### How the AI investigates

The model gets about 20 read-only tools, for example `jenkins_analyze_build`, `jenkins_get_console`,
`git_compare`, `git_get_pull_request`, `argocd_get_app`, `argocd_get_events`, `argocd_get_drift` and
`build_incident_timeline`. It decides which ones to call and runs independent calls in parallel. A
typical investigation of a failed build:

1. Analyse the build: find the failed stage and the first real error, using line numbers in the log.
2. Find the last successful build, then `git_compare` the good and bad revisions and inspect risky
   changes.
3. Check whether the revision was deployed: Argo CD history, sync result, events and drift.
4. Answer with **Summary → Root cause (with confidence) → Evidence → Suggested fix → Next steps**.

Large logs are not sent in full. A deterministic scanner indexes errors and warnings with line numbers,
and the model pages through the raw log only where needed. When a tool result is cut, it says so
explicitly.

---

## Quick start (Docker)

```bash
cp .env.example .env
# Recommended: set DEVOPS_ENCRYPTION_KEY, DEVOPS_JWT_SECRET and DEVOPS_BOOTSTRAP_ADMIN_PASSWORD
# Optional: ANTHROPIC_API_KEY (or enter it later in the UI)
docker compose up -d --build
```

Open **http://localhost:8000** and sign in as `admin`. If you left
`DEVOPS_BOOTSTRAP_ADMIN_PASSWORD` empty, a random password is printed once; see `docker compose logs`.

Then go to **Integrations**:

1. **AI Model**: paste an Anthropic API key, keep `claude-opus-5-5` (or choose another model), then
   *Save & test*.
2. **Jenkins**: enter the URL, username and API token, then *Test connection* and *Save*.
3. **GitHub**: enter the API URL and a token. Optionally set default repositories so they
   appear on the dashboard and the AI can use them without being told.
4. **Argo CD**: enter the URL and an API token. Optionally limit to specific projects.

Generate an encryption key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

> **Back up `DEVOPS_ENCRYPTION_KEY`** (or `/data/secret.key` if it was auto-generated). Without it,
> stored credentials cannot be decrypted.

## Local development

Requirements: Python 3.11+ and Node 20+.

```bash
# Backend (http://localhost:8000, API docs at /api/docs)
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt        # Windows: .venv\Scripts\pip
.venv/bin/uvicorn app.main:app --reload --port 8000

# Frontend (http://localhost:5173, proxies /api to :8000)
cd frontend
npm install
npm run dev

# Tests
cd backend && .venv/bin/python -m pytest -q
```

To serve the built UI from the backend without Docker, run `npm run build` and set
`DEVOPS_STATIC_DIR=../frontend/dist`.

---

## Running inside VS Code with your GitHub Copilot subscription

The `vscode-extension/` folder holds a companion extension. It opens the app in VS Code's integrated
browser and lets the assistant use the **GitHub Copilot** models (including Claude models that Copilot
offers) through the VS Code Language Model API, so **no API key is needed**.

```bash
cd vscode-extension && npm install && npm run compile && npm run package
code --install-extension devops-ai-bridge-0.1.0.vsix      # then: Developer: Reload Window
```

1. Start the app: **DevOps AI: Start Server**, or the command under Local development.
2. Run **DevOps AI: Authorize Copilot Access** once and accept VS Code's consent prompt.
3. Run **DevOps AI: Open Assistant** (or click **DevOps AI** in the status bar). The app opens in a
   Simple Browser tab.
4. In the app, go to Integrations → AI Model and set **Provider = GitHub Copilot via VS Code** and
   **Model ID = `auto`** (or a family name from **DevOps AI: List Copilot Models**). Then *Save & test*.

Notes:
- The backend and VS Code must run on the same machine. The extension listens on `127.0.0.1` only,
  uses a random token stored in `~/.devops-ai/bridge.json`, and rejects requests from web pages.
- Usage counts against your Copilot plan's request limits. Which models you get depends on your plan
  and your organisation's Copilot policies.
- Copilot models have smaller context windows than Claude via the API, so tool results are capped at
  24k characters for this provider.
- A **Claude.ai (Pro/Max) subscription cannot be used here**. It covers Claude's own apps and Claude
  Code, not third-party apps. Use an API key, or Claude through Copilot as described above.

## Credentials: least-privilege setup

| System | What to create | Minimum permissions |
|---|---|---|
| Jenkins | User → Configure → **API Token** | Overall/Read, Job/Read (plus Job/Build only if you enable write actions) |
| GitHub | **Fine-grained PAT** (or a GitHub App) | Repository: Contents *read*, Metadata *read*, Pull requests *read* |
| Argo CD | Local account with `apiKey` capability, then `argocd account generate-token` | `role:readonly` (plus `applications, sync` only if you enable write actions) |
| AWS | A dedicated IAM role or user (preferably a role the app assumes), or an AWS CLI profile such as `aws sso login` | AWS managed policy **`ReadOnlyAccess`** (or `ViewOnlyAccess` plus `logs:FilterLogEvents`, `logs:DescribeLogGroups` and `cloudtrail:LookupEvents`) |
| Jira | Cloud: API token at id.atlassian.com → Security. Server/DC: Personal Access Token | Browse Projects on the projects to search |
| JFrog | Access token (Platform → User Management → Access Tokens) | A user or group with **Read** on the repositories (and build info) |
| Anthropic | API key from the Console | — |

**AWS credentials.** Choose one of three options:
- **Access keys** entered in the form. They are stored encrypted.
- **An AWS CLI profile name.** It's read from `~/.aws/config` on the machine running the server, and
  works with `aws sso login`.
- **Neither.** The server then uses its default credentials, such as an EC2, ECS or EKS role.

In each case you can add a **role to assume**, which is the recommended setup. Even with broader
credentials, the app only calls a fixed set of Describe/List/Get/Lookup/Filter operations. A guard on
every AWS client also rejects any other operation, plus reads that return secrets (`GetSecretValue`,
`GetParameter`, `GetAuthorizationToken`, `GetPasswordData`, `Decrypt`, `GetObject`, …). With Docker and
a profile, mount `~/.aws` into the container read-only.

**Company certificates.** Integration HTTPS uses the operating system's certificate store, so company root
CAs and TLS-inspecting proxies that Windows trusts work automatically. For AWS on Windows, a CA file is
built from Python's certificates plus the Windows store (`data/os-ca-bundle.pem`). In Docker or on Linux,
set `DEVOPS_CA_BUNDLE` to a PEM file with your company CA.

Example Argo CD read-only account (`argocd-cm` / `argocd-rbac-cm`):

```yaml
# argocd-cm
data:
  accounts.devops-ai: apiKey
# argocd-rbac-cm
data:
  policy.csv: |
    g, devops-ai, role:readonly
```

How credentials are handled:
- Tokens are stored encrypted (Fernet: AES-128-CBC + HMAC) in the database.
- They are never returned by the API; the UI shows only `****1234`.
- They are redacted from logs and the audit trail.
- They are never sent to the LLM. The model calls tools by connection *name*, and the server adds the
  credentials.

---

## Roles (RBAC)

| Permission | viewer | operator | admin |
|---|:-:|:-:|:-:|
| View dashboards, jobs, logs, commits, apps | ✓ | ✓ | ✓ |
| Use the AI assistant | ✓ | ✓ | ✓ |
| Approve/reject proposed actions | | ✓ | ✓ |
| View audit log | | ✓ | ✓ |
| Manage integrations and AI model settings | | | ✓ |
| Manage users | | | ✓ |

Chat sessions are private to the user who created them.

## Safety model: read-only first

Four layers stop accidental changes:

1. **Integration clients** refuse any non-GET HTTP request. The only exception is the explicitly
   whitelisted write methods (`trigger_build`, `sync_app`), and only the approval executor calls them.
2. **The AI has no write tools.** `propose_action` only stores a *pending* request. The system prompt
   tells the model never to claim it executed anything, and to treat log, commit and PR text as data,
   not instructions (protection against prompt injection).
3. **Human approval.** An operator or admin must approve each action in the **Approvals** page, with a
   confirmation dialog.
4. **Server kill-switch.** Unless `DEVOPS_ALLOW_WRITE_ACTIONS=true`, an approved action is recorded as
   `blocked` and is **not** executed.

Every login, connection change, chat message, tool call, proposal and decision is audited.

---

## AI model configuration

Set these in **Integrations → AI Model** (admin), or as environment defaults:

| Setting | Notes |
|---|---|
| Provider | `anthropic` (Claude, default) or `openai_compatible` (any `/chat/completions` endpoint with function calling: Ollama, vLLM, LM Studio, LiteLLM; useful for air-gapped setups) |
| Model ID | Default `claude-opus-5-5`. Others: `claude-sonnet-5-5` (faster and cheaper), `claude-haiku-5-5` (cheapest) |
| Effort | `low` … `max`. Trades depth of reasoning against latency and cost. `high` is the default; `medium` suits routine questions |
| Max output tokens | Upper bound per model response. Responses stream, so large values are safe |
| Base URL | Optional, for a corporate gateway or proxy (Anthropic), or required for `openai_compatible` |
| Fallback | Claude only. If the primary model declines a request, the API retries it on a fallback model |

Implementation notes for the Claude provider (`backend/app/ai/providers/anthropic_provider.py`):
- It uses a streaming manual tool-use loop on the Messages API, run inside this server, because every
  tool reaches your internal systems with locally held credentials.
- It uses adaptive thinking, and a summary of the model's reasoning is streamed to the UI.
- Prompt caching is automatic. The system prompt and tools are static, so repeated turns reuse the
  cached prefix.
- The conversation history is append-only. Full assistant content is stored and replayed unchanged on
  the next turn.

## Configuration reference

All settings are environment variables with the prefix `DEVOPS_` (see `.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `DEVOPS_DATA_DIR` | `./data` (`/data` in Docker) | SQLite DB and generated keys |
| `DEVOPS_DATABASE_URL` | SQLite | Any SQLAlchemy URL. For Postgres, add a driver such as `psycopg[binary]` to `requirements.txt` |
| `DEVOPS_ENCRYPTION_KEY` | auto-generated | Fernet key for stored credentials |
| `DEVOPS_JWT_SECRET` / `DEVOPS_JWT_TTL_MINUTES` | auto / 480 | Login sessions |
| `DEVOPS_BOOTSTRAP_ADMIN_USERNAME` / `_PASSWORD` | `admin` / random | First admin account |
| `DEVOPS_ALLOW_WRITE_ACTIONS` | `false` | Server-wide switch for executing approved actions |
| `ANTHROPIC_API_KEY` | — | Used if no key is set in the UI |
| `DEVOPS_LLM_MODEL` / `_EFFORT` / `_MAX_TOKENS` / `_MAX_TOOL_ITERATIONS` | `claude-opus-5-5` / `high` / 32000 / 25 | AI defaults |
| `DEVOPS_HTTP_TIMEOUT_SECONDS` | 30 | Timeout for integration API calls |
| `DEVOPS_TOOL_RESULT_MAX_CHARS` | 60000 | Largest tool result passed to the model; longer results are cut, and the cut is marked |
| `DEVOPS_LOG_LEVEL` / `DEVOPS_LOG_JSON` | `INFO` / `true` | Structured logging |
| `DEVOPS_CORS_ORIGINS` | `["http://localhost:5173"]` | Only for a separate dev UI origin |

---

## Architecture

```
┌──────────────── Browser (React + Vite) ────────────────┐
│ Dashboard · AI Chat · Jenkins · Git · Argo CD ·        │
│ Integrations · Approvals · Users · Audit               │
└───────────────┬────────────────────────────────────────┘
                │ REST + SSE (JWT)
┌───────────────▼──────────── FastAPI ───────────────────┐
│ api/        auth+RBAC · integrations · explore · chat  │
│ ai/         agent loop · tools (read-only) · prompts   │
│             providers/ anthropic · openai_compatible   │
│ integrations/ jenkins · git (github) · argocd ·        │
│               aws · jira · jfrog                       │
│             log_analysis · registry                    │
│ services/   connections · actions (approval) · audit   │
│ security/   crypto (Fernet) · auth (JWT, RBAC)         │
└──────┬─────────────┬───────────────┬──────────────┬────┘
   SQLite/SQL    Jenkins API     GitHub API       Argo CD API
                                     API          + LLM API
```

```
backend/app/
  main.py               app, middleware (request id, security headers), static UI
  config.py             settings (env / .env)
  db.py                 users, connections, settings, chat sessions, actions, audit
  logging_config.py     structlog JSON + redaction
  security/             crypto.py, auth.py (JWT, roles → permissions)
  integrations/         base.py (read-only HTTP guard), jenkins.py, git.py, argocd.py,
                        log_analysis.py, registry.py
  ai/                   agent.py, tools.py, prompts.py, providers/
  services/             connections.py, actions.py, audit.py, app_settings.py
  api/                  auth.py, integrations.py, explore.py, chat.py, admin.py
frontend/src/
  App.jsx, api.js, styles.css, components/common.jsx, pages/*.jsx
```

### Extending

- **A new integration** (e.g. GitHub Actions, Bitbucket, Prometheus): subclass `BaseIntegration` in
  `integrations/` with GET-only methods, add it to `REGISTRY` and `KIND_METADATA` in `registry.py` (the
  Integrations form is generated from this metadata), and expose tools in `ai/tools.py`.
- **A new LLM provider**: implement `LLMProvider.run_turn` / `check` and register it in
  `ai/providers/__init__.py`.
- **A new approvable action**: add an entry to `ACTIONS` in `services/actions.py`, and list the client
  method in that integration's `WRITE_METHODS`.

## API

Interactive OpenAPI docs are at `/api/docs`. Main endpoints:

```
POST /api/auth/login                         GET  /api/dashboard
GET  /api/connections   POST/PUT/DELETE      POST /api/connections/{id}/test
GET/PUT /api/settings/llm                    POST /api/settings/llm/test
GET  /api/jenkins/jobs|builds|build|console|stage-log
GET  /api/git/repos|branches|commits|commit|pulls|pull
GET  /api/argocd/apps|app|drift              GET  /api/timeline
GET/POST /api/chat/sessions                  POST /api/chat/sessions/{id}/messages  (SSE)
GET  /api/actions                            POST /api/actions/{id}/decision
GET  /api/audit                              GET/POST/PUT/DELETE /api/users
```

## Production checklist

- Put it behind TLS (reverse proxy or ingress), and set explicit `DEVOPS_ENCRYPTION_KEY` and
  `DEVOPS_JWT_SECRET` from a secret manager.
- Use read-only service accounts for every integration (see the table above).
- Keep `DEVOPS_ALLOW_WRITE_ACTIONS=false` until the approval workflow has been reviewed.
- Ship the JSON logs to your log platform. Every line carries a `request_id`.
- Back up the data volume (DB and keys), or use an external database.
- Review the data your logs contain: log excerpts and diffs are sent to the configured LLM provider. Use
  the `openai_compatible` provider with a self-hosted model if data must not leave your network.
