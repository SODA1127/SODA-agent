"""ToolLoopAgent: an LLM ↔ tool loop with hard limits (port of block/buzz `buzz-agent`).

Loop per round: cancel check → round limit → handoff check → LLM call →
length recovery → stop if no tool calls → run the tool calls in order.

Invariant: on every exit path, every tool call id in an assistant message has
exactly one ``Message(role="tool")`` right after that message.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from core.agents.base import BaseAgent, estimate_tokens
from core.agents.events import AgentEvent
from core.agents.handoff import (
    MAX_HANDOFFS,
    MAX_SUMMARY_FAILURES,
    TRUNCATE_TARGET,
    ContextOutcome,
    history_tokens,
    rebuild,
    should_handoff,
    summarize,
    truncate_oldest,
)
from core.llm.types import ContextOverflowError, LLMProvider, Message, ToolCall
from core.tools.base import Tool, ToolContext, ToolResult, truncate_middle
from core.tools.permission import AuthResult, Decision, redact_args, redact_secrets
from core.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

CONTINUE_PROMPT = "Continue exactly where you stopped."
SKIPPED_TEXT = "skipped: too many tool calls in one turn"
CANCELLED_TEXT = "cancelled"
INTERRUPTED_TEXT = "interrupted: no result was recorded for this call"
REPEAT_WARNING = "[warning] Same call repeated {n} times. Try a different approach.\n"


class PermissionGateLike(Protocol):
    """What the loop needs from a gate: ``core.tools.permission.PermissionGate``.

    ``authorize`` resolves ASK itself (through its pluggable asker) and returns
    the final answer plus the policy decision, so the loop can report ASKs.
    """

    def authorize(self, call: ToolCall, tool: Tool) -> AuthResult: ...


@dataclass
class LoopConfig:
    max_rounds: int = 30
    max_tool_calls_per_turn: int = 16
    max_length_recoveries: int = 3
    repeat_warn_after: int = 3
    max_output_tokens: int = 4096
    max_handoffs: int = MAX_HANDOFFS


@dataclass
class LoopResult:
    stop_reason: str  # end_turn | max_rounds | cancelled | context_exhausted | error
    final_text: str
    rounds: int
    tool_calls: list[ToolCall]
    transcript: list[Message]
    handoffs: int = 0  # summary handoffs only
    error: str = ""
    truncations: int = 0  # truncate_oldest passes (not handoffs)


@dataclass
class RunState:
    """Mutable state of one ``run()``. Hooks may replace ``transcript``."""

    task: str
    system_prompt: str
    transcript: list[Message]
    rounds: int = 0  # completed LLM calls
    handoffs: int = 0
    truncations: int = 0
    reserve_tokens: int = 0  # output limit + tool schemas: room besides the history
    overflow_truncated_round: int = -1  # round in which an overflow already led to truncation
    failed_summaries: int = 0  # count against max_handoffs
    summary_fail_streak: int = 0  # failures in a row; MAX_SUMMARY_FAILURES stops summary calls
    tool_calls: list[ToolCall] = field(default_factory=list)
    last_call_key: str | None = None
    repeat_streak: int = 0


def seal_tool_pairs(transcript: list[Message]) -> list[Message]:
    """Add an error tool message for every tool call that has no result.

    The loop never leaves a call unpaired by construction; this is the last
    safety net, so a provider never sees a dangling ``tool_use``.
    """
    out: list[Message] = []
    i = 0
    while i < len(transcript):
        m = transcript[i]
        out.append(m)
        i += 1
        if m.role != "assistant" or not m.tool_calls:
            continue
        have: set[str | None] = set()
        while i < len(transcript) and transcript[i].role == "tool":
            have.add(transcript[i].tool_call_id)
            out.append(transcript[i])
            i += 1
        for c in m.tool_calls:
            if c.id not in have:
                logger.warning("tool call %s (%s) had no result; sealing it", c.id, c.name)
                out.append(Message("tool", INTERRUPTED_TEXT, tool_call_id=c.id, ok=False))
    return out


def _call_key(call: ToolCall) -> str:
    try:
        args = json.dumps(call.args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        args = repr(call.args)
    return f"{call.name}\x00{args}"


class ToolLoopAgent(BaseAgent):
    """Runs a task by letting the LLM call tools until it answers without one.

    Inherits :class:`BaseAgent` for name/role/model/logging only; the loop talks
    to ``provider`` directly and never uses ``BaseAgent.execute``.
    """

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        ctx: ToolContext,
        *,
        gate: PermissionGateLike | None = None,
        config: LoopConfig | None = None,
        on_event: Callable[[AgentEvent], Any] | None = None,
        cancel: threading.Event | None = None,
        name: str = "ToolLoop",
    ) -> None:
        super().__init__(
            name=name,
            role="tool loop",
            model=str(getattr(provider, "model", "")),
            backend=type(provider).__name__,
        )
        self.provider = provider
        self.registry = registry
        self.ctx = ctx  # one context per agent, so todo state survives across calls
        self.gate = gate
        self.config = config or LoopConfig()
        self.on_event = on_event
        self.cancel = cancel or threading.Event()

    # ── public ───────────────────────────────────────────────────────────

    def run(self, task: str, system_prompt: str, *, history: list[Message] | None = None) -> LoopResult:
        """``history``: earlier turns (no system message) placed between the
        system prompt and ``task``, e.g. an ACP session's previous prompts.
        Unpaired tool calls in it are sealed first."""
        earlier = seal_tool_pairs([m for m in history or [] if m.role != "system"])
        state = RunState(task, system_prompt,
                         [Message("system", system_prompt), *earlier, Message("user", task)])
        try:
            stop, final_text, error = self._loop(state)
        except Exception as e:  # noqa: BLE001 — a bug here must not leave calls unpaired
            logger.exception("[%s] tool loop failed", self.name)
            stop, final_text, error = "error", "", f"{type(e).__name__}: {e}"
        state.transcript = seal_tool_pairs(state.transcript)
        logger.info("[%s] stop=%s rounds=%d tool_calls=%d handoffs=%d truncations=%d",
                    self.name, stop, state.rounds, len(state.tool_calls), state.handoffs,
                    state.truncations)
        self._emit("done", {"stop_reason": stop, "rounds": state.rounds, "error": redact_secrets(error),
                            "handoffs": state.handoffs, "truncations": state.truncations})
        return LoopResult(stop, final_text, state.rounds, list(state.tool_calls),
                          state.transcript, state.handoffs, error, state.truncations)

    # ── context hooks (core/agents/handoff.py) ───────────────────────────
    #
    # Both return a ContextOutcome: "handoff" (transcript replaced by a
    # summary; the loop counts it in ``handoffs``), "truncated" (oldest turns
    # dropped; counted in ``truncations``, not a handoff) or None (nothing
    # done). The loop emits a ``handoff`` event with ``mode`` "summary" or
    # "truncated" for both.

    def _maybe_handoff(self, state: RunState) -> ContextOutcome:
        """Before every LLM call: shrink the history if it is near the window."""
        if not should_handoff(state.transcript, self.provider.max_context_tokens, state.reserve_tokens):
            return None
        return self._shrink(state, overflow=False)

    def _on_context_overflow(self, state: RunState, error: ContextOverflowError) -> ContextOutcome:
        """The provider rejected the request as too long.

        None stops the run with ``context_exhausted``; anything else retries
        the same round. Ends for sure: each handoff uses one of
        ``max_handoffs``, and a truncation is tried once per round.
        """
        if state.overflow_truncated_round == state.rounds:
            return None
        return self._shrink(state, overflow=True)

    def _usable_tokens(self, state: RunState) -> int:
        window = self.provider.max_context_tokens
        return max(window - state.reserve_tokens, window // 4)

    def _may_summarize(self, state: RunState) -> bool:
        """A failed summary uses the budget too, and two failures in a row end
        summary calls for this run: otherwise a broken summary call (an HTTP
        500, a summary that overflows) is retried every round."""
        return (state.handoffs + state.failed_summaries < self.config.max_handoffs
                and state.summary_fail_streak < MAX_SUMMARY_FAILURES)

    def _shrink(self, state: RunState, *, overflow: bool) -> ContextOutcome:
        if self._may_summarize(state):
            try:
                summary = self._summarize(state)
            except Exception as e:  # noqa: BLE001 — fall back to truncation
                state.failed_summaries += 1
                state.summary_fail_streak += 1
                logger.warning("[%s] handoff summary failed (%d in a row): %s",
                               self.name, state.summary_fail_streak, e)
            else:
                state.summary_fail_streak = 0
                todos = self.ctx.state.get("todos") or []
                state.transcript = rebuild(state.system_prompt, state.task, summary, todos)
                return "handoff"
        target = int(TRUNCATE_TARGET * self._usable_tokens(state))
        if overflow:  # our estimate was too low: cut at least half
            target = min(target, history_tokens(state.transcript) // 2)
        cut = truncate_oldest(state.transcript, self.provider.max_context_tokens, target_tokens=target)
        if cut == state.transcript:
            return None
        state.transcript = cut
        if overflow:
            state.overflow_truncated_round = state.rounds
        return "truncated"

    def _summarize(self, state: RunState) -> str:
        """Summary call; if it overflows too, truncate its input and retry once."""
        try:
            return summarize(self.provider, state.transcript)
        except ContextOverflowError:
            smaller = truncate_oldest(state.transcript, self.provider.max_context_tokens,
                                      target_tokens=history_tokens(state.transcript) // 2)
            return summarize(self.provider, smaller)

    # ── loop ─────────────────────────────────────────────────────────────

    def _loop(self, state: RunState) -> tuple[str, str, str]:
        """Return ``(stop_reason, final_text, error)``."""
        cfg = self.config
        tools = self.provider.tool_schemas(self.registry)
        state.reserve_tokens = cfg.max_output_tokens + estimate_tokens(json.dumps(tools, default=str))
        recoveries = 0
        answer_parts: list[str] = []  # an answer cut by the length limit, continued
        last_text = ""
        while True:
            if self.cancel.is_set():
                return "cancelled", last_text, ""
            if state.rounds >= cfg.max_rounds:
                return "max_rounds", last_text, ""
            self._note_context(state, self._maybe_handoff(state), "threshold")
            try:
                comp = self.provider.complete(state.transcript, tools, cfg.max_output_tokens)
            except ContextOverflowError as e:
                outcome = self._on_context_overflow(state, e)
                if outcome is None:
                    return "context_exhausted", last_text, str(e)
                self._note_context(state, outcome, "overflow")
                continue
            except Exception as e:  # noqa: BLE001 — provider boundary
                logger.warning("[%s] LLM call failed: %s", self.name, e)
                return "error", last_text, f"{type(e).__name__}: {e}"

            state.rounds += 1
            calls = list(comp.tool_calls)
            state.transcript.append(Message("assistant", comp.text, calls))
            state.tool_calls.extend(calls)
            self._emit("message", {"role": "assistant", "text": redact_secrets(comp.text),
                                   "tool_calls": len(calls), "finish": comp.finish})

            if not calls:
                answer_parts.append(comp.text)
                last_text = "".join(answer_parts)
                if comp.finish != "length":
                    # A cancel that arrived during complete() wins over the answer:
                    # ACP answers a cancelled session/prompt with "cancelled".
                    # The answer stays in final_text and the transcript.
                    if self.cancel.is_set():
                        return "cancelled", last_text, ""
                    return "end_turn", last_text, ""
                if recoveries >= cfg.max_length_recoveries:
                    return "error", last_text, f"output hit the length limit {recoveries + 1} times in a row"
                recoveries += 1
                state.transcript.append(Message("user", CONTINUE_PROMPT))
                continue

            answer_parts.clear()
            recoveries = 0
            last_text = comp.text
            if not self._run_calls(state, calls):
                return "cancelled", last_text, ""

    def _run_calls(self, state: RunState, calls: list[ToolCall]) -> bool:
        """Run one turn's calls in order. Return False if cancelled mid-turn."""
        cancelled = False
        for i, call in enumerate(calls):
            # Events leave the process (ACP, web console): redacted. The tool
            # and the asker get the raw call.
            self._emit("tool_call", {"id": call.id, "name": call.name, "args": redact_args(call.args),
                                     "status": "pending"})
            if not cancelled and self.cancel.is_set():
                cancelled = True
            if cancelled:
                result = ToolResult(False, CANCELLED_TEXT)
            elif i >= self.config.max_tool_calls_per_turn:
                result = ToolResult(False, SKIPPED_TEXT)
            else:
                result = self._with_repeat_warning(state, call, self._execute(call))
            state.transcript.append(Message("tool", result.text, tool_call_id=call.id, ok=result.ok))
            self._emit("tool_update", {"id": call.id, "name": call.name,
                                       "status": "completed" if result.ok else "failed",
                                       "ok": result.ok, "text": redact_secrets(result.text)})
        return not cancelled

    def _execute(self, call: ToolCall) -> ToolResult:
        tool = self.registry.get(call.name)
        if tool is None:
            names = ", ".join(self.registry.names()) or "(none)"
            return ToolResult(False, f"unknown tool: {call.name}. Available tools: {names}")
        # The permission gate decides before anything runs.
        auth = self._authorize(call, tool)
        if auth.decision is Decision.ASK:
            # Sent after the asker answered: the asker (console, ACP
            # session/request_permission) is what talks to the user; this event
            # tells subscribers what was asked and what the answer was.
            # Redacted: events leave the process (phone console, logs).
            self._emit("permission_ask", {"id": call.id, "name": call.name,
                                          "args": redact_args(call.args),
                                          "reason": redact_secrets(auth.reason), "allowed": auth.allowed})
        if not auth.allowed:
            return ToolResult(False, f"permission denied: {auth.reason}")
        args = call.args if isinstance(call.args, dict) else {}
        try:
            return tool.run(args, self.ctx)
        except Exception as e:  # noqa: BLE001 — Tool.run should never raise; be safe anyway
            text = f"{call.name} error: {type(e).__name__}: {e}"
            return ToolResult(False, truncate_middle(text, self.ctx.max_result_bytes))

    def _authorize(self, call: ToolCall, tool: Tool) -> AuthResult:
        if self.gate is None:
            return AuthResult(True, "", Decision.ALLOW)
        try:
            auth = self.gate.authorize(call, tool)
            if not isinstance(auth, AuthResult):
                raise TypeError(f"gate returned {type(auth).__name__}, not AuthResult")
        except Exception as e:  # noqa: BLE001 — a broken gate denies, never allows
            logger.warning("[%s] permission gate failed: %s", self.name, e)
            return AuthResult(False, f"permission check failed: {type(e).__name__}: {e}", Decision.DENY)
        return auth

    def _with_repeat_warning(self, state: RunState, call: ToolCall, result: ToolResult) -> ToolResult:
        key = _call_key(call)
        if key == state.last_call_key:
            state.repeat_streak += 1
        else:
            state.last_call_key, state.repeat_streak = key, 1
        if state.repeat_streak >= self.config.repeat_warn_after:
            return ToolResult(result.ok, REPEAT_WARNING.format(n=state.repeat_streak) + result.text)
        return result

    # ── events ───────────────────────────────────────────────────────────

    def _note_context(self, state: RunState, outcome: ContextOutcome, reason: str) -> None:
        if outcome is None:
            return
        if outcome == "handoff":
            state.handoffs += 1
            mode = "summary"
        elif outcome == "truncated":
            state.truncations += 1
            mode = "truncated"
        else:
            raise ValueError(f"context hook returned {outcome!r}; expected 'handoff', 'truncated' or None")
        logger.info("[%s] context %s (%s): handoffs=%d truncations=%d",
                    self.name, mode, reason, state.handoffs, state.truncations)
        self._emit("handoff", {"count": state.handoffs, "reason": reason, "mode": mode})

    def _emit(self, kind: str, data: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(AgentEvent(kind, data))
        except Exception:  # noqa: BLE001 — a UI bug must not break the loop
            logger.warning("[%s] on_event callback failed for %s", self.name, kind, exc_info=True)
