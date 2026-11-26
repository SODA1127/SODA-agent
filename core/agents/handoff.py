"""Context handoff: summarize a long run and start over from the summary.

Port of block/buzz's handoff. Before each LLM call the tool loop estimates the
history size; above ``HANDOFF_THRESHOLD`` of the usable window it asks the
model (no tools) for a summary and replaces the transcript with
``system + original task (≤4 KiB) + summary + todo list + "continue"``.

When the handoff budget (``MAX_HANDOFFS`` per run) is used up, or the summary
call fails, :func:`truncate_oldest` drops the oldest turns instead. A
truncation is not a handoff and is counted apart.
"""
from __future__ import annotations

import json
from typing import Any, Literal

from core.agents.base import estimate_tokens
from core.llm.types import LLMError, Message
from core.tools.base import truncate_middle
from core.tools.todo import render_todos

HANDOFF_THRESHOLD = 0.9
MAX_HANDOFFS = 5
SUMMARY_MAX_TOKENS = 1500
ORIGINAL_TASK_MAX_BYTES = 4096
TRUNCATE_TARGET = 0.75  # truncate to well under the threshold, so it does not fire again at once
MESSAGE_OVERHEAD_TOKENS = 4  # role, separators
SUMMARY_TOOL_RESULT_MAX_BYTES = 2048
SUMMARY_TOOL_ARGS_MAX_BYTES = 1024
MIN_SUMMARY_INPUT_TOKENS = 256

ContextOutcome = Literal["handoff", "truncated"] | None
"""What a context hook did: summarized ("handoff"), cut turns ("truncated"), or nothing."""

HANDOFF_SYSTEM_PROMPT = """\
You hand off a coding agent's work to a fresh copy of the agent. That copy will
see only your summary, the original task and the todo list, so it must be able
to continue from your summary alone.

Write these sections:
1. Task: the goal in one or two sentences.
2. Done: what was done. Name the files changed, commands run and their results.
3. Decisions: what was decided or found, and why. Include failed approaches,
   so they are not tried again.
4. Remaining: what is still left to do.
5. Next step: the one action to take next.

Keep exact file paths, function names, error messages and commands. Do not
invent facts. Do not call tools. Stay under 1,500 tokens."""

TASK_HEADER = "## Original task"
SUMMARY_HEADER = "## Summary of the work so far"
TODO_HEADER = "## Todo list"
CONTINUE_AFTER_HANDOFF = "Continue the task from here."
HANDOFF_INTRO = "The context window was full, so this conversation was summarized and restarted."
TRUNCATION_NOTE = "[Earlier turns were removed to fit the context window.]"


# ── size ─────────────────────────────────────────────────────────────────

def _json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(value)


def history_tokens(messages: list[Message]) -> int:
    """Estimated tokens of ``messages``: text, tool call names and args, overhead."""
    total = 0
    for m in messages:
        total += MESSAGE_OVERHEAD_TOKENS + estimate_tokens(m.text)
        for c in m.tool_calls:
            total += estimate_tokens(c.name) + estimate_tokens(_json(c.args))
    return total


def should_handoff(messages: list[Message], max_context_tokens: int, reserve_tokens: int = 0) -> bool:
    """True above ``HANDOFF_THRESHOLD`` of the window left after ``reserve_tokens``.

    ``reserve_tokens`` is room the request needs besides the history: the
    output limit and the tool schemas.
    """
    usable = max(max_context_tokens - reserve_tokens, max_context_tokens // 4)
    return history_tokens(messages) > HANDOFF_THRESHOLD * usable


# ── summary and rebuild ──────────────────────────────────────────────────

def render_transcript(messages: list[Message]) -> str:
    """The conversation as plain text (system prompt left out).

    Sent as text, not as tool blocks: some APIs reject tool_use/tool_result
    blocks in a request that has no tools.
    """
    parts: list[str] = []
    for m in messages:
        if m.role == "system":
            continue
        if m.role == "tool":
            status = "ok" if m.ok else "error"
            body = truncate_middle(m.text, SUMMARY_TOOL_RESULT_MAX_BYTES)
            parts.append(f"### tool result {m.tool_call_id} ({status})\n{body}")
            continue
        lines = [f"### {m.role}"]
        if m.text:
            lines.append(m.text)
        for c in m.tool_calls:
            lines.append(f"-> call {c.name} {truncate_middle(_json(c.args), SUMMARY_TOOL_ARGS_MAX_BYTES)}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def summarize(provider: Any, messages: list[Message]) -> str:
    """One LLM call with no tools. Raises ``ContextOverflowError``/``LLMError``.

    The rendered transcript is cut in the middle to fit the window, keeping the
    start (the task) and the end (the latest work).
    """
    intro = "Summarize this agent conversation for the handoff.\n\n"
    system = Message("system", HANDOFF_SYSTEM_PROMPT)
    fixed = history_tokens([system, Message("user", intro)])
    budget = max(provider.max_context_tokens - SUMMARY_MAX_TOKENS - fixed, MIN_SUMMARY_INPUT_TOKENS)
    # ≤ 0.5 tokens per UTF-8 byte (Korean 1.5 tokens / 3 bytes, others less)
    text = truncate_middle(render_transcript(messages), budget * 2)
    comp = provider.complete([system, Message("user", intro + text)], [], SUMMARY_MAX_TOKENS)
    summary = (comp.text or "").strip()
    if not summary:
        raise LLMError("handoff summary was empty")
    return summary


def rebuild(system: str, original_task: str, summary: str, todos: list[dict]) -> list[Message]:
    """New history: system + one user message with task, summary, todos, continue."""
    body = "\n\n".join([
        HANDOFF_INTRO,
        f"{TASK_HEADER}\n{truncate_middle(original_task, ORIGINAL_TASK_MAX_BYTES)}",
        f"{SUMMARY_HEADER}\n{summary}",
        f"{TODO_HEADER}\n{render_todos(todos or [])}",
        CONTINUE_AFTER_HANDOFF,
    ])
    return [Message("system", system), Message("user", body)]


# ── truncation ───────────────────────────────────────────────────────────

def _units(messages: list[Message]) -> list[list[Message]]:
    """Group into units that are removed together: an assistant message with its
    tool results, or a single user message. A stray tool message is its own unit."""
    units: list[list[Message]] = []
    for m in messages:
        if m.role == "tool" and units and units[-1][0].role == "assistant":
            units[-1].append(m)
        else:
            units.append([m])
    return units


def truncate_oldest(messages: list[Message], max_context_tokens: int,
                    target_tokens: int | None = None) -> list[Message]:
    """Drop the oldest turns until the history fits ``target_tokens``.

    Keeps the leading system message(s) and the first user message (the task
    or the handoff summary), removes whole units from the front so no tool
    call loses its result, and marks the cut with :data:`TRUNCATION_NOTE`.
    Default target: ``TRUNCATE_TARGET * max_context_tokens``. Returns the
    input unchanged (as a new list) when nothing needs to go.
    """
    target = int(TRUNCATE_TARGET * max_context_tokens) if target_tokens is None else target_tokens
    first_user = next((i for i, m in enumerate(messages) if m.role == "user"), None)
    if first_user is None or history_tokens(messages) <= target:
        return list(messages)
    head = list(messages[:first_user + 1])
    note = Message("user", TRUNCATION_NOTE)
    rest = list(messages[first_user + 1:])
    if rest and rest[0] == note:
        rest = rest[1:]
    units = _units(rest)
    size = history_tokens(head) + history_tokens([note]) + sum(history_tokens(u) for u in units)
    removed = 0
    while units and size > target:
        size -= history_tokens(units.pop(0))
        removed += 1
    if not removed:
        return list(messages)
    return head + [note] + [m for u in units for m in u]
