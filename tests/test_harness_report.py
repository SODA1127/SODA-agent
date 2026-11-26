"""Report mode: read-only skills answer with a report and must not change files."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.agents.evaluator import EvaluationResult, EvaluatorAgent
from core.agents.generator import GeneratorAgent
from core.agents.result import TypedResult
from core.config import HarnessConfig
from core.harness import Harness, HarnessState
from core.journal import Journal
from core.llm.types import Completion, ToolCall
from core.sensors import RealSensorReport, run_real_sensors
from core.tools.permission import PermissionGate
from core.workspace import create_workspace, discard, new_sprint_id
from tests.fakes import ScriptedProvider
from tests.gitrepo import branches, snapshot
from tests.test_harness_loop import PYTEST, contract, edit, repo, worktrees  # noqa: F401 — fixture

IMPORT_OK = "python3 -c \"import calc\""
REPORT = "Finding: calc/__init__.py:2 add() returns a - b; it must return a + b."


def read(cid: str) -> ToolCall:
    return ToolCall(cid, "read_file", {"path": "calc/__init__.py"})


def report_harness(repo: Path, tmp_path: Path, provider, *, config: dict, plan_verify=(), profile=None,
                   judge=None, max_retries: int = 1):
    events: list[dict] = []
    skill = SimpleNamespace(name="review", skill_md="# review\n", path="skills/review", config=config)
    cfg = HarnessConfig(repo=str(repo), max_retries=max_retries,
                        profile=profile or config.get("profile", "workspace-write"))
    gate = PermissionGate(cfg.profile, overrides_path=None, audit_path=None)
    h = Harness(skill, config=cfg, provider=provider, gate=gate, on_event=events.append)
    h.project_root = tmp_path
    h.journal = Journal(tmp_path)
    h.knowledge = SimpleNamespace(load_all=lambda: "")
    h.planner.plan = lambda goal, skill_md, knowledge="": contract(verify=list(plan_verify))
    h.evaluator.guide = lambda contract, skill_md: ""
    seen: dict = {}

    def default_judge(c, report_text, sensors):
        seen["report"], seen["sensors"] = report_text, sensors
        return TypedResult.ok(EvaluationResult(True, 90, [], "clear report"))

    h.evaluator.judge_report = judge or default_judge
    h.evaluator.judge = lambda c, d, r: pytest.fail("diff judge must not run in report mode")
    return h, events, seen


READ_ONLY = {"profile": "read-only", "output": "report", "verify": [IMPORT_OK],
             "tools": ["read_file", "rg", "tree", "todo"]}


def test_read_only_report_end_to_end(repo: Path, tmp_path: Path):
    before = snapshot(repo)
    provider = ScriptedProvider([
        Completion("", [read("c1")], "tool_calls"),
        Completion(REPORT, [], "stop"),
    ])
    h, events, seen = report_harness(repo, tmp_path, provider, config=READ_ONLY)
    res = h.run_sprint("review add").unwrap()

    assert res.state is HarnessState.DONE
    assert res.output == "report" and res.report == REPORT
    assert res.branch is None and res.diff_stat == ""
    assert not [b for b in branches(repo) if b.startswith("soda/")]  # nothing committed
    assert worktrees(repo) == []
    assert snapshot(repo) == before
    # the judge got the report and the measured evidence
    assert seen["report"] == REPORT
    names = [n for n, _, _ in seen["sensors"].checks]
    assert names == ["unchanged", f"verify: {IMPORT_OK}", "report"]
    assert "forbidden" not in names and "diff" not in names
    # the model saw only read-only tools and report instructions
    tool_names = {t["function"]["name"] for t in provider.tools_seen[0]}
    assert tool_names == {"read_file", "rg", "tree", "todo"}
    assert "report" in provider.calls[0][0].text.lower()
    done = events[-1]
    assert done["state"] == "done" and done["branch"] is None
    journal = next((tmp_path / "docs" / "journal").iterdir()).read_text()
    assert REPORT in journal and "report" in journal


def test_report_mode_fails_when_files_change(repo: Path, tmp_path: Path):
    """A writing profile with output: report — the agent edits a file anyway."""
    before = snapshot(repo)
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("I fixed it.", [], "stop"),
    ])
    h, events, seen = report_harness(repo, tmp_path, provider,
                                     config={"profile": "workspace-write", "output": "report"})
    res = h.run_sprint("review add").unwrap()
    assert res.state is HarnessState.FAILED and res.report == ""
    assert "report" not in seen  # judge never ran
    bad = next(e for e in events if e["type"] == "sensor" and e["name"] == "unchanged")
    assert not bad["passed"] and "calc/__init__.py" in bad["evidence"]
    assert worktrees(repo) == [] and snapshot(repo) == before
    assert not [b for b in branches(repo) if b.startswith("soda/")]


def test_report_mode_needs_a_report(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([Completion("   ", [], "stop")])
    h, events, seen = report_harness(repo, tmp_path, provider, config=READ_ONLY)
    res = h.run_sprint("review").unwrap()
    assert res.state is HarnessState.FAILED
    bad = next(e for e in events if e["type"] == "sensor" and e["name"] == "report")
    assert not bad["passed"]


def test_report_mode_failed_verify_fails(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([Completion(REPORT, [], "stop")])
    h, _, seen = report_harness(repo, tmp_path, provider, config={**READ_ONLY, "verify": [PYTEST]})
    res = h.run_sprint("review").unwrap()  # the buggy add() fails the test
    assert res.state is HarnessState.FAILED and "report" not in seen


def test_read_only_drops_planner_verify(repo: Path, tmp_path: Path):
    """The read-only gate would deny every planner command; they are dropped,
    the skill's trusted defaults still run."""
    provider = ScriptedProvider([Completion(REPORT, [], "stop")])
    h, _, seen = report_harness(repo, tmp_path, provider, config=READ_ONLY, plan_verify=[PYTEST])
    res = h.run_sprint("review").unwrap()
    assert res.state is HarnessState.DONE
    assert [n for n, _, _ in seen["sensors"].checks] == ["unchanged", f"verify: {IMPORT_OK}", "report"]


def test_read_only_profile_defaults_to_report(repo: Path, tmp_path: Path):
    """No output key: read-only means report."""
    provider = ScriptedProvider([Completion(REPORT, [], "stop")])
    h, _, seen = report_harness(repo, tmp_path, provider, config={"profile": "read-only"})
    res = h.run_sprint("review").unwrap()
    assert res.state is HarnessState.DONE and res.output == "report" and res.report == REPORT


def test_narrowed_to_read_only_forces_report(repo: Path, tmp_path: Path):
    """A diff skill run with --profile read-only cannot make a diff: report."""
    provider = ScriptedProvider([Completion(REPORT, [], "stop")])
    h, _, _ = report_harness(repo, tmp_path, provider, config={"profile": "workspace-write", "output": "diff"},
                             profile="read-only")
    assert h.run_sprint("review").unwrap().output == "report"


def test_report_judge_fail_retries_then_passes(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([Completion("too short", [], "stop"), Completion(REPORT, [], "stop")])
    verdicts = [TypedResult.ok(EvaluationResult(False, 30, ["name the line"], "vague")),
                TypedResult.ok(EvaluationResult(True, 85, [], "ok"))]
    h, _, _ = report_harness(repo, tmp_path, provider, config=READ_ONLY, max_retries=2,
                             judge=lambda c, r, s: verdicts.pop(0))
    res = h.run_sprint("review").unwrap()
    assert res.state is HarnessState.DONE and res.attempts == 2 and res.report == REPORT
    assert "name the line" in provider.calls[1][1].text


def test_diff_mode_unchanged(repo: Path, tmp_path: Path):
    """Default skills still commit a branch (smoke test of the diff path)."""
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    h, _, _ = report_harness(repo, tmp_path, provider, config={"profile": "workspace-write"})
    h.evaluator.judge = lambda c, d, r: TypedResult.ok(EvaluationResult(True, 90, [], "ok"))
    res = h.run_sprint("fix").unwrap()
    assert res.state is HarnessState.DONE and res.output == "diff" and res.branch and res.report == ""


# ── units ────────────────────────────────────────────────────────────────

def test_sensors_report_mode(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    try:
        r = run_real_sensors(ws, contract(), [], sandbox=False, output="report", report_text="x")
        assert r.passed and [c[0] for c in r.checks] == ["unchanged", "verify", "report"]
        (ws.path / "new.txt").write_text("x\n")
        r = run_real_sensors(ws, contract(), [], sandbox=False, output="report", report_text="x")
        assert not r.passed and "new.txt" in r.checks[0][2]
    finally:
        discard(ws)


def test_judge_report_prompt(monkeypatch):
    ev = EvaluatorAgent()
    seen = {}

    def fake_execute(prompt, system_prompt=None, **kw):
        seen["prompt"] = prompt
        return "RESULT: PASS\nSCORE: 80\nISSUES:\n- None\nFEEDBACK:\nok"

    monkeypatch.setattr(ev, "execute", fake_execute)
    sensors = RealSensorReport(True, [("unchanged", True, "worktree unchanged"), ("verify: x", True, "exit 0")])
    r = ev.judge_report(contract(), REPORT, sensors).unwrap()
    assert r.passed and r.score == 80
    assert REPORT in seen["prompt"] and "worktree unchanged" in seen["prompt"]
    assert "git diff" not in seen["prompt"]


def test_generate_in_report_instructions(repo: Path, monkeypatch):
    seen = {}

    class FakeLoop:
        def __init__(self, provider, registry, ctx, **kw):
            pass

        def run(self, task, system_prompt):
            seen["system"], seen["task"] = system_prompt, task
            return "r"

    monkeypatch.setattr("core.agents.generator.ToolLoopAgent", FakeLoop)
    GeneratorAgent().generate_in(SimpleNamespace(path=repo), contract(), "", "", "", object(), None, None,
                                 output="report", verify_commands=["make check"])
    assert "Do not change any file" in seen["system"]
    assert "str_replace to edit" not in seen["system"]
    assert "make check" in seen["task"]


def test_cli_prints_report(capsys):
    import cli
    from core.harness import SprintResult
    loop = SimpleNamespace(stop_reason="end_turn", rounds=2, tool_calls=[1], handoffs=0)
    cli.print_repo_result(SprintResult(goal="review", state=HarnessState.DONE, attempts=1, loop=loop,
                                       output="report", report=REPORT, implementation=REPORT))
    out = capsys.readouterr().out
    assert "[REPORT]" in out and REPORT in out and "nothing committed" in out and "[BRANCH]" not in out


def test_report_is_redacted_in_the_journal(repo: Path, tmp_path: Path):
    text = REPORT + "\nfound in .env: API_KEY=sk-ant-abcdefgh12345678 and token=hunter2hunter2"
    provider = ScriptedProvider([Completion(text, [], "stop")])
    h, events, seen = report_harness(repo, tmp_path, provider, config=READ_ONLY)
    res = h.run_sprint("review add").unwrap()
    assert res.state is HarnessState.DONE
    journal = next((tmp_path / "docs" / "journal").iterdir()).read_text()
    assert REPORT.splitlines()[0] in journal
    assert "sk-ant-abcdefgh12345678" not in journal and "hunter2hunter2" not in journal
