from __future__ import annotations

import threading
from pathlib import Path

from core.agents import AgentEvent, BaseAgent, LoopConfig, LoopResult, ToolLoopAgent
from core.agents.tool_loop import CONTINUE_PROMPT, RunState
from core.llm.types import Completion, ContextOverflowError, LLMError, Message, ToolCall
from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.registry import ToolRegistry, default_registry
from core.tools.permission import AuthResult, Decision
from tests.fakes import ScriptedProvider


# ── fakes ────────────────────────────────────────────────────────────────

class EchoTool(Tool):
    name = "echo"
    description = "echo x"
    input_schema = {"type": "object", "properties": {"x": {"type": "string"}}}

    def __init__(self) -> None:
        self.runs: list[dict] = []

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.runs.append(args)
        return ToolResult(True, f"echo:{args.get('x')}")


class ExplodingTool(Tool):
    """Breaks the Tool contract: run() itself raises."""
    name = "explode"
    description = "raises"
    input_schema = {"type": "object"}

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:  # pragma: no cover
        raise AssertionError("unused")

    def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("kaboom")


class CancelTool(Tool):
    """Sets the cancel event while it runs (user pressed stop mid-turn)."""
    name = "cancel_me"
    description = "cancels"
    input_schema = {"type": "object"}

    def __init__(self, event: threading.Event) -> None:
        self.event = event

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.event.set()
        return ToolResult(True, "ran")


def call(cid: str, name: str = "echo", **args) -> ToolCall:
    return ToolCall(cid, name, args)


def tools_turn(*calls: ToolCall, text: str = "") -> Completion:
    return Completion(text, list(calls), "tool_calls")


def final(text: str = "done") -> Completion:
    return Completion(text, [], "stop")


def make(completions, *tools: Tool, tmp_path: Path, **kw):
    reg = ToolRegistry()
    for t in tools or (EchoTool(),):
        reg.register(t)
    provider = ScriptedProvider(completions)
    ctx = ToolContext(cwd=tmp_path)
    events: list[AgentEvent] = []
    kw.setdefault("on_event", events.append)
    agent = ToolLoopAgent(provider, reg, ctx, **kw)
    return agent, provider, events


def assert_paired(transcript: list[Message]) -> None:
    """Every assistant tool call id has exactly one tool message right after it."""
    i = 0
    seen_tool_ids: list[str] = []
    while i < len(transcript):
        m = transcript[i]
        if m.role == "tool":
            raise AssertionError(f"orphan tool message {m.tool_call_id} at {i}")
        i += 1
        if m.role == "assistant" and m.tool_calls:
            ids = []
            while i < len(transcript) and transcript[i].role == "tool":
                ids.append(transcript[i].tool_call_id)
                i += 1
            assert ids == [c.id for c in m.tool_calls], (ids, m.tool_calls)
            seen_tool_ids.extend(ids)
    assert len(seen_tool_ids) == len(set(seen_tool_ids))


def tool_msgs(result: LoopResult) -> dict[str, Message]:
    return {m.tool_call_id: m for m in result.transcript if m.role == "tool"}


# ── basics ───────────────────────────────────────────────────────────────

def test_is_base_agent_and_defaults(tmp_path):
    agent, _, _ = make([], tmp_path=tmp_path)
    assert isinstance(agent, BaseAgent)
    assert agent.name == "ToolLoop"
    c = LoopConfig()
    assert (c.max_rounds, c.max_tool_calls_per_turn, c.max_length_recoveries,
            c.repeat_warn_after, c.max_output_tokens) == (30, 16, 3, 3, 4096)


def test_answer_without_tools(tmp_path):
    agent, provider, _ = make([final("hi")], tmp_path=tmp_path)
    r = agent.run("say hi", "sys")
    assert (r.stop_reason, r.final_text, r.rounds, r.handoffs, r.error) == ("end_turn", "hi", 1, 0, "")
    assert [m.role for m in r.transcript] == ["system", "user", "assistant"]
    assert provider.calls[0][0] == Message("system", "sys")
    assert provider.calls[0][1] == Message("user", "say hi")


def test_one_tool_call_then_end_turn(tmp_path):
    echo = EchoTool()
    agent, provider, _ = make([tools_turn(call("c1", x="a")), final("ok")], echo, tmp_path=tmp_path)
    r = agent.run("task", "sys")
    assert r.stop_reason == "end_turn"
    assert r.final_text == "ok"
    assert r.rounds == 2
    assert r.tool_calls == [call("c1", x="a")]
    assert echo.runs == [{"x": "a"}]
    assert [m.role for m in r.transcript] == ["system", "user", "assistant", "tool", "assistant"]
    t = r.transcript[3]
    assert (t.tool_call_id, t.text, t.ok) == ("c1", "echo:a", True)
    # second LLM call saw the tool result, and tool schemas come from the provider
    assert provider.calls[1][-1] == t
    assert provider.tools_seen[0] == agent.registry.openai_schemas()
    assert_paired(r.transcript)


def test_context_state_survives_between_calls(tmp_path):
    reg = default_registry()
    provider = ScriptedProvider([
        tools_turn(call("a", "todo", action="add", text="write tests")),
        tools_turn(call("b", "todo", action="list")),
        final(),
    ])
    agent = ToolLoopAgent(provider, reg, ToolContext(cwd=tmp_path))
    r = agent.run("t", "s")
    assert "write tests" in tool_msgs(r)["b"].text


# ── pairing invariant on every exit path ─────────────────────────────────

def test_tool_raising_gets_error_result_and_loop_continues(tmp_path):
    agent, _, _ = make([tools_turn(call("c1", "explode")), final()],
                       ExplodingTool(), tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert r.stop_reason == "end_turn"
    m = tool_msgs(r)["c1"]
    assert not m.ok and "kaboom" in m.text
    assert_paired(r.transcript)


def test_unknown_tool(tmp_path):
    agent, _, _ = make([tools_turn(call("c1", "nope")), final()], tmp_path=tmp_path)
    r = agent.run("t", "s")
    m = tool_msgs(r)["c1"]
    assert not m.ok and "unknown tool" in m.text and "nope" in m.text
    assert_paired(r.transcript)


def test_too_many_calls_are_skipped_but_paired(tmp_path):
    echo = EchoTool()
    calls = [call(f"c{i}", x=str(i)) for i in range(4)]
    agent, _, _ = make([tools_turn(*calls), final()], echo, tmp_path=tmp_path,
                       config=LoopConfig(max_tool_calls_per_turn=2))
    r = agent.run("t", "s")
    assert len(echo.runs) == 2
    msgs = tool_msgs(r)
    assert msgs["c0"].ok and msgs["c1"].ok
    for cid in ("c2", "c3"):
        assert not msgs[cid].ok
        assert msgs[cid].text == "skipped: too many tool calls in one turn"
    assert_paired(r.transcript)


def test_cancel_mid_turn_fills_remaining(tmp_path):
    cancel = threading.Event()
    echo = EchoTool()
    agent, provider, _ = make(
        [tools_turn(call("c1", "cancel_me"), call("c2", x="b"), call("c3", x="c")), final()],
        CancelTool(cancel), echo, tmp_path=tmp_path, cancel=cancel)
    r = agent.run("t", "s")
    assert r.stop_reason == "cancelled"
    assert echo.runs == []
    msgs = tool_msgs(r)
    assert msgs["c1"].ok
    assert [(msgs[c].ok, msgs[c].text) for c in ("c2", "c3")] == [(False, "cancelled")] * 2
    assert len(provider.calls) == 1
    assert_paired(r.transcript)


def test_cancel_during_llm_call_with_plain_answer_is_cancelled(tmp_path):
    """A cancel that arrives while complete() runs wins over the answer.

    ACP answers a cancelled session/prompt with stopReason "cancelled", so the
    loop does too. The answer text is kept in final_text and the transcript.
    """
    cancel = threading.Event()

    class CancellingProvider(ScriptedProvider):
        def complete(self, messages, tools, max_output_tokens=4096):
            cancel.set()
            return super().complete(messages, tools, max_output_tokens)

    provider = CancellingProvider([final("answer")])
    events: list[AgentEvent] = []
    r = ToolLoopAgent(provider, ToolRegistry(), ToolContext(cwd=tmp_path), cancel=cancel,
                      on_event=events.append).run("t", "s")
    assert (r.stop_reason, r.final_text, r.rounds) == ("cancelled", "answer", 1)
    assert r.transcript[-1] == Message("assistant", "answer")
    assert events[-1].data["stop_reason"] == "cancelled"


def test_cancel_during_llm_call_with_length_cut_is_cancelled(tmp_path):
    cancel = threading.Event()

    class CancellingProvider(ScriptedProvider):
        def complete(self, messages, tools, max_output_tokens=4096):
            cancel.set()
            return super().complete(messages, tools, max_output_tokens)

    provider = CancellingProvider([Completion("part", [], "length"), final("rest")])
    r = ToolLoopAgent(provider, ToolRegistry(), ToolContext(cwd=tmp_path), cancel=cancel).run("t", "s")
    assert (r.stop_reason, r.final_text, len(provider.calls)) == ("cancelled", "part", 1)


def test_cancel_before_start(tmp_path):
    cancel = threading.Event()
    cancel.set()
    agent, provider, _ = make([final()], tmp_path=tmp_path, cancel=cancel)
    r = agent.run("t", "s")
    assert (r.stop_reason, r.rounds) == ("cancelled", 0)
    assert provider.calls == []


def test_max_rounds(tmp_path):
    turns = [tools_turn(call(f"c{i}", x=str(i))) for i in range(5)]
    agent, provider, _ = make(turns, tmp_path=tmp_path, config=LoopConfig(max_rounds=3))
    r = agent.run("t", "s")
    assert (r.stop_reason, r.rounds) == ("max_rounds", 3)
    assert len(provider.calls) == 3
    assert len(r.tool_calls) == 3
    assert_paired(r.transcript)


def test_provider_error_after_tool_calls(tmp_path):
    agent, _, _ = make([tools_turn(call("c1"), call("c2")), LLMError("HTTP 500: down")],
                       tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert r.stop_reason == "error"
    assert "down" in r.error
    assert r.rounds == 1
    assert_paired(r.transcript)


def test_unexpected_provider_exception_is_error(tmp_path):
    agent, _, _ = make([ValueError("weird")], tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert r.stop_reason == "error" and "weird" in r.error


def test_context_overflow_that_cannot_shrink_is_exhausted(tmp_path):
    # no handoffs allowed and nothing to truncate → context_exhausted
    agent, provider, _ = make([ContextOverflowError("too long")], tmp_path=tmp_path,
                              config=LoopConfig(max_handoffs=0))
    r = agent.run("t", "s")
    assert r.stop_reason == "context_exhausted"
    assert "too long" in r.error
    assert (r.handoffs, r.truncations, len(provider.calls)) == (0, 0, 1)
    assert_paired(r.transcript)


def test_event_callback_failure_does_not_break_loop(tmp_path):
    def bad(_ev):
        raise RuntimeError("ui crashed")
    agent, _, _ = make([tools_turn(call("c1")), final()], tmp_path=tmp_path, on_event=bad)
    r = agent.run("t", "s")
    assert r.stop_reason == "end_turn"
    assert_paired(r.transcript)


# ── length recovery ──────────────────────────────────────────────────────

def test_length_recovery_then_success(tmp_path):
    agent, provider, _ = make([Completion("Hel", [], "length"), final("lo")], tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert r.stop_reason == "end_turn"
    assert r.final_text == "Hello"
    assert provider.calls[1][-1] == Message("user", CONTINUE_PROMPT)
    assert CONTINUE_PROMPT == "Continue exactly where you stopped."


def test_length_recovery_limit(tmp_path):
    turns = [Completion(str(i), [], "length") for i in range(4)]
    agent, provider, _ = make(turns, tmp_path=tmp_path, config=LoopConfig(max_length_recoveries=2))
    r = agent.run("t", "s")
    assert r.stop_reason == "error"
    assert "length" in r.error
    assert len(provider.calls) == 3
    assert r.final_text == "012"


def test_length_recovery_count_resets_after_tool_turn(tmp_path):
    # limit 1: two length cuts in a row would fail, but a tool turn between them resets the count
    turns = [Completion("a", [], "length"), tools_turn(call("c1")),
             Completion("b", [], "length"), final("B")]
    agent, provider, _ = make(turns, tmp_path=tmp_path, config=LoopConfig(max_length_recoveries=1))
    r = agent.run("t", "s")
    assert r.stop_reason == "end_turn"
    assert r.final_text == "bB"
    assert len(provider.calls) == 4


def test_length_with_tool_calls_executes_tools(tmp_path):
    echo = EchoTool()
    agent, _, _ = make([Completion("", [call("c1", x="a")], "length"), final()], echo,
                       tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert echo.runs == [{"x": "a"}]
    assert r.stop_reason == "end_turn"


# ── repeat detection ─────────────────────────────────────────────────────

def test_repeat_warning_on_third_identical_call(tmp_path):
    turns = [tools_turn(call(f"c{i}", x="same")) for i in range(4)] + [final()]
    agent, _, _ = make(turns, tmp_path=tmp_path)
    r = agent.run("t", "s")
    msgs = tool_msgs(r)
    assert not msgs["c0"].text.startswith("[warning]")
    assert not msgs["c1"].text.startswith("[warning]")
    assert msgs["c2"].text == "[warning] Same call repeated 3 times. Try a different approach.\necho:same"
    assert msgs["c3"].text.startswith("[warning] Same call repeated 4 times.")


def test_repeat_counter_resets_on_different_call(tmp_path):
    turns = [tools_turn(call("a", x="1"), call("b", x="1"), call("c", x="2"), call("d", x="1")), final()]
    agent, _, _ = make(turns, tmp_path=tmp_path)
    r = agent.run("t", "s")
    assert not any(m.text.startswith("[warning]") for m in tool_msgs(r).values())


def test_repeat_key_ignores_arg_order(tmp_path):
    turns = [tools_turn(ToolCall("a", "echo", {"x": "1", "y": 2}),
                        ToolCall("b", "echo", {"y": 2, "x": "1"}),
                        ToolCall("c", "echo", {"x": "1", "y": 2})), final()]
    agent, _, _ = make(turns, tmp_path=tmp_path)
    assert tool_msgs(agent.run("t", "s"))["c"].text.startswith("[warning]")


# ── events ───────────────────────────────────────────────────────────────

def test_event_order(tmp_path):
    agent, _, events = make([tools_turn(call("c1", x="a"), text="let me"), tools_turn(call("c2", "nope")),
                             final("bye")], tmp_path=tmp_path)
    agent.run("t", "s")
    kinds = [e.kind for e in events]
    assert kinds == ["message", "tool_call", "tool_update", "message", "tool_call", "tool_update",
                     "message", "done"]
    assert events[0].data["text"] == "let me"
    assert events[1].data == {"id": "c1", "name": "echo", "args": {"x": "a"}, "status": "pending"}
    assert events[2].data["id"] == "c1" and events[2].data["status"] == "completed"
    assert events[5].data["status"] == "failed"
    assert events[-1].data["stop_reason"] == "end_turn"


def test_done_event_on_cancel(tmp_path):
    cancel = threading.Event()
    cancel.set()
    agent, _, events = make([], tmp_path=tmp_path, cancel=cancel)
    agent.run("t", "s")
    assert [e.kind for e in events] == ["done"]
    assert events[0].data["stop_reason"] == "cancelled"


# ── Phase 3 hook points ──────────────────────────────────────────────────

def test_gate_denies_and_loop_continues(tmp_path):
    echo = EchoTool()

    class Gate:
        def authorize(self, c, tool):
            assert tool is echo
            return AuthResult(c.args.get("x") != "bad", "not allowed", Decision.DENY)

    agent, _, _ = make([tools_turn(call("c1", x="bad"), call("c2", x="good")), final()], echo,
                       tmp_path=tmp_path, gate=Gate())
    r = agent.run("t", "s")
    msgs = tool_msgs(r)
    assert (msgs["c1"].ok, msgs["c1"].text) == (False, "permission denied: not allowed")
    assert msgs["c2"].ok
    assert echo.runs == [{"x": "good"}]
    assert r.stop_reason == "end_turn"


def test_gate_failure_denies(tmp_path):
    echo = EchoTool()

    class Gate:
        def authorize(self, c, tool):
            raise RuntimeError("policy file broken")

    agent, _, _ = make([tools_turn(call("c1")), final()], echo, tmp_path=tmp_path, gate=Gate())
    r = agent.run("t", "s")
    m = tool_msgs(r)["c1"]
    assert not m.ok and m.text.startswith("permission denied:")
    assert echo.runs == []


def test_gate_not_consulted_for_unknown_tool(tmp_path):
    seen = []

    class Gate:
        def authorize(self, c, tool):
            seen.append(c.name)
            return AuthResult(True, "", Decision.ALLOW)

    agent, _, _ = make([tools_turn(call("c1", "nope")), final()], tmp_path=tmp_path, gate=Gate())
    agent.run("t", "s")
    assert seen == []


def test_handoff_hook_runs_before_each_llm_call(tmp_path):
    seen: list[int] = []

    class Agent(ToolLoopAgent):
        def _maybe_handoff(self, state: RunState):
            seen.append(len(state.transcript))
            if len(seen) == 2:
                state.transcript = [state.transcript[0], Message("user", "summary")]
                return "handoff"
            return None

    provider = ScriptedProvider([tools_turn(call("c1")), final()])
    reg = ToolRegistry()
    reg.register(EchoTool())
    events: list[AgentEvent] = []
    r = Agent(provider, reg, ToolContext(cwd=tmp_path), on_event=events.append).run("t", "s")
    assert seen == [2, 4]
    assert r.handoffs == 1
    assert provider.calls[1] == [Message("system", "s"), Message("user", "summary")]
    assert "handoff" in [e.kind for e in events]


def test_overflow_hook_retries_same_round(tmp_path):
    class Agent(ToolLoopAgent):
        def _on_context_overflow(self, state: RunState, error: ContextOverflowError):
            state.transcript = state.transcript[:2]
            return "handoff"

    provider = ScriptedProvider([ContextOverflowError("big"), final("ok")])
    reg = ToolRegistry()
    r = Agent(provider, reg, ToolContext(cwd=tmp_path)).run("t", "s")
    assert (r.stop_reason, r.final_text, r.rounds, r.handoffs) == ("end_turn", "ok", 1, 1)


def test_truncated_outcome_is_not_a_handoff(tmp_path):
    class Agent(ToolLoopAgent):
        def _maybe_handoff(self, state: RunState):
            return "truncated" if state.rounds == 1 else None

    provider = ScriptedProvider([tools_turn(call("c1")), final()])
    reg = ToolRegistry()
    reg.register(EchoTool())
    events: list[AgentEvent] = []
    r = Agent(provider, reg, ToolContext(cwd=tmp_path), on_event=events.append).run("t", "s")
    assert (r.handoffs, r.truncations) == (0, 1)
    assert [e.data for e in events if e.kind == "handoff"] == [
        {"count": 0, "reason": "threshold", "mode": "truncated"}]


def test_bad_hook_outcome_is_an_error(tmp_path):
    class Agent(ToolLoopAgent):
        def _maybe_handoff(self, state: RunState):
            return True  # Phase 2 bool shape is no longer accepted

    r = Agent(ScriptedProvider([final()]), ToolRegistry(), ToolContext(cwd=tmp_path)).run("t", "s")
    assert r.stop_reason == "error" and "context hook" in r.error


# ── last-resort safety net ───────────────────────────────────────────────

def test_internal_failure_mid_turn_still_paired(tmp_path):
    class BrokenRegistry(ToolRegistry):
        def get(self, name):
            raise RuntimeError("registry corrupted")

    reg = BrokenRegistry()
    reg.register(EchoTool())
    provider = ScriptedProvider([tools_turn(call("c1"), call("c2")), final()])
    events: list[AgentEvent] = []
    r = ToolLoopAgent(provider, reg, ToolContext(cwd=tmp_path), on_event=events.append).run("t", "s")
    assert r.stop_reason == "error"
    assert "registry corrupted" in r.error
    assert_paired(r.transcript)
    assert all(not m.ok for m in tool_msgs(r).values())
    assert events[-1].kind == "done"


def test_seal_tool_pairs_fills_gaps_in_place():
    from core.agents.tool_loop import INTERRUPTED_TEXT, seal_tool_pairs
    t = [
        Message("system", "s"), Message("user", "u"),
        Message("assistant", "", [call("a"), call("b")]),
        Message("tool", "ra", tool_call_id="a"),
        Message("assistant", "", [call("c")]),
    ]
    sealed = seal_tool_pairs(t)
    assert_paired(sealed)
    assert [m.tool_call_id for m in sealed if m.role == "tool"] == ["a", "b", "c"]
    assert sealed[4] == Message("tool", INTERRUPTED_TEXT, tool_call_id="b", ok=False)


def test_run_with_history_continues_a_conversation(tmp_path: Path):
    """ACP sessions pass the previous turns; the new task comes after them."""
    history = [Message("user", "first"), Message("assistant", "answer one")]
    provider = ScriptedProvider([Completion("answer two", [], "stop")])
    agent = ToolLoopAgent(provider, default_registry(), ToolContext(cwd=tmp_path))
    res = agent.run("second", "sys", history=history)
    sent = provider.calls[0]
    assert [(m.role, m.text) for m in sent] == [("system", "sys"), ("user", "first"),
                                               ("assistant", "answer one"), ("user", "second")]
    assert [(m.role, m.text) for m in res.transcript][-2:] == [("user", "second"), ("assistant", "answer two")]


def test_run_with_history_seals_unpaired_calls(tmp_path: Path):
    history = [Message("user", "u"), Message("assistant", "", [ToolCall("x1", "echo", {})])]
    provider = ScriptedProvider([Completion("ok", [], "stop")])
    ToolLoopAgent(provider, default_registry(), ToolContext(cwd=tmp_path)).run("next", "sys", history=history)
    roles = [m.role for m in provider.calls[0]]
    assert roles == ["system", "user", "assistant", "tool", "user"]
