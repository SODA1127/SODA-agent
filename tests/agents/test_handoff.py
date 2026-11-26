from __future__ import annotations

from pathlib import Path

import pytest

from core.agents import AgentEvent, LoopConfig, ToolLoopAgent
from core.agents import handoff as ho
from core.agents.base import estimate_tokens
from core.agents.handoff import (
    HANDOFF_SYSTEM_PROMPT,
    HANDOFF_THRESHOLD,
    MAX_HANDOFFS,
    ORIGINAL_TASK_MAX_BYTES,
    SUMMARY_MAX_TOKENS,
    TRUNCATION_NOTE,
    history_tokens,
    rebuild,
    should_handoff,
    summarize,
    truncate_oldest,
)
from core.llm.anthropic import to_wire as anthropic_wire
from core.llm.openai_compat import _to_wire as openai_message
from core.llm.types import Completion, ContextOverflowError, LLMError, Message, ToolCall
from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.registry import ToolRegistry
from tests.agents.test_tool_loop import assert_paired
from tests.fakes import ScriptedProvider


def test_constants():
    assert (HANDOFF_THRESHOLD, MAX_HANDOFFS, SUMMARY_MAX_TOKENS, ORIGINAL_TASK_MAX_BYTES) == (
        0.9, 5, 1500, 4096)
    assert LoopConfig().max_handoffs == MAX_HANDOFFS


# ── token estimate and threshold ─────────────────────────────────────────

def test_history_tokens_counts_text_and_tool_calls():
    base = [Message("user", "a" * 400)]
    with_call = base + [Message("assistant", "", [ToolCall("c", "shell", {"command": "x" * 400})])]
    assert history_tokens(base) >= estimate_tokens("a" * 400)
    assert history_tokens(with_call) >= history_tokens(base) + estimate_tokens("x" * 400)
    assert history_tokens([]) == 0


def test_should_handoff_threshold():
    msgs = [Message("system", "s"), Message("user", "a" * 4000)]
    n = history_tokens(msgs)
    limit = int(n / HANDOFF_THRESHOLD) - 1  # n is just over 90% of limit
    assert should_handoff(msgs, limit)
    assert not should_handoff(msgs, limit + 50)
    # output/schema reserve shrinks the usable window
    assert should_handoff(msgs, limit + 50, reserve_tokens=100)


# ── rebuild ──────────────────────────────────────────────────────────────

def test_rebuild_structure():
    todos = [{"id": 1, "text": "write tests", "done": True}, {"id": 2, "text": "fix bug", "done": False}]
    out = rebuild("SYS", "fix the parser", "did X; next Y", todos)
    assert [m.role for m in out] == ["system", "user"]
    assert out[0].text == "SYS"
    body = out[1].text
    assert "fix the parser" in body and "did X; next Y" in body
    assert "[x] 1. write tests" in body and "[ ] 2. fix bug" in body
    assert body.rstrip().endswith(ho.CONTINUE_AFTER_HANDOFF)


def test_rebuild_cuts_original_task_to_4k():
    task = "가" * 3000 + "END"  # 9 KB
    body = rebuild("s", task, "sum", [])[1].text
    section = body.split(ho.TASK_HEADER, 1)[1].split(ho.SUMMARY_HEADER, 1)[0].strip()
    assert len(section.encode("utf-8")) <= ORIGINAL_TASK_MAX_BYTES
    assert "elided" in section and section.endswith("END")
    section.encode("utf-8")  # no broken character


def test_rebuild_without_todos():
    assert "(no todos)" in rebuild("s", "t", "sum", [])[1].text


# ── truncate_oldest ──────────────────────────────────────────────────────

def _turn(i: int, size: int = 400) -> list[Message]:
    calls = [ToolCall(f"c{i}a", "echo", {}), ToolCall(f"c{i}b", "echo", {})]
    return [Message("assistant", f"step {i}", calls),
            Message("tool", "r" * size, tool_call_id=f"c{i}a"),
            Message("tool", "r" * size, tool_call_id=f"c{i}b")]


def _long_transcript(turns: int = 10) -> list[Message]:
    msgs = [Message("system", "sys"), Message("user", "task")]
    for i in range(turns):
        msgs += _turn(i)
        if i == 4:
            msgs.append(Message("user", "Continue exactly where you stopped."))
    return msgs


def test_truncate_keeps_head_and_pairs():
    msgs = _long_transcript()
    limit = history_tokens(msgs) // 2
    out = truncate_oldest(msgs, limit)
    assert out[0].role == "system" and out[0].text.startswith("sys") and TRUNCATION_NOTE in out[0].text
    assert out[1] == msgs[1]
    assert history_tokens(out) <= int(limit * ho.TRUNCATE_TARGET)
    assert out[-3:] == msgs[-3:]  # newest turn kept
    assert_paired(out)
    assert len(out) < len(msgs)


def test_truncate_noop_when_it_fits():
    msgs = _long_transcript(2)
    assert truncate_oldest(msgs, 1_000_000) == msgs


def test_truncate_explicit_target_and_note_not_stacked():
    msgs = _long_transcript()
    once = truncate_oldest(msgs, 1_000_000, target_tokens=history_tokens(msgs) // 2)
    twice = truncate_oldest(once, 1_000_000, target_tokens=history_tokens(once) // 2)
    assert sum(m.text.count(TRUNCATION_NOTE) for m in twice) == 1
    assert len(twice) < len(once) < len(msgs)
    assert_paired(twice)


def test_truncate_can_remove_everything_but_head():
    msgs = _long_transcript(3)
    out = truncate_oldest(msgs, 1_000_000, target_tokens=1)
    assert out == [Message("system", f"sys\n\n{TRUNCATION_NOTE}"), msgs[1]]


def test_truncate_drops_orphan_tool_message_first():
    msgs = [Message("system", "s"), Message("user", "t"), Message("tool", "x" * 400, tool_call_id="zz")]
    msgs += _turn(1)
    out = truncate_oldest(msgs, 1_000_000, target_tokens=history_tokens(msgs) - 10)
    assert_paired(out)
    assert out[-3:] == msgs[-3:]


def _no_user_pairs_on_the_wire(msgs: list[Message], provider: str) -> None:
    if provider == "openai":
        wire = [openai_message(m) for m in msgs]
        roles = [w["role"] for w in wire]
        assert not any(a == b == "user" for a, b in zip(roles, roles[1:])), roles
        assert any(TRUNCATION_NOTE in (w["content"] or "") for w in wire)
    else:
        system, wire = anthropic_wire(msgs)
        # to_wire merges same-role turns; two user messages in a row would
        # show up as one user turn with two text blocks
        for w in wire:
            texts = [b for b in w["content"] if b["type"] == "text"]
            assert len(texts) <= 1, w
        assert TRUNCATION_NOTE in system


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_truncation_never_makes_two_user_messages_in_a_row(provider):
    msgs = _long_transcript()  # has a "continue" user message after turn 4
    total = history_tokens(msgs)
    cut_any = False
    for target in range(total // 20, total, max(total // 40, 1)):
        out = truncate_oldest(msgs, 1_000_000, target_tokens=target)
        if out == msgs:
            continue
        cut_any = True
        _no_user_pairs_on_the_wire(out, provider)
        assert_paired(out)
        again = truncate_oldest(out, 1_000_000, target_tokens=target // 2)
        if again != out:
            _no_user_pairs_on_the_wire(again, provider)
    assert cut_any


def test_truncation_note_without_system_message_goes_into_the_task():
    msgs = [Message("user", "task")] + _turn(1) + _turn(2)
    out = truncate_oldest(msgs, 1_000_000, target_tokens=1)
    assert out == [Message("user", f"task\n\n{TRUNCATION_NOTE}")]


# ── summarize ────────────────────────────────────────────────────────────

class RecordingProvider(ScriptedProvider):
    def __init__(self, completions, **kw):
        super().__init__(completions, **kw)
        self.max_outputs: list[int] = []

    def complete(self, messages, tools, max_output_tokens=4096):
        self.max_outputs.append(max_output_tokens)
        return super().complete(messages, tools, max_output_tokens)


def test_summarize_request_shape():
    p = RecordingProvider([Completion("SUMMARY", [], "stop")])
    msgs = [Message("system", "agent sys"), Message("user", "fix bug 42")] + _turn(1)
    assert summarize(p, msgs) == "SUMMARY"
    sent = p.calls[0]
    assert p.tools_seen[0] == []
    assert p.max_outputs == [SUMMARY_MAX_TOKENS]
    assert sent[0] == Message("system", HANDOFF_SYSTEM_PROMPT)
    assert [m.role for m in sent] == ["system", "user"]  # rendered as text: no tool blocks
    body = sent[1].text
    assert "fix bug 42" in body and "echo" in body and "step 1" in body
    assert "agent sys" not in body


def test_summarize_caps_long_tool_results():
    p = RecordingProvider([Completion("S", [], "stop")])
    msgs = [Message("user", "t"), Message("assistant", "", [ToolCall("c", "x", {})]),
            Message("tool", "z" * 100_000, tool_call_id="c")]
    summarize(p, msgs)
    assert len(p.calls[0][1].text) < 10_000


def test_summarize_fits_input_into_context():
    p = RecordingProvider([Completion("S", [], "stop")], max_context_tokens=4000)
    msgs = [Message("user", "t")] + [m for i in range(40) for m in _turn(i, 1500)]
    summarize(p, msgs)
    sent_tokens = history_tokens(p.calls[0])
    assert sent_tokens + SUMMARY_MAX_TOKENS <= 4000


def test_summarize_empty_is_error():
    with pytest.raises(LLMError):
        summarize(ScriptedProvider([Completion("  ", [], "stop")]), [Message("user", "t")])


def test_summarize_overflow_propagates():
    with pytest.raises(ContextOverflowError):
        summarize(ScriptedProvider([ContextOverflowError("big")]), [Message("user", "t")])


# ── loop integration ─────────────────────────────────────────────────────

class BigTool(Tool):
    name = "big"
    description = "returns a lot"
    input_schema = {"type": "object"}

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(True, "y" * 8000)  # ~2000 tokens


def tools_turn(cid: str, name: str = "big") -> Completion:
    return Completion("", [ToolCall(cid, name, {})], "tool_calls")


def final(text: str = "done") -> Completion:
    return Completion(text, [], "stop")


def summary(text: str = "SUMMARY-TEXT") -> Completion:
    return Completion(text, [], "stop")


def agent_for(provider, tmp_path: Path, **cfg):
    reg = ToolRegistry()
    reg.register(BigTool())
    events: list[AgentEvent] = []
    cfg.setdefault("max_output_tokens", 100)
    a = ToolLoopAgent(provider, reg, ToolContext(cwd=tmp_path), config=LoopConfig(**cfg),
                      on_event=events.append)
    return a, events


def handoff_events(events):
    return [e.data for e in events if e.kind == "handoff"]


def test_threshold_handoff_before_llm_call(tmp_path):
    p = RecordingProvider([tools_turn("c1"), summary(), final("ok")], max_context_tokens=2000)
    a, events = agent_for(p, tmp_path)
    a.ctx.state["todos"] = [{"id": 1, "text": "keep going", "done": False}]
    r = a.run("the task", "SYS")
    assert (r.stop_reason, r.final_text, r.handoffs, r.truncations) == ("end_turn", "ok", 1, 0)
    assert r.rounds == 2  # the summary call is not a round
    assert p.tools_seen[1] == []  # 2nd call was the summary
    after = p.calls[2]
    assert [m.role for m in after] == ["system", "user"]
    assert after[0].text == "SYS"
    assert "SUMMARY-TEXT" in after[1].text and "the task" in after[1].text
    assert "keep going" in after[1].text
    assert handoff_events(events) == [{"count": 1, "reason": "threshold", "mode": "summary"}]


def test_overflow_forces_handoff_and_retries_round(tmp_path):
    p = ScriptedProvider([tools_turn("c1", "big"), ContextOverflowError("too long"), summary(), final("ok")])
    a, events = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert (r.stop_reason, r.final_text, r.rounds, r.handoffs) == ("end_turn", "ok", 2, 1)
    assert handoff_events(events)[0]["reason"] == "overflow"
    assert_paired(r.transcript)


def test_summary_overflow_truncates_and_retries_once(tmp_path):
    p = ScriptedProvider([tools_turn("c1"), tools_turn("c2"), ContextOverflowError("main"),
                          ContextOverflowError("summary"), summary(), final("ok")])
    a, _ = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert (r.stop_reason, r.handoffs) == ("end_turn", 1)
    first, retry = p.calls[3], p.calls[4]
    assert len(retry[1].text) < len(first[1].text)  # the retry sent less


def test_truncation_is_not_counted_as_handoff(tmp_path):
    p = ScriptedProvider([tools_turn("c1"), tools_turn("c2"), ContextOverflowError("big"), final("ok")])
    a, events = agent_for(p, tmp_path, max_handoffs=0)
    r = a.run("t", "s")
    assert (r.stop_reason, r.handoffs, r.truncations) == ("end_turn", 0, 1)
    assert handoff_events(events) == [{"count": 0, "reason": "overflow", "mode": "truncated"}]
    assert TRUNCATION_NOTE in p.calls[-1][0].text  # in the system message
    assert events[-1].data["handoffs"] == 0 and events[-1].data["truncations"] == 1


def test_threshold_after_max_handoffs_truncates(tmp_path):
    p = ScriptedProvider([tools_turn("c1"), tools_turn("c2"), final("ok")], max_context_tokens=3000)
    a, events = agent_for(p, tmp_path, max_handoffs=0)
    r = a.run("t", "s")
    assert (r.stop_reason, r.handoffs) == ("end_turn", 0)
    assert r.truncations >= 1
    assert all(e["mode"] == "truncated" for e in handoff_events(events))


def test_summary_failure_falls_back_to_truncation(tmp_path):
    p = ScriptedProvider([tools_turn("c1"), tools_turn("c2"), LLMError("HTTP 500"), final("ok")],
                         max_context_tokens=3000)
    a, _ = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert (r.stop_reason, r.handoffs) == ("end_turn", 0)
    assert r.truncations >= 1


class SummaryAlwaysFails(ScriptedProvider):
    """Main calls give ``turns`` tool turns, then an answer; every summary call fails."""

    def __init__(self, turns: int, **kw) -> None:
        super().__init__([], **kw)
        self.turns = turns
        self.summary_calls = 0

    def complete(self, messages, tools, max_output_tokens=4096):
        self.calls.append(list(messages))
        self.tools_seen.append(list(tools))
        if not tools:
            self.summary_calls += 1
            raise LLMError("HTTP 500")
        if self.turns:
            self.turns -= 1
            return tools_turn(f"c{self.turns}")
        return final("ok")


def test_failed_summaries_stop_after_two_in_a_row(tmp_path):
    p = SummaryAlwaysFails(8, max_context_tokens=3000)
    a, events = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert (r.stop_reason, r.handoffs) == ("end_turn", 0)
    assert p.summary_calls == ho.MAX_SUMMARY_FAILURES == 2
    assert r.truncations >= 4  # truncation keeps the run going without more summary calls


def test_failed_summary_uses_the_handoff_budget(tmp_path):
    p = SummaryAlwaysFails(6, max_context_tokens=3000)
    a, _ = agent_for(p, tmp_path, max_handoffs=1)
    r = a.run("t", "s")
    assert r.stop_reason == "end_turn"
    assert p.summary_calls == 1


class AlwaysOverflow(ScriptedProvider):
    """Main calls (with tools) always overflow; summary calls (no tools) work."""

    def complete(self, messages, tools, max_output_tokens=4096):
        self.calls.append(list(messages))
        self.tools_seen.append(list(tools))
        if tools:
            raise ContextOverflowError("prompt is too long")
        return Completion("S", [], "stop")


def test_always_overflowing_provider_ends_after_max_handoffs(tmp_path):
    p = AlwaysOverflow([])
    a, events = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert r.stop_reason == "context_exhausted"
    assert r.handoffs == MAX_HANDOFFS
    assert len(p.calls) < 20
    assert [e["mode"] for e in handoff_events(events)].count("summary") == MAX_HANDOFFS


class OverflowEverything(ScriptedProvider):
    """Every call overflows, summaries included; a few tool turns come first."""

    def __init__(self, turns: int) -> None:
        super().__init__([])
        self.turns = turns

    def complete(self, messages, tools, max_output_tokens=4096):
        self.calls.append(list(messages))
        self.tools_seen.append(list(tools))
        if self.turns:
            self.turns -= 1
            return tools_turn(f"c{self.turns}")
        raise ContextOverflowError("prompt is too long")


@pytest.mark.parametrize("turns", [0, 1, 4])
def test_provider_that_always_overflows_ends(tmp_path, turns):
    p = OverflowEverything(turns)
    a, _ = agent_for(p, tmp_path)
    r = a.run("t", "s")
    assert r.stop_reason == "context_exhausted"
    assert r.handoffs == 0
    assert len(p.calls) < 50
    assert_paired(r.transcript)
