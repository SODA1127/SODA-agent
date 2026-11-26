"""Tests for core.sensors: measured checks on a sprint worktree."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.agents.planner import SprintContract
from core.sensors import (
    SOURCE_PLANNER,
    SOURCE_SKILL,
    RealSensorReport,
    VerifyCommand,
    resolve_verify_commands,
    run_real_sensors,
)
from core.tools.base import ToolResult
from core.tools.permission import AuthResult, Decision, PermissionGate
from core.workspace import create_workspace, discard, new_sprint_id
from tests.gitrepo import make_repo


@pytest.fixture
def ws(tmp_path: Path):
    repo = make_repo(tmp_path)
    w = create_workspace(repo, new_sprint_id())
    yield w
    discard(w)


def gate(profile: str = "workspace-write", **kw) -> PermissionGate:
    return PermissionGate(profile, overrides_path=None, audit_path=None, **kw)


def checks(report: RealSensorReport) -> dict[str, tuple[bool, str]]:
    return {name: (ok, ev) for name, ok, ev in report.checks}


def fix(ws) -> None:
    (ws.path / "app.py").write_text("def add(a, b):\n    return a + b\n")


# ── resolve_verify_commands ──────────────────────────────────────────────

def test_resolve_prefers_contract_commands():
    c = SprintContract(goal="g", verify_commands=["pytest -q"])
    got = resolve_verify_commands(c, ["make test"])
    assert got == [VerifyCommand("pytest -q", SOURCE_PLANNER)]


def test_resolve_falls_back_to_skill_defaults():
    c = SprintContract(goal="g")
    got = resolve_verify_commands(c, ["make test", "", "  "])
    assert got == [VerifyCommand("make test", SOURCE_SKILL)]


def test_resolve_ignores_bad_skill_value():
    assert resolve_verify_commands(SprintContract(goal="g"), "make test") == [
        VerifyCommand("make test", SOURCE_SKILL)]
    assert resolve_verify_commands(SprintContract(goal="g"), None) == []


# ── checks ───────────────────────────────────────────────────────────────

def test_empty_diff_fails(ws):
    r = run_real_sensors(ws, SprintContract(goal="g"), [], gate=gate(), sandbox=False)
    assert not r.passed
    ok, ev = checks(r)["diff"]
    assert not ok and "no changes" in ev


def test_all_pass(ws):
    fix(ws)
    cmd = VerifyCommand("python3 -c 'import app; assert app.add(1, 2) == 3'", SOURCE_SKILL)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=gate(), sandbox=False)
    assert r.passed, r.checks
    assert [n for n, _, _ in r.checks] == ["diff", f"verify: {cmd.command}", "forbidden", "python_syntax"]


def test_failing_verify_fails(ws):
    (ws.path / "app.py").write_text("def add(a, b):\n    return 0\n")
    cmd = VerifyCommand("test -f nope.txt", SOURCE_PLANNER)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=gate(), sandbox=False)
    assert not r.passed
    ok, ev = checks(r)["verify: test -f nope.txt"]
    assert not ok and "exit_code: 1" in ev


def test_planner_command_goes_through_gate_and_ask_is_denied(ws):
    fix(ws)
    # an interpreter one-liner is ASK in workspace-write; unattended → DENY.
    # The gate is interactive and its asker says yes, but verify never asks.
    asked = []
    g = gate(interactive=True, asker=lambda call, reason: asked.append(call) or True)
    cmd = VerifyCommand("python3 -c \"open('marker', 'w').write('x')\"", SOURCE_PLANNER)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=g, sandbox=False)
    ok, ev = checks(r)[f"verify: {cmd.command}"]
    assert not ok
    assert ev.startswith("verify command denied by policy: ")
    assert not (ws.path / "marker").exists()
    assert asked == []
    assert not r.passed


def test_planner_command_layer1_deny(ws):
    fix(ws)
    cmd = VerifyCommand("git push origin HEAD", SOURCE_PLANNER)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=gate("full"), sandbox=False)
    ok, ev = checks(r)[f"verify: {cmd.command}"]
    assert not ok and "denied by policy" in ev and "git push" in ev


def test_plain_strings_are_untrusted(ws):
    fix(ws)
    r = run_real_sensors(ws, SprintContract(goal="g"), ["python3 -c \"open('m','w')\""],
                         gate=gate(), sandbox=False)
    assert not r.passed
    assert not (ws.path / "m").exists()


def test_skill_default_skips_gate(ws):
    fix(ws)

    class Recorder:
        calls = []

        def authorize(self, call, tool, *, unattended=False):
            self.calls.append(call)
            return AuthResult(False, "nope", Decision.DENY)

    rec = Recorder()
    cmd = VerifyCommand("python3 -c \"open('marker', 'w').write('x')\"", SOURCE_SKILL)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=rec, sandbox=False)
    assert r.passed, r.checks
    assert (ws.path / "marker").exists()
    assert rec.calls == []


def test_planner_command_allowed_runs(ws):
    fix(ws)
    (ws.path / "test_app.py").write_text("from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    cmd = VerifyCommand("python3 -m pytest -q -p no:cacheprovider", SOURCE_PLANNER)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], gate=gate(), sandbox=False)
    ok, ev = checks(r)[f"verify: {cmd.command}"]
    assert ok, ev
    assert "1 passed" in ev


def test_default_gate_is_workspace_write(ws):
    fix(ws)
    cmd = VerifyCommand("curl -s http://example.com", SOURCE_PLANNER)
    r = run_real_sensors(ws, SprintContract(goal="g"), [cmd], sandbox=False)
    assert "denied by policy" in checks(r)[f"verify: {cmd.command}"][1]


def test_no_verify_commands_is_recorded(ws):
    fix(ws)
    r = run_real_sensors(ws, SprintContract(goal="g"), [], gate=gate(), sandbox=False)
    assert r.passed
    ok, ev = checks(r)["verify"]
    assert ok and "no verify command" in ev


def test_verify_runs_sandboxed(ws, monkeypatch):
    fix(ws)
    seen = []

    def fake_run(self, args, ctx):
        seen.append((args, ctx))
        return ToolResult(True, "exit_code: 0\n")

    monkeypatch.setattr("core.tools.shell.ShellTool.run", fake_run)
    run_real_sensors(ws, SprintContract(goal="g"), [VerifyCommand("make test", SOURCE_SKILL)],
                     gate=gate(), sandbox=True, timeout_s=30)
    args, ctx = seen[0]
    assert args == {"command": "make test", "timeout_s": 30}
    assert ctx.sandbox is True and ctx.cwd == ws.path


def test_forbidden_in_added_lines(ws):
    (ws.path / "app.py").write_text("def add(a, b):\n    return a + b  # TODO: HACK around\n")
    c = SprintContract(goal="g", forbidden=["todo: hack", "xx", "return a - b"])
    r = run_real_sensors(ws, c, [], gate=gate(), sandbox=False)
    ok, ev = checks(r)["forbidden"]
    assert not ok
    assert "todo: hack" in ev
    assert "return a - b" not in ev  # only in a removed line
    assert "'xx'" not in ev  # shorter than 5 chars: skipped


def test_syntax_error_in_changed_file(ws):
    (ws.path / "app.py").write_text("def add(a, b)\n    return a + b\n")
    r = run_real_sensors(ws, SprintContract(goal="g"), [], gate=gate(), sandbox=False)
    ok, ev = checks(r)["python_syntax"]
    assert not ok and "app.py" in ev


def test_syntax_error_in_unchanged_file_is_ignored(tmp_path):
    repo = make_repo(tmp_path, {"old.py": "print 'py2'\n", "app.py": "x = 1\n"})
    w = create_workspace(repo, new_sprint_id())
    try:
        (w.path / "app.py").write_text("x = 2\n")
        r = run_real_sensors(w, SprintContract(goal="g"), [], gate=gate(), sandbox=False)
        assert checks(r)["python_syntax"][0]
    finally:
        discard(w)


# ── feedback ─────────────────────────────────────────────────────────────

def test_feedback_lists_failed_checks_only():
    r = RealSensorReport(False, [("diff", True, "1 file"), ("verify: x", False, "exit_code: 1\nboom")])
    fb = r.feedback()
    assert "verify: x" in fb and "boom" in fb
    assert "1 file" not in fb


def test_feedback_keeps_tail_and_is_bounded():
    long = "HEAD-MARK\n" + "y" * 50_000 + "\nTAIL-MARK"
    r = RealSensorReport(False, [("verify: a", False, long), ("verify: b", False, "short evidence")])
    fb = r.feedback(max_bytes=4096)
    assert len(fb.encode()) <= 4096
    assert "TAIL-MARK" in fb and "HEAD-MARK" not in fb
    assert "short evidence" in fb


def test_feedback_empty_when_passed():
    assert RealSensorReport(True, [("diff", True, "ok")]).feedback() == ""


def test_verify_gets_sprint_tmp_dir(ws, monkeypatch, tmp_path):
    fix(ws)
    seen = []
    monkeypatch.setattr("core.tools.shell.ShellTool.run",
                        lambda self, args, ctx: seen.append(ctx) or ToolResult(True, "exit_code: 0\n"))
    run_real_sensors(ws, SprintContract(goal="g"), [VerifyCommand("make test", SOURCE_SKILL)],
                     gate=gate(), sandbox=True, tmp_dir=tmp_path / "t")
    assert seen[0].tmp_dir == tmp_path / "t"


def test_cancel_skips_remaining_verify_commands(ws):
    import threading
    fix(ws)
    cancel = threading.Event()
    first = VerifyCommand("touch one", SOURCE_SKILL)
    second = VerifyCommand("touch two", SOURCE_SKILL)

    class CancelAfterFirst:
        def authorize(self, call, tool, *, unattended=False):  # pragma: no cover — skill cmds skip it
            raise AssertionError

    import core.tools.shell as shell_mod
    real_run = shell_mod.ShellTool.run

    def run_then_cancel(self, args, ctx):
        r = real_run(self, args, ctx)
        cancel.set()
        assert ctx.cancel is cancel
        return r

    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(shell_mod.ShellTool, "run", run_then_cancel)
    try:
        r = run_real_sensors(ws, SprintContract(goal="g"), [first, second], gate=CancelAfterFirst(),
                             sandbox=False, cancel=cancel)
    finally:
        mp.undo()
    assert (ws.path / "one").exists() and not (ws.path / "two").exists()
    ok, ev = checks(r)["verify: touch two"]
    assert not ok and ev == "cancelled before it ran"
    assert not r.passed
