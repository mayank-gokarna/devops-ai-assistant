"""The LangGraph multi-agent flow, with a scripted fake LLM provider (no network / API key needed)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.ai.multi_agent import MAX_ROUNDS, SPECIALISTS, available_specialists, parse_plan, run_investigation
from app.ai.prompts import SUPERVISOR_PROMPT, SYNTHESIZER_PROMPT
from app.ai.providers.base import LLMProvider, TurnResult
from app.ai.tools import ToolContext

CONNECTIONS = {"jenkins": ["jenkins-prod"], "github": ["github"], "argocd": ["argocd-prod"]}


class ScriptedProvider(LLMProvider):
    """Plays the supervisor, the specialists and the synthesizer according to the system prompt it gets."""

    name = "fake"

    def __init__(self, plans):
        super().__init__(cfg=None)
        self.plans = list(plans)  # one supervisor reply per round
        self.calls = []

    async def run_turn(self, history, user_text, system, tools, ctx, emit):
        self.calls.append({"system": system, "tools": [t.name for t in tools], "text": user_text})
        usage = {"input_tokens": 10, "output_tokens": 5}
        if system == SUPERVISOR_PROMPT:
            await emit({"type": "thinking", "text": "planning"})
            return TurnResult([], self.plans.pop(0), "end_turn", usage)
        if system == SYNTHESIZER_PROMPT:
            await emit({"type": "text", "text": "Final answer."})
            return TurnResult([], "Final answer.", "end_turn", usage)
        agent = next(k for k, s in SPECIALISTS.items() if s.title in system)
        await emit({"type": "tool_call", "id": f"{agent}-1", "name": tools[1].name, "input": {}})
        await emit({"type": "tool_result", "id": f"{agent}-1", "name": tools[1].name, "is_error": False,
                    "preview": "{}", "size": 2})
        await emit({"type": "text", "text": "this is a private report"})
        return TurnResult([], f"{agent} report", "end_turn", usage)


def _run(provider, question="Why did payments-api #214 fail?", connections=CONNECTIONS):
    events = []

    async def emit(ev):
        events.append(ev)

    ctx = ToolContext(db=None, user=SimpleNamespace(username="tester"))
    state = asyncio.run(run_investigation(question, [], connections, provider, ctx, emit))
    return state, events


def _plan(tasks, done=False):
    return json.dumps({"reasoning": "plan", "tasks": [{"agent": a, "task": f"check {a}"} for a in tasks],
                       "done": done})


def test_supervisor_fans_out_in_parallel_then_synthesizes():
    p = ScriptedProvider([_plan(["ci", "code"]), _plan([], done=True)])
    state, events = _run(p)

    assert state["answer"] == "Final answer."
    assert sorted(f["agent"] for f in state["findings"]) == ["ci", "code"]
    assert state["usage"]["input_tokens"] == 10 * 5  # 2 supervisor + 2 specialist + 1 synthesizer calls
    # each specialist only sees its own domain's tools
    ci_call = next(c for c in p.calls if "CI agent" in c["system"])
    assert all(t.startswith(("jenkins_", "jfrog_")) or t in ("list_connections", "propose_action")
               for t in ci_call["tools"])
    # tool events are tagged with the agent; specialists' prose is not streamed as answer text
    assert {e["agent"] for e in events if e["type"] == "tool_call"} == {"ci", "code"}
    assert [e["text"] for e in events if e["type"] == "text"] == ["Final answer."]
    kinds = [e["type"] for e in events]
    assert kinds.index("plan") < kinds.index("agent_start") < kinds.index("agent_done") < kinds.index("text")


def test_second_round_sees_first_round_findings():
    p = ScriptedProvider([_plan(["ci"]), _plan(["code"]), _plan([], done=True)])
    state, _ = _run(p)
    assert [(f["agent"], f["round"]) for f in state["findings"]] == [("ci", 1), ("code", 2)]
    second_supervisor = [c for c in p.calls if c["system"] == SUPERVISOR_PROMPT][1]
    assert "ci report" in second_supervisor["text"]


def test_rounds_are_bounded():
    p = ScriptedProvider([_plan(["ci"])] * 5)
    state, _ = _run(p)
    assert max(f["round"] for f in state["findings"]) == MAX_ROUNDS
    assert state["answer"] == "Final answer."


def test_no_agents_for_small_talk():
    state, events = _run(ScriptedProvider([_plan([], done=True)]), question="hello")
    assert state["findings"] == [] and state["answer"] == "Final answer."
    assert not any(e["type"] == "agent_start" for e in events)


def test_unreadable_plan_falls_back_to_all_connected_agents():
    p = ScriptedProvider(["I think we should look at Jenkins.", _plan([], done=True)])
    state, _ = _run(p)
    assert sorted(f["agent"] for f in state["findings"]) == ["ci", "code", "deploy"]


def test_failing_specialist_does_not_sink_the_investigation():
    class Flaky(ScriptedProvider):
        async def run_turn(self, history, user_text, system, tools, ctx, emit):
            if "Code agent" in system:
                raise RuntimeError("boom")
            return await super().run_turn(history, user_text, system, tools, ctx, emit)

    state, _ = _run(Flaky([_plan(["ci", "code"]), _plan([], done=True)]))
    code = next(f for f in state["findings"] if f["agent"] == "code")
    assert "failed: RuntimeError: boom" in code["report"] and state["answer"] == "Final answer."


def test_only_connected_systems_get_agents():
    assert [s.key for s in available_specialists({"jenkins": ["j"], "jira": ["x"]})] == ["ci", "tickets"]
    assert available_specialists({}) == []


@pytest.mark.parametrize("text, tasks, done", [
    ('```json\n{"reasoning": "r", "tasks": [{"agent": "ci", "task": "t"}], "done": false}\n```', ["ci"], False),
    ('{"tasks": [{"agent": "ci", "task": "a"}, {"agent": "ci", "task": "b"}, {"agent": "hacker", "task": "x"}]}',
     ["ci"], False),
    ('{"reasoning": "nothing to do", "tasks": []}', [], True),
])
def test_parse_plan(text, tasks, done):
    _, got, got_done = parse_plan(text, {"ci", "code"})
    assert [t["agent"] for t in got] == tasks and got_done is done


def test_chat_turn_persists_agents_and_provider_neutral_history(monkeypatch):
    import uuid

    from app.ai import agent as agent_mod
    from app.db import ChatSession, SessionLocal, User, init_db

    init_db()
    p = ScriptedProvider([_plan(["ci"]), _plan([], done=True)])
    monkeypatch.setattr(agent_mod, "get_provider", lambda cfg: p)
    monkeypatch.setattr(agent_mod, "list_connection_names", lambda db: CONNECTIONS)
    events = []

    async def emit(ev):
        events.append(ev)

    with SessionLocal() as db:
        user = db.query(User).first() or User(username="u", password_hash="x", role="admin")
        s = ChatSession(id=str(uuid.uuid4()), user_id=user.id, api_messages=[], transcript=[])
        db.add(s)
        db.commit()
        asyncio.run(agent_mod.run_chat_turn(db, s, user, "Why did #214 fail?", emit))
        db.refresh(s)
        reply = s.transcript[-1]
        assert reply["text"] == "Final answer."
        assert reply["agents"][0]["agent"] == "ci" and reply["agents"][0]["status"] == "done"
        assert reply["tools"][0]["agent"] == "ci" and reply["plans"][0]["round"] == 1
        assert s.api_messages == [{"role": "user", "content": "Why did #214 fail?"},
                                  {"role": "assistant", "content": "Final answer."}]
        assert s.llm_provider == agent_mod.CONTEXT_FORMAT
    assert events[-1]["type"] == "done"
