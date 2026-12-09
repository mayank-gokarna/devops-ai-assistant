# Architecture and design decisions

This document explains how the DevOps AI Assistant works and why it is built this way. The last section
lists questions an interviewer or reviewer is likely to ask, with short answers.

## 1. The system at a glance

```mermaid
flowchart TB
    subgraph Clients
        UI[React UI<br/>chat, dashboards, approvals]
        MCPC[MCP clients<br/>Claude Desktop, Claude Code, Cursor]
    end
    subgraph Server["FastAPI server"]
        API[REST + SSE API<br/>JWT, RBAC, audit]
        GRAPH[LangGraph multi-agent graph]
        MCP[MCP server<br/>stdio + Streamable HTTP]
        TOOLS[37 read-only tools<br/>validation, timeouts, size limits]
        PROV[LLM provider layer<br/>Claude, OpenAI-compatible, VS Code]
        INT[Integration clients<br/>GET-only HTTP guard]
        DB[(SQLite / SQL<br/>encrypted credentials)]
    end
    LLM[(LLM API)]
    SYS[(Jenkins, GitHub, Argo CD,<br/>AWS, Jira, JFrog)]

    UI --> API --> GRAPH
    GRAPH --> PROV --> LLM
    GRAPH --> TOOLS
    MCPC --> MCP --> TOOLS
    TOOLS --> INT --> SYS
    API --> DB
    INT --> DB
```

Two things are worth noticing:

- **One tool layer, two consumers.** The in-app agents and external MCP clients call the same
  `run_tool()` function (`backend/app/ai/tools.py`), so validation, timeouts, truncation, credential
  handling and auditing are written once.
- **Credentials never reach the model.** Tools take a connection *name*; the server looks up and decrypts
  the credentials itself. Neither the LLM nor an MCP client ever sees a token.

## 2. The multi-agent graph

```mermaid
stateDiagram-v2
    [*] --> supervisor
    supervisor --> specialist: tasks (Send, one per agent, in parallel)
    specialist --> supervisor: findings (fan-in after all finish)
    supervisor --> synthesizer: done, or round limit reached
    synthesizer --> [*]
```

Code: `backend/app/ai/multi_agent.py`. Prompts: `backend/app/ai/prompts.py`.

| Node | Tools | Job |
|---|---|---|
| `supervisor` | none | Reads the question, conversation and connected systems. Returns a JSON plan `{reasoning, tasks: [{agent, task}], done}`. Runs again after each round to decide on follow-ups. |
| `specialist` | its domain only | One tool-use loop per task. Five kinds: **CI** (Jenkins, JFrog), **Code** (GitHub), **Deployment** (Argo CD, incident timeline), **Cloud** (AWS), **Tickets** (Jira). Only agents whose systems are connected are offered. |
| `synthesizer` | none | Merges all findings into the final answer, streamed to the user. |

**State** (`GraphState`): the question, text history, connections, the current round, the latest tasks,
`findings` (a list with an `operator.add` reducer, so parallel specialists can append without
overwriting each other), the answer, and token `usage` (a merge reducer that sums counts).

**Runtime context** (`GraphContext`): the LLM provider, the tool context (DB session and user) and the
event emitter are injected through LangGraph's `context_schema`, not stored in the state. State stays
plain data; dependencies stay out of it.

**Termination**: `MAX_ROUNDS = 2`. Round 1 is the plan; round 2 is at most one set of follow-ups. The
graph also has a `recursion_limit`. An unreadable plan in round 1 falls back to "ask every connected
agent"; in round 2 it means "finish with what we have".

**Failure isolation**: a specialist that raises (timeout, auth error, provider error) returns its error as
its report. The supervisor and synthesizer see it and work around it instead of the whole turn failing.

### What one turn looks like

```mermaid
sequenceDiagram
    participant U as UI (SSE)
    participant S as Supervisor
    participant CI as CI agent
    participant C as Code agent
    participant D as Deployment agent
    participant Y as Synthesizer
    U->>S: "Why did payments-api #214 fail?"
    S-->>U: plan (round 1)
    par in parallel
        S->>CI: find failed stage + first error + last green build
        CI-->>U: tool calls (tagged agent=ci)
    and
        S->>C: list recent commits
        C-->>U: tool calls (tagged agent=code)
    and
        S->>D: is #214 in production?
        D-->>U: tool calls (tagged agent=deploy)
    end
    CI->>S: report
    C->>S: report
    D->>S: report
    S-->>U: plan (round 2): inspect commit 7c4e1d2
    S->>C: diff e91b0aa..7c4e1d2
    C->>S: report
    S->>Y: all findings
    Y-->>U: streamed answer
```

### Streaming to the UI

Every node emits events through the injected emitter: `plan`, `agent_start`, `agent_done`, and the
providers' `tool_call` / `tool_result` / `thinking` / `text`, tagged with the agent and round. The chat API
forwards them as Server-Sent Events. A specialist's prose is its report to the supervisor, so it is not
streamed as answer text; only the synthesizer's text is. The UI builds a live card per agent from these
events, and the same data is saved in the transcript so a reloaded session looks identical.

### Memory between turns

Within a turn, each agent keeps its own provider-native history (for Claude, full content including
thinking blocks, replayed unchanged so prompt caching works). Across turns, the session stores only the
questions and final answers as plain text. That keeps context small, works with every provider, and means
switching provider does not reset a conversation.

## 3. The MCP server

Code: `backend/app/mcp_server.py`, built on the official MCP Python SDK's low-level `Server`.

- **Tools**: the same 37 tools minus `propose_action`, each marked `readOnlyHint: true`.
- **stdio transport**: `python -m app.mcp_server --user <name>` for local clients. The process runs as that
  app user, so role checks and the audit log apply.
- **Streamable HTTP transport**: mounted at `/mcp` on the web app, **stateless** (no sticky sessions
  needed behind a load balancer). An ASGI wrapper rejects requests without a valid JWT with `401` before
  the MCP layer sees them; the tool handler resolves the user from the same token and checks permissions.
- Every MCP tool call is written to the audit log as `mcp.tool`.

## 4. Safety model

| Layer | What it stops |
|---|---|
| Integration clients refuse non-GET requests, except two whitelisted write methods called only by the approval executor | Any code path changing a system by accident |
| Agents have no write tools; `propose_action` only records a pending request, and MCP clients do not get it | The model changing anything |
| Per-agent tool scoping | A confused agent wandering into other systems |
| Human approval in the Approvals page, plus a server-wide kill switch (`DEVOPS_ALLOW_WRITE_ACTIONS`) | An approved action running when writes are disabled |
| Prompts treat tool output as data, never instructions | Prompt injection via logs, commit messages, PR text or tickets |
| Tool results capped in size, with an explicit truncation marker | Context blow-up and silent data loss |
| JWT + RBAC + audit log on the UI, API and MCP | Unauthorised or untraceable use |

## 5. Design decisions and trade-offs

**Why multi-agent instead of one agent with all tools?** With 37 tools in one prompt, tool choice gets
worse and the prompt gets long. Specialists each see 4 to 12 tools and a short domain prompt. Independent
evidence (CI, code, deployment) is gathered in parallel, which cuts wall-clock time. The cost: more LLM
calls (at least supervisor, specialists and synthesizer), so more tokens per question. For a one-line
question the supervisor dispatches no agents, which keeps simple questions cheap.

**Why LangGraph?** It gives explicit state, parallel fan-out with `Send`, reducers for merging parallel
results, conditional routing and a recursion limit: the parts that are easy to get wrong by hand. The graph
reads like the diagram above.

**Why not LangChain chat models inside the graph?** The project already had a provider layer with
Claude-specific features (adaptive thinking, prompt caching, refusal fallbacks, streamed tool input) plus
OpenAI-compatible and VS Code providers. LangGraph nodes are plain async functions, so they call that layer
directly. LangGraph orchestrates; the provider layer talks to models.

**Why a JSON plan instead of a tool call or structured output?** It works the same on every provider,
including local models without reliable function calling. The parser tolerates code fences and prose,
drops unknown agents and has a fallback plan.

**Why two rounds?** One round answers most questions; a second covers follow-ups that depend on round-one
findings. More rounds rarely add evidence but always add cost and latency.

**Why stateless MCP over HTTP?** Each request carries its own JWT and needs no server-side session, so the
endpoint scales horizontally like the rest of the API.

## 6. Limitations and next steps

- **No evaluation suite yet.** The next step would be a set of recorded incidents (logs, diffs, events)
  with expected root causes, scored automatically to compare prompts, models and single- vs multi-agent.
- **Graph state is not checkpointed.** If the server restarts mid-turn, that turn is lost (the saved
  conversation is not). LangGraph checkpointers would allow resuming, and `interrupt()` could move the
  human approval step into the graph itself.
- **Tracing.** Logs are structured JSON; exporting per-agent spans (OpenTelemetry or LangSmith) would make
  latency and token cost per agent visible.
- **Cost controls.** A per-turn token budget, or a cheaper model for specialists and a stronger one for the
  supervisor and synthesizer.

## 7. Questions you may be asked

**What is MCP and why does this project have it?** The Model Context Protocol is an open standard for
connecting AI clients to tools and data. Exposing the tools over MCP means any MCP client can use them with
the same security controls, instead of each client needing its own integration.

**How do the agents talk to each other?** They don't directly. The supervisor writes tasks into the graph
state, LangGraph runs one specialist per task in parallel, and each specialist's report is appended to
`findings` through a reducer. The supervisor reads `findings` in the next step. This is the supervisor
(hub-and-spoke) pattern.

**How do you stop it running forever?** A hard round limit (`MAX_ROUNDS`), a LangGraph recursion limit, a
per-agent tool-iteration limit and a 120-second timeout on every tool call.

**How do you handle prompt injection?** Tools are read-only, so an injected instruction cannot change
anything. Prompts tell every agent to treat tool output as data. Each agent only has its own domain's
tools. Any change still needs a human to approve it, and writes are disabled server-wide by default.

**What happens if one agent fails?** Its error becomes its report. The others continue, and the
synthesizer says what could not be checked.

**How is it tested without calling an LLM?** `tests/test_multi_agent.py` uses a scripted fake provider
that plays the supervisor, the specialists and the synthesizer. The tests check parallel fan-out, the
second round, the round limit, the fallback plan, failure isolation and tool scoping.
`tests/test_mcp_server.py` drives the MCP server with the official MCP client in-process.

**How would you scale it?** The API and the MCP endpoint are stateless apart from the database, so run
several replicas behind a load balancer with Postgres. LLM rate limits are the real bottleneck; add a
per-user concurrency limit and a cheaper model for the specialists.
