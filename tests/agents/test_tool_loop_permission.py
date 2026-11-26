from __future__ import annotations

import json
from pathlib import Path

from core.agents import AgentEvent, ToolLoopAgent
from core.llm.types import Completion, ToolCall
from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.permission import AuthResult, Decision, PermissionGate
from core.tools.registry import ToolRegistry
from tests.fakes import ScriptedProvider


class FakeShell(Tool):
    """Named like the real shell so the gate applies shell rules; never runs anything."""
    name = "shell"
    description = "fake shell"
    input_schema = {"type": "object"}

    def __init__(self) -> None:
        self.runs: list[str] = []

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.runs.append(args["command"])
        return ToolResult(True, f"ran {args['command']}")


def sh(cid: str, command: str) -> ToolCall:
    return ToolCall(cid, "shell", {"command": command})


def run(tmp_path: Path, calls: list[ToolCall], gate) -> tuple:
    shell = FakeShell()
    reg = ToolRegistry()
    reg.register(shell)
    provider = ScriptedProvider([Completion("", calls, "tool_calls"), Completion("done", [], "stop")])
    events: list[AgentEvent] = []
    r = ToolLoopAgent(provider, reg, ToolContext(cwd=tmp_path), gate=gate,
                      on_event=events.append).run("t", "s")
    tools = {m.tool_call_id: m for m in r.transcript if m.role == "tool"}
    return r, shell, tools, events


def test_deny_then_loop_continues(tmp_path):
    log = tmp_path / "audit.jsonl"
    gate = PermissionGate(overrides_path=None, audit_path=log)
    r, shell, tools, events = run(tmp_path, [sh("a", "sudo rm x"), sh("b", "ls")], gate)
    assert r.stop_reason == "end_turn"
    assert shell.runs == ["ls"]
    assert not tools["a"].ok
    assert tools["a"].text.startswith("permission denied: shell: sudo")
    assert tools["b"].ok
    assert "permission_ask" not in [e.kind for e in events]
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    assert [(x["call_id"], x["final"]) for x in rows] == [("a", "deny"), ("b", "allow")]


def test_unattended_ask_is_denied_and_reported(tmp_path):
    gate = PermissionGate(overrides_path=None, audit_path=None, interactive=False)
    r, shell, tools, events = run(tmp_path, [sh("a", "pip install x")], gate)
    assert shell.runs == []
    assert not tools["a"].ok and tools["a"].text.startswith("permission denied:")
    kinds = [e.kind for e in events]
    assert kinds[:4] == ["message", "tool_call", "permission_ask", "tool_update"]
    ask = events[2].data
    assert (ask["id"], ask["name"], ask["allowed"]) == ("a", "shell", False)
    assert ask["args"] == {"command": "pip install x"}
    assert "install" in ask["reason"]


def test_interactive_ask_approved_runs_tool(tmp_path):
    asked: list[str] = []

    def asker(call: ToolCall, reason: str) -> bool:
        asked.append(call.id)
        return True

    gate = PermissionGate(overrides_path=None, audit_path=None, interactive=True, asker=asker)
    r, shell, tools, events = run(tmp_path, [sh("a", "curl https://x")], gate)
    assert asked == ["a"]
    assert shell.runs == ["curl https://x"]
    assert tools["a"].ok
    ask = [e for e in events if e.kind == "permission_ask"]
    assert len(ask) == 1 and ask[0].data["allowed"] is True


def test_custom_gate_with_auth_result(tmp_path):
    class Gate:
        def authorize(self, call, tool):
            return AuthResult(False, "asked: no", Decision.ASK)

    r, shell, tools, events = run(tmp_path, [sh("a", "ls")], Gate())
    assert tools["a"].text == "permission denied: asked: no"
    assert [e.kind for e in events].count("permission_ask") == 1


def test_gate_with_wrong_return_type_denies(tmp_path):
    class OldGate:
        def authorize(self, call, tool):
            return True, ""  # Phase 2 tuple shape: not an AuthResult → fail closed

    r, shell, tools, _ = run(tmp_path, [sh("a", "ls")], OldGate())
    assert shell.runs == []
    assert not tools["a"].ok and tools["a"].text.startswith("permission denied:")


def test_permission_ask_event_is_redacted_but_asker_sees_all(tmp_path):
    seen: list[str] = []

    def asker(call: ToolCall, reason: str) -> bool:
        seen.append(call.args["command"])
        return False

    cmd = "curl -H 'Authorization: Bearer s3cr3tT0ken' https://x"
    gate = PermissionGate(overrides_path=None, audit_path=None, interactive=True, asker=asker)
    r, shell, tools, events = run(tmp_path, [sh("a", cmd)], gate)
    assert seen == [cmd]
    ask = next(e.data for e in events if e.kind == "permission_ask")
    assert "s3cr3tT0ken" not in json.dumps(ask, ensure_ascii=False)
    assert "«redacted»" in ask["args"]["command"]


def test_events_are_redacted_but_tool_and_asker_get_raw(tmp_path):
    """tool_call, tool_update and message events leave the process (web
    console); they carry redacted text. The tool and the asker see the raw call."""
    secret_cmd = "echo token=abc123secret && curl -H 'Authorization: Bearer sk-ant-abcdefghijkl' x"
    asked = []
    gate = PermissionGate(overrides_path=None, audit_path=None, interactive=True,
                          asker=lambda call, reason: asked.append(call.args["command"]) or True)
    shell = FakeShell()
    reg = ToolRegistry()
    reg.register(shell)
    provider = ScriptedProvider([
        Completion("my key is sk-ant-abcdefghijkl", [sh("a", secret_cmd)], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    events: list[AgentEvent] = []
    ToolLoopAgent(provider, reg, ToolContext(cwd=tmp_path), gate=gate, on_event=events.append).run("t", "s")
    assert shell.runs == [secret_cmd]
    assert asked == [secret_cmd]
    dumped = json.dumps([e.data for e in events])
    assert "abc123secret" not in dumped
    assert "sk-ant-abcdefghijkl" not in dumped
    call_ev = next(e for e in events if e.kind == "tool_call")
    assert "«redacted»" in call_ev.data["args"]["command"]
    upd = next(e for e in events if e.kind == "tool_update")
    assert "«redacted»" in upd.data["text"]
