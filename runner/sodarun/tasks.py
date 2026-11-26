"""Background tasks of one Claude Code session (subagents, background shells, workflows).

The console shows them in a panel under the chat, like the Claude Code terminal does.
The state is computed over the **whole** transcript, one line at a time, in the same pass
that already reads the file (``tail.py`` calls :meth:`TaskTracker.reset` and
:meth:`TaskTracker.feed_raw`). A cheap byte check skips almost every line before JSON parsing.

Transcript shapes (Claude Code 2.x, checked on a real transcript)::

    assistant  tool_use {name: "Agent", input: {description, prompt, subagent_type,
                         run_in_background: true | "true"}}          # launch
    user       tool_result → "Async agent launched successfully. … agentId: <id>"
               toolUseResult {status: "async_launched", agentId, …}  # background only;
                                                                    # a foreground Agent returns its report
    assistant  tool_use {name: "Bash", input: {command, description?, run_in_background: true}}
    user       tool_result → toolUseResult {backgroundTaskId} / "… with ID: <id>"
    assistant  tool_use {name: "SendMessage"} → toolUseResult {resumedAgentId}   # a finished agent runs again

Completion is a ``<task-notification>`` block (``<task-id>``, ``<tool-use-id>``, ``<status>``,
``<summary>``, ``<result>`` …). The same block shows up in up to three lines:

    {"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>…"}
    {"type": "attachment", "attachment": {"type": "queued_command",
                                          "commandMode": "task-notification", "prompt": "…"}}
    {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": "…"}}

``<tool-use-id>`` is the launching tool_use id (or the SendMessage id that resumed the agent);
``<task-id>`` is the agentId (``a`` + 16 hex) or the shell task id. Notifications are matched by
either and applied once, so replaying a transcript gives the same state.

Only the description (redacted, ≤ 120 chars) leaves the Mac: never the prompt, the command
or the report.
"""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .redact import redact_secrets
from .subagents import AGENT_ID_RE

#: ``sub`` of every ``tasks`` event: one snapshot per line number at most.
TASKS_SUB = 1000
DESCRIPTION_CHARS = 120
#: A task with no notification after this long is treated as gone (session killed, lost line).
STALE_SECONDS = 6 * 3600
#: Finished tasks stay in snapshots this long (the console shows them for 30 s).
FINISHED_KEEP_SECONDS = 10 * 60
MAX_ITEMS = 50
_ID_CHARS = 128

_AGENT_TOOLS = ("Agent", "Task")
# A line can matter only if it has one of these (or the id of a launch still waiting for its result).
_HINTS = (b"task-notification", b"run_in_background", b'"Agent"', b'"Task"', b'"Workflow"',
          b'"SendMessage"', b"resumedAgentId", b"revivedAgentId")
_NOTIFICATION = re.compile(r"<task-notification>(.*?)</task-notification>", re.DOTALL)
_STATUS = {"completed": "completed", "failed": "failed", "killed": "stopped", "stopped": "stopped",
           "cancelled": "stopped", "canceled": "stopped", "error": "failed"}
_SUMMARY = re.compile(r'^\s*(Agent|Background command|Workflow|Monitor)\s+"(.*)"', re.DOTALL)
_SUMMARY_KIND = {"Agent": "agent", "Background command": "bash", "Workflow": "workflow"}
_AGENT_ID_TEXT = re.compile(r"agentId:\s*([A-Za-z0-9_-]{1,64})")
_BASH_ID_TEXT = re.compile(r"with ID:\s*([A-Za-z0-9_-]{1,64})")
_TASK_ID_TEXT = re.compile(r"\btask(?:[ _-]?id)?[:=]\s*([A-Za-z0-9_-]{1,64})", re.IGNORECASE)


def _tag(block: str, name: str) -> str | None:
    m = re.search(rf"<{name}>(.*?)</{name}>", block, re.DOTALL)
    return m.group(1).strip() if m else None


def short_description(text: Any) -> str:
    """Redacted, one line, at most :data:`DESCRIPTION_CHARS` characters."""
    s = " ".join(redact_secrets(str(text or "")).split())
    return s if len(s) <= DESCRIPTION_CHARS else s[: DESCRIPTION_CHARS - 1].rstrip() + "…"


def _epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _truthy(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


@dataclass
class Task:
    id: str
    kind: str  # agent | bash | workflow
    description: str
    started_at: str
    subagent_type: str | None = None
    status: str = "running"  # running | completed | failed | stopped
    ended_at: str | None = None
    agent_id: str | None = None  # its transcript: subagents/agent-<agentId>.jsonl

    def item(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "kind": self.kind, "description": self.description,
                               "startedAt": self.started_at, "status": self.status}
        if self.subagent_type:
            out["subagentType"] = self.subagent_type
        if self.ended_at:
            out["endedAt"] = self.ended_at
        if self.agent_id:
            out["agentId"] = self.agent_id
        return out


@dataclass
class _Launch:
    tool: str  # agent | bash | workflow | resume
    description: str = ""
    subagent_type: str | None = None
    background: bool = False


class TaskTracker:
    """Background tasks of one transcript. Feed every line in order; ask for :meth:`snapshot`."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.tasks: dict[str, Task] = {}  # key: the launching tool_use id
        self.alias: dict[str, str] = {}  # agentId / shell task id / SendMessage id → key
        self.waiting: dict[str, _Launch] = {}  # tool_use ids whose result has not come yet
        self.applied: set[tuple[str, str, str]] = set()  # notifications already applied
        #: Bumped on every change; the runner sends a snapshot when it moves.
        self.version = 0

    # ---- input ------------------------------------------------------------

    def feed_raw(self, raw: bytes) -> bool:
        """One JSONL line (bytes, no newline). True when the task set changed."""
        if not any(h in raw for h in _HINTS) and not any(k.encode() in raw for k in self.waiting):
            return False
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return False
        return self.feed(obj)

    def feed(self, obj: Any) -> bool:
        if not isinstance(obj, dict) or obj.get("isSidechain"):
            return False
        before = self.version
        ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
        kind = obj.get("type")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    self._launch(b, ts)
        elif kind == "user":
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        self._result(b, obj.get("toolUseResult"), ts)
            for text in _texts(content):
                self._notifications(text, ts)
        elif kind == "queue-operation" and isinstance(obj.get("content"), str):
            self._notifications(obj["content"], ts)
        elif kind == "attachment" and isinstance(obj.get("attachment"), dict):
            att = obj["attachment"]
            for key in ("prompt", "content"):
                for text in _texts(att.get(key)):
                    self._notifications(text, ts)
        return self.version != before

    def _launch(self, b: dict[str, Any], ts: str | None) -> None:
        tid = str(b.get("id") or "")[:_ID_CHARS]
        name = b.get("name")
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        if not tid:
            return
        if name in _AGENT_TOOLS:
            launch = _Launch("agent", short_description(inp.get("description") or inp.get("subagent_type") or "agent"),
                             short_description(inp.get("subagent_type")) or None, _truthy(inp.get("run_in_background")))
        elif name == "Bash" and _truthy(inp.get("run_in_background")):
            first = str(inp.get("command") or "").strip().splitlines()[:1]
            launch = _Launch("bash", short_description(inp.get("description") or (first[0] if first else "shell")),
                             background=True)
        elif name == "Workflow":
            launch = _Launch("workflow", short_description(
                inp.get("description") or inp.get("name") or inp.get("workflow") or "workflow"), background=True)
        elif name == "SendMessage":
            launch = _Launch("resume")
        else:
            return
        self.waiting[tid] = launch
        if launch.background:
            self._start(tid, launch, ts)

    def _start(self, key: str, launch: _Launch, ts: str | None) -> None:
        if key in self.tasks:
            return
        self.tasks[key] = Task(key, launch.tool, launch.description or launch.tool, ts or "", launch.subagent_type)
        self.version += 1

    def _finish(self, task: Task, status: str, ts: str | None) -> None:
        if task.status == status and task.ended_at:
            return
        task.status = status
        task.ended_at = ts or task.ended_at or task.started_at
        self.version += 1

    def _result(self, b: dict[str, Any], extra: Any, ts: str | None) -> None:
        key = str(b.get("tool_use_id") or "")[:_ID_CHARS]
        launch = self.waiting.pop(key, None)
        if launch is None:
            return
        extra = extra if isinstance(extra, dict) else {}
        text = _result_text(b.get("content"))
        error = bool(b.get("is_error"))
        if launch.tool == "resume":
            agent = extra.get("resumedAgentId") or extra.get("revivedAgentId")
            owner = self.alias.get(str(agent)) if isinstance(agent, str) else None
            task = self.tasks.get(owner) if owner else None
            if task is not None and not error:
                self.alias[key] = owner  # the next notification names this SendMessage id
                if task.status != "running":
                    task.status, task.started_at, task.ended_at = "running", ts or task.started_at, None
                    self.version += 1
            return
        if launch.tool == "agent":
            is_async = extra.get("status") == "async_launched" or extra.get("isAsync") is True or (
                text.lstrip().startswith("Async agent launched"))
            if is_async and not error:
                self._start(key, launch, ts)  # also a foreground call moved to the background
                agent = extra.get("agentId") if isinstance(extra.get("agentId"), str) else None
                m = None if agent else _AGENT_ID_TEXT.search(text)
                agent = agent or (m.group(1) if m else None)
                if agent:
                    self.alias[agent[:_ID_CHARS]] = key
                    if AGENT_ID_RE.match(agent) and self.tasks[key].agent_id != agent:
                        self.tasks[key].agent_id = agent
                        self.version += 1
                return
        else:
            bg = extra.get("backgroundTaskId") or extra.get("taskId")
            m = None if isinstance(bg, str) else (_BASH_ID_TEXT.search(text) or _TASK_ID_TEXT.search(text))
            bg = bg if isinstance(bg, str) else (m.group(1) if m else None)
            if bg and not error:
                self.alias[bg[:_ID_CHARS]] = key
                return
        task = self.tasks.get(key)
        if task is not None and task.status == "running":
            # Launch failed, or it ran in the foreground after all: it is over.
            self._finish(task, "failed" if error else "completed", ts)

    def _notifications(self, text: str, ts: str | None) -> None:
        if "<task-notification>" not in text:
            return
        for block in _NOTIFICATION.findall(text):
            task_id = (_tag(block, "task-id") or "")[:_ID_CHARS]
            tool_use = (_tag(block, "tool-use-id") or "")[:_ID_CHARS]
            status = _STATUS.get((_tag(block, "status") or "").lower())
            if not status or not (task_id or tool_use):
                continue  # e.g. "Stop hook feedback": not a task
            mark = (task_id, tool_use, status)
            if mark in self.applied:
                continue
            self.applied.add(mark)
            key = next((k for k in (
                tool_use if tool_use in self.tasks else None,
                self.alias.get(tool_use) if tool_use else None,
                self.alias.get(task_id) if task_id else None,
            ) if k and k in self.tasks), None)
            if key is None:
                # Launched before this file starts, or by a call we do not follow: show it as finished.
                summary = _SUMMARY.match(_tag(block, "summary") or "")
                if not summary or summary.group(1) not in _SUMMARY_KIND:
                    continue
                key = tool_use or task_id
                self._start(key, _Launch(_SUMMARY_KIND[summary.group(1)], short_description(html.unescape(summary.group(2)))), ts)
                if task_id:
                    self.alias[task_id] = key
                    if self.tasks[key].kind == "agent" and AGENT_ID_RE.match(task_id):
                        self.tasks[key].agent_id = task_id
            self._finish(self.tasks[key], status, ts)

    # ---- output -----------------------------------------------------------

    def all(self) -> list[Task]:
        return list(self.tasks.values())

    def snapshot(self, now: float | None = None) -> list[dict[str, Any]]:
        """Running tasks, then tasks that finished in the last :data:`FINISHED_KEEP_SECONDS`.

        Running tasks older than :data:`STALE_SECONDS` are left out: their notification never came.
        """
        now = time.time() if now is None else now
        running: list[dict[str, Any]] = []
        done: list[dict[str, Any]] = []
        for t in self.tasks.values():
            if t.status == "running":
                started = _epoch(t.started_at)
                if started is None or now - started <= STALE_SECONDS:
                    running.append(t.item())
            else:
                ended = _epoch(t.ended_at)
                if ended is not None and now - ended <= FINISHED_KEEP_SECONDS:
                    done.append(t.item())
        return (running + done[::-1])[:MAX_ITEMS]

    def event(self, seq: int, now: float | None = None) -> dict[str, Any]:
        return {"seq": seq, "sub": TASKS_SUB, "kind": "tasks", "items": self.snapshot(now)}


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [b if isinstance(b, str) else b.get("text") for b in content
                if isinstance(b, str) or (isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))]
    return []


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(_texts(content))
