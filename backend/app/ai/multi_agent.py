"""Multi-agent investigation, orchestrated as a LangGraph state graph.

    START -> supervisor --(Send x N, in parallel)--> specialist -> supervisor -> ... -> synthesizer -> END
                 \\________________________ no more work _____________________________/

- **Supervisor** (no tools): reads the question, the conversation so far and which systems are connected,
  and returns a JSON plan: which specialist agents to run and what each should find out. After the
  specialists report back it runs again and either dispatches follow-up tasks or finishes. Bounded by
  ``MAX_ROUNDS`` so the graph always terminates.
- **Specialists** (one per domain: CI, code, deployment, cloud, tickets) run in parallel. Each is a normal
  tool-use agent loop (the configured provider's ``run_turn``) with its own system prompt and ONLY the
  tools of its domain, which keeps prompts short and tool choice accurate.
- **Synthesizer** (no tools): merges the specialists' findings into one answer and streams it to the user.

The LLM layer is the provider abstraction in :mod:`app.ai.providers`, so the same graph runs on Claude,
an OpenAI-compatible endpoint or the VS Code bridge. Tool results never leave the server unredacted
beyond what the existing tools return, and every tool is still read-only.
"""

from __future__ import annotations

import json
import operator
import re
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from ..logging_config import get_logger
from .prompts import SYNTHESIZER_PROMPT, SUPERVISOR_PROMPT, specialist_prompt
from .providers.base import Emit, LLMProvider
from .tools import TOOLS_BY_NAME, Tool, ToolContext

log = get_logger(__name__)

MAX_ROUNDS = 2  # initial plan + at most one round of follow-up questions
MAX_TASKS_PER_ROUND = 5
HISTORY_EXCHANGES = 6  # previous question/answer pairs given to the supervisor and synthesizer


# --- the specialist team -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Specialist:
    key: str
    title: str
    kinds: tuple[str, ...]  # connection kinds this agent needs (it is only offered if one is configured)
    focus: str  # one line for the supervisor's roster and the agent's own prompt
    tool_names: tuple[str, ...]

    @property
    def tools(self) -> list[Tool]:
        return [TOOLS_BY_NAME[n] for n in ("list_connections", *self.tool_names)]


SPECIALISTS: dict[str, Specialist] = {s.key: s for s in [
    Specialist("ci", "CI agent", ("jenkins", "jfrog"),
               "Jenkins jobs, builds, pipeline stages and console logs; JFrog artifacts and build info.",
               ("jenkins_list_jobs", "jenkins_get_builds", "jenkins_analyze_build", "jenkins_get_console",
                "jenkins_get_stage_log", "jfrog_list_repos", "jfrog_browse", "jfrog_search_artifacts",
                "jfrog_docker_tags", "jfrog_build_info", "propose_action")),
    Specialist("code", "Code agent", ("github",),
               "Git history: commits, diffs between revisions, pull requests and file contents.",
               ("git_list_repos", "git_list_commits", "git_get_commit", "git_list_pull_requests",
                "git_get_pull_request", "git_compare", "git_get_file")),
    Specialist("deploy", "Deployment agent", ("argocd",),
               "Argo CD applications: sync and health, failed resources, Kubernetes events, drift between Git "
               "and the cluster, deployment history, and a cross-system incident timeline.",
               ("argocd_list_apps", "argocd_get_app", "argocd_get_history", "argocd_get_events",
                "argocd_get_drift", "argocd_get_unhealthy_resources", "build_incident_timeline",
                "propose_action")),
    Specialist("cloud", "Cloud agent", ("aws",),
               "AWS: ECR images, EKS clusters, CloudWatch alarms and logs, CloudTrail changes, CloudFormation "
               "stacks, EC2 instances and load-balancer target health.",
               ("aws_whoami", "aws_ecr_images", "aws_eks", "aws_cloudwatch_alarms", "aws_cloudwatch_logs",
                "aws_cloudtrail_events", "aws_cloudformation", "aws_ec2_instances", "aws_elb_target_health")),
    Specialist("tickets", "Tickets agent", ("jira",),
               "Jira: related incidents, known issues and the tickets behind a change.",
               ("jira_search", "jira_get_issue", "jira_list_projects")),
]}


def available_specialists(connections: dict[str, list[str]]) -> list[Specialist]:
    return [s for s in SPECIALISTS.values() if any(connections.get(k) for k in s.kinds)]


# --- graph state ---------------------------------------------------------------------------------------------
def _merge_usage(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    return {k: a.get(k, 0) + b.get(k, 0) for k in {*a, *b}}


class Finding(TypedDict):
    agent: str
    task: str
    report: str
    round: int


class GraphState(TypedDict, total=False):
    question: str
    history: list[dict[str, str]]  # [{"role": "user"|"assistant", "content": str}], text only
    connections: dict[str, list[str]]
    round: int
    tasks: list[dict[str, str]]  # the supervisor's latest dispatch: [{"agent", "task"}]
    findings: Annotated[list[Finding], operator.add]  # specialists append in parallel
    answer: str
    usage: Annotated[dict[str, int], _merge_usage]


class SpecialistInput(TypedDict):
    agent: str
    task: str
    question: str
    round: int


@dataclass
class GraphContext:
    """Runtime dependencies injected into every node (not part of the graph state)."""
    provider: LLMProvider
    tool_ctx: ToolContext
    emit: Emit


# --- helpers -------------------------------------------------------------------------------------------------
def _history_text(history: list[dict[str, str]]) -> str:
    if not history:
        return "(none)"
    out = []
    for m in history[-HISTORY_EXCHANGES * 2:]:
        content = m["content"] if len(m["content"]) < 3000 else m["content"][:3000] + " ...[cut]"
        out.append(f"{m['role'].upper()}: {content}")
    return "\n\n".join(out)


def _findings_text(findings: list[Finding]) -> str:
    if not findings:
        return "(none yet)"
    return "\n\n".join(f"### {SPECIALISTS[f['agent']].title} (round {f['round']})\nTask: {f['task']}\n\n{f['report']}"
                       for f in findings)


def parse_plan(text: str, allowed: set[str]) -> tuple[str, list[dict[str, str]], bool]:
    """Pull the supervisor's JSON plan out of its reply. Returns (reasoning, tasks, done).

    Tolerates prose or code fences around the JSON. Unknown agents are dropped and duplicates merged.
    """
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("no JSON object in supervisor reply")
    data = json.loads(match.group(0))
    tasks, seen = [], set()
    for t in data.get("tasks") or []:
        agent, task = str(t.get("agent", "")).strip(), str(t.get("task", "")).strip()
        if agent in allowed and task and agent not in seen:
            seen.add(agent)
            tasks.append({"agent": agent, "task": task})
    return str(data.get("reasoning", "")).strip(), tasks[:MAX_TASKS_PER_ROUND], bool(data.get("done")) or not tasks


# --- nodes ---------------------------------------------------------------------------------------------------
async def supervisor(state: GraphState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    ctx = runtime.context
    rnd = state.get("round", 0) + 1
    team = available_specialists(state.get("connections") or {})
    if rnd > MAX_ROUNDS or not team:
        return {"round": rnd, "tasks": []}

    roster = "\n".join(f"- `{s.key}` ({s.title}): {s.focus}" for s in team)
    prompt = (f"## Available specialist agents\n{roster}\n\n"
              f"## Conversation so far\n{_history_text(state.get('history') or [])}\n\n"
              f"## Current question\n{state['question']}\n\n"
              f"## Findings so far (round {rnd} of at most {MAX_ROUNDS})\n{_findings_text(state.get('findings') or [])}")

    async def on_event(ev: dict[str, Any]) -> None:  # surface the supervisor's reasoning, not its raw JSON
        if ev["type"] == "thinking":
            await ctx.emit({**ev, "agent": "supervisor"})

    result = await ctx.provider.run_turn([], prompt, SUPERVISOR_PROMPT, [], ctx.tool_ctx, on_event)
    allowed = {s.key for s in team}
    try:
        reasoning, tasks, done = parse_plan(result.final_text, allowed)
    except ValueError as exc:
        log.warning("supervisor.unparseable_plan", error=str(exc))
        if rnd > 1:  # a follow-up plan we cannot read: stop and answer with what we have
            reasoning, tasks, done = "Finishing with the evidence gathered so far.", [], True
        else:  # first round: fall back to asking every relevant agent the question as-is
            reasoning, tasks, done = ("Could not read the plan; asking every connected agent.",
                                      [{"agent": s.key, "task": state["question"]} for s in team], False)
    if done and rnd > 1:
        tasks = []
    await ctx.emit({"type": "plan", "round": rnd, "reasoning": reasoning, "tasks": tasks})
    log.info("supervisor.plan", round=rnd, agents=[t["agent"] for t in tasks])
    return {"round": rnd, "tasks": tasks, "usage": result.usage}


def route_after_supervisor(state: GraphState) -> list[Send] | str:
    """Fan out one ``specialist`` run per task (they execute in parallel), or move on to the answer."""
    tasks = state.get("tasks") or []
    if not tasks:
        return "synthesizer"
    return [Send("specialist", SpecialistInput(agent=t["agent"], task=t["task"], question=state["question"],
                                               round=state["round"])) for t in tasks]


async def specialist(state: SpecialistInput, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    ctx = runtime.context
    spec = SPECIALISTS[state["agent"]]
    await ctx.emit({"type": "agent_start", "agent": spec.key, "title": spec.title, "task": state["task"],
                    "round": state["round"]})

    async def on_event(ev: dict[str, Any]) -> None:
        # Tool activity and problems go to the UI, tagged with the agent. The agent's own prose is its
        # report to the supervisor, not the user's answer, so it is not streamed as text.
        if ev["type"] in ("tool_call", "tool_result", "status", "error"):
            await ctx.emit({**ev, "agent": spec.key, "round": state["round"]})

    user_text = (f"Original question from the engineer (for context): {state['question']}\n\n"
                 f"Your task: {state['task']}")
    try:
        result = await ctx.provider.run_turn([], user_text, specialist_prompt(spec), spec.tools, ctx.tool_ctx,
                                             on_event)
        report, usage = result.final_text.strip() or "(no findings reported)", result.usage
    except Exception as exc:  # noqa: BLE001 - one failing agent must not sink the whole investigation
        log.exception("specialist.failed", agent=spec.key)
        report, usage = f"This agent failed: {type(exc).__name__}: {exc}", {}
    await ctx.emit({"type": "agent_done", "agent": spec.key, "round": state["round"], "summary": report[:600]})
    return {"findings": [Finding(agent=spec.key, task=state["task"], report=report, round=state["round"])],
            "usage": usage}


async def synthesizer(state: GraphState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    ctx = runtime.context
    prompt = (f"## Conversation so far\n{_history_text(state.get('history') or [])}\n\n"
              f"## Current question\n{state['question']}\n\n"
              f"## Specialist findings\n{_findings_text(state.get('findings') or [])}")

    async def on_event(ev: dict[str, Any]) -> None:
        if ev["type"] in ("text", "thinking", "status", "error"):
            await ctx.emit({**ev, "agent": "synthesizer"} if ev["type"] == "thinking" else ev)

    result = await ctx.provider.run_turn([], prompt, SYNTHESIZER_PROMPT, [], ctx.tool_ctx, on_event)
    return {"answer": result.final_text, "usage": result.usage}


# --- graph ---------------------------------------------------------------------------------------------------
def build_graph():
    g = StateGraph(GraphState, context_schema=GraphContext)
    g.add_node("supervisor", supervisor)
    g.add_node("specialist", specialist)
    g.add_node("synthesizer", synthesizer)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", route_after_supervisor, ["specialist", "synthesizer"])
    g.add_edge("specialist", "supervisor")  # fan-in: runs once after every parallel specialist has finished
    g.add_edge("synthesizer", END)
    return g.compile()


GRAPH = build_graph()


async def run_investigation(question: str, history: list[dict[str, str]], connections: dict[str, list[str]],
                            provider: LLMProvider, tool_ctx: ToolContext, emit: Emit) -> GraphState:
    return await GRAPH.ainvoke(
        {"question": question, "history": history, "connections": connections, "round": 0, "findings": [],
         "usage": {}},
        context=GraphContext(provider=provider, tool_ctx=tool_ctx, emit=emit),
        config={"recursion_limit": 4 * MAX_ROUNDS + 4},
    )


__all__ = ["GRAPH", "MAX_ROUNDS", "SPECIALISTS", "available_specialists", "parse_plan", "run_investigation"]
