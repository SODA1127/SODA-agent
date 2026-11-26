"""Repo sprints: Generator tool loop in a git worktree, measured sensors, judge."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.agents.evaluator import EvaluationResult
from core.agents.generator import GeneratorAgent
from core.agents.planner import SprintContract
from core.agents.result import TypedResult
from core.config import HarnessConfig
from core.harness import Harness, HarnessState
from core.journal import Journal
from core.llm.types import Completion, ToolCall
from core.tools.permission import PermissionGate
from core.workspace import WORKTREES_DIR, create_workspace, discard, new_sprint_id
from tests.fakes import ScriptedProvider
from tests.gitrepo import branches, git, make_repo, snapshot

BUGGY = "def add(a, b):\n    return a - b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
PYTEST = "python3 -m pytest -q -p no:cacheprovider"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path, {"calc/__init__.py": BUGGY, "tests/test_calc.py": TEST,
                                ".gitignore": ".pytest_cache/\n"})


def fake_skill(verify=None):
    config = {"verify": verify} if verify is not None else {}
    return SimpleNamespace(name="fake", skill_md="# fake skill\n", path="skills/fake", config=config)


def gate() -> PermissionGate:
    return PermissionGate("workspace-write", overrides_path=None, audit_path=None)


def contract(verify=(PYTEST,)) -> SprintContract:
    return SprintContract(goal="fix add", steps=["fix calc.add"], success_criteria=["add(2, 3) == 5"],
                          forbidden=["skip the test"], verify_commands=list(verify))


def edit(cid: str, old: str, new: str) -> ToolCall:
    return ToolCall(cid, "str_replace", {"path": "calc/__init__.py", "old_str": old, "new_str": new})


def sh(cid: str, command: str) -> ToolCall:
    return ToolCall(cid, "shell", {"command": command})


def make_harness(repo: Path, tmp_path: Path, provider, *, verify=None, plan=None, judge=None,
                 max_retries: int = 2, **config) -> tuple[Harness, list[dict]]:
    events: list[dict] = []
    cfg = HarnessConfig(repo=str(repo), max_retries=max_retries, **config)
    h = Harness(fake_skill(verify), config=cfg, provider=provider, gate=gate(), on_event=events.append)
    h.project_root = tmp_path  # failure records go here, not into SODA docs/
    h.journal = Journal(tmp_path)
    h.knowledge = SimpleNamespace(load_all=lambda: "")
    h.planner.plan = plan or (lambda goal, skill_md, knowledge="": contract())
    h.evaluator.guide = lambda contract, skill_md: "use the shell tool to run the tests"
    h.evaluator.judge = judge or (lambda c, d, r: TypedResult.ok(EvaluationResult(True, 92, [], "good")))
    return h, events


def worktrees(repo: Path) -> list[Path]:
    d = repo / WORKTREES_DIR
    return sorted(d.iterdir()) if d.exists() else []


# ── GeneratorAgent.generate_in ───────────────────────────────────────────

def test_generate_in_runs_tool_loop_in_worktree(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    try:
        provider = ScriptedProvider([
            Completion("", [edit("c1", "a - b", "a + b")], "tool_calls"),
            Completion("done", [], "stop"),
        ])
        events = []
        r = GeneratorAgent().generate_in(ws, contract(), "# skill", "guide", "fix this", provider, gate(),
                                         events.append, verify_commands=[PYTEST], max_rounds=5,
                                         sandbox=False)
        assert r.stop_reason == "end_turn" and r.rounds == 2
        assert "a + b" in (ws.path / "calc" / "__init__.py").read_text()
        assert "a - b" in (repo / "calc" / "__init__.py").read_text()  # original untouched
        system, task = provider.calls[0][0].text, provider.calls[0][1].text
        assert "tools" in system.lower() and "verify" in system.lower()
        assert "fix add" in task and "fix this" in task and PYTEST in task
        assert [e.kind for e in events][-1] == "done"
    finally:
        discard(ws)


def test_generate_in_passes_sandbox_flag(repo: Path, monkeypatch):
    seen = {}

    class FakeLoop:
        def __init__(self, provider, registry, ctx, **kw):
            seen["ctx"], seen["kw"] = ctx, kw

        def run(self, task, system_prompt):
            return "result"

    monkeypatch.setattr("core.agents.generator.ToolLoopAgent", FakeLoop)
    ws = SimpleNamespace(path=repo.resolve())
    assert GeneratorAgent().generate_in(ws, contract(), "", "", "", object(), gate(), None,
                                        sandbox=True, max_rounds=7) == "result"
    assert seen["ctx"].sandbox is True and seen["ctx"].cwd == repo.resolve()
    assert seen["kw"]["config"].max_rounds == 7


# ── Journal extra ────────────────────────────────────────────────────────

def test_journal_record_extra(tmp_path: Path):
    path = Journal(tmp_path).record(goal="g", contract=None, implementation="", evaluation=None,
                                    success=True, extra={"branch": "soda/x", "stop_reason": "end_turn",
                                                         "diff_stat": " a.py | 1 +"})
    text = path.read_text()
    assert "soda/x" in text and "end_turn" in text and "a.py | 1 +" in text


def test_journal_record_without_extra_unchanged(tmp_path: Path):
    path = Journal(tmp_path).record(goal="g", contract=None, implementation="", evaluation=None, success=False)
    assert "branch" not in path.read_text()


# ── Harness repo sprint ──────────────────────────────────────────────────

def test_success_keeps_branch_and_reports_diff_stat(repo: Path, tmp_path: Path):
    before = snapshot(repo)
    provider = ScriptedProvider([
        Completion("fixing", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("", [sh("c2", PYTEST)], "tool_calls"),
        Completion("Fixed add; tests pass.", [], "stop"),
    ])
    h, events = make_harness(repo, tmp_path, provider)
    res = h.run_sprint("fix add").unwrap()

    assert res.state is HarnessState.DONE
    assert res.attempts == 1
    assert res.branch and res.branch.startswith("soda/")
    assert "calc/__init__.py" in res.diff_stat and "1 file changed" in res.diff_stat
    assert res.loop.stop_reason == "end_turn"
    assert res.evaluation.passed and res.evaluation.score == 92
    # pytest really ran through the shell tool (in the sandbox when available)
    pytest_out = next(m.text for m in res.loop.transcript if m.role == "tool" and m.tool_call_id == "c2")
    assert "1 passed" in pytest_out, pytest_out
    # the branch has the commit; the worktree dir is gone; the user's tree is unchanged
    assert res.branch in branches(repo)
    assert "return a + b" in git(repo, "show", f"{res.branch}:calc/__init__.py")
    assert worktrees(repo) == []
    assert snapshot(repo) == before
    assert "return a - b" in (repo / "calc" / "__init__.py").read_text()

    kinds = [(e["type"], e.get("phase")) for e in events if e["type"] in ("phase", "done")]
    assert kinds == [("phase", "planning"), ("phase", "guiding"), ("phase", "generating"),
                     ("phase", "evaluating"), ("phase", "judging"), ("done", None)]
    sensors = [e for e in events if e["type"] == "sensor"]
    assert [s["name"] for s in sensors][:2] == ["diff", f"verify: {PYTEST}"]
    assert all(s["passed"] for s in sensors) and all(s["attempt"] == 1 for s in sensors)
    done = events[-1]
    assert done == {"type": "done", "state": "done", "stopReason": "end_turn", "branch": res.branch,
                    "attempts": 1}
    loop_events = [e for e in events if e["type"] == "loop"]
    assert loop_events and all(e["attempt"] == 1 for e in loop_events)
    assert {e["kind"] for e in loop_events} >= {"message", "tool_call", "tool_update", "done"}
    json.dumps(events)  # JSON-serializable
    journal = next((tmp_path / "docs" / "journal").iterdir()).read_text()
    assert res.branch in journal


def test_every_attempt_fails_discards_worktree(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a * b")], "tool_calls"),
        Completion("done?", [], "stop"),
        Completion("still stuck", [], "stop"),
    ])
    (repo / "calc" / "scratch.txt").write_text("user's untracked file\n")
    before = snapshot(repo)
    h, events = make_harness(repo, tmp_path, provider, max_retries=2)
    res = h.run_sprint("fix add").unwrap()

    assert res.state is HarnessState.FAILED
    assert res.attempts == 2
    assert res.branch is None
    assert not [b for b in branches(repo) if b.startswith("soda/")]
    assert worktrees(repo) == []
    assert snapshot(repo) == before
    assert (repo / "calc" / "scratch.txt").read_text() == "user's untracked file\n"
    # attempt 2 got the failure evidence of attempt 1
    second_task = provider.calls[2][1].text
    assert "FAILED: verify" in second_task and "assert" in second_task
    sensors = [e for e in events if e["type"] == "sensor" and not e["passed"]]
    assert {e["attempt"] for e in sensors} == {1, 2}
    assert ("phase", "judging") not in [(e["type"], e.get("phase")) for e in events]
    assert events[-1] == {"type": "done", "state": "failed", "stopReason": "end_turn", "branch": None,
                          "attempts": 2}


def test_judge_fail_then_pass(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
        Completion("", [edit("c2", "return a + b", "return b + a")], "tool_calls"),
        Completion("done again", [], "stop"),
    ])
    verdicts = [TypedResult.ok(EvaluationResult(False, 40, ["name the args better"], "meh")),
                TypedResult.ok(EvaluationResult(True, 88, [], "ok"))]
    h, _ = make_harness(repo, tmp_path, provider, judge=lambda c, d, r: verdicts.pop(0))
    res = h.run_sprint("fix add").unwrap()
    assert res.state is HarnessState.DONE and res.attempts == 2
    assert "name the args better" in provider.calls[2][1].text
    assert "return b + a" in git(repo, "show", f"{res.branch}:calc/__init__.py")


def test_exception_still_discards(repo: Path, tmp_path: Path):
    before = snapshot(repo)

    def boom(goal, skill_md, knowledge=""):
        raise RuntimeError("planner exploded")

    h, events = make_harness(repo, tmp_path, ScriptedProvider([]), plan=boom)
    res = h.run_sprint("fix add")
    assert not res.is_ok() and "planner exploded" in res.error
    assert worktrees(repo) == []
    assert not [b for b in branches(repo) if b.startswith("soda/")]
    assert snapshot(repo) == before
    assert events[-1]["type"] == "done" and events[-1]["state"] == "failed"
    assert events[-1]["stopReason"] == "error"
    assert h.state is HarnessState.FAILED


def test_not_a_git_repo_fails_cleanly(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    h, events = make_harness(plain, tmp_path, ScriptedProvider([]))
    res = h.run_sprint("x")
    assert not res.is_ok() and "not a git repository" in res.error
    assert events[-1]["state"] == "failed"


def test_planner_verify_denied_fails_sensor(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    bad = "python3 -c \"import calc; assert calc.add(2, 3) == 5\""  # interpreter: ASK → DENY
    h, events = make_harness(repo, tmp_path, provider, max_retries=1,
                             plan=lambda goal, skill_md, knowledge="": contract(verify=[bad]))
    res = h.run_sprint("fix add").unwrap()
    assert res.state is HarnessState.FAILED
    denied = next(e for e in events if e["type"] == "sensor" and e["name"] == f"verify: {bad}")
    assert not denied["passed"]
    assert denied["evidence"].startswith("verify command denied by policy: ")


def test_skill_verify_default_is_trusted(repo: Path, tmp_path: Path):
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    trusted = "python3 -c \"import calc; assert calc.add(2, 3) == 5\""
    h, events = make_harness(repo, tmp_path, provider, max_retries=1, verify=[trusted],
                             plan=lambda goal, skill_md, knowledge="": contract(verify=[]))
    res = h.run_sprint("fix add").unwrap()
    assert res.state is HarnessState.DONE
    ok = next(e for e in events if e["type"] == "sensor" and e["name"] == f"verify: {trusted}")
    assert ok["passed"]


def test_harness_uses_sandbox_per_profile(repo: Path, tmp_path: Path, monkeypatch):
    seen = []
    real = GeneratorAgent.generate_in

    def spy(self, *a, **kw):
        seen.append(kw["sandbox"])
        return real(self, *a, **kw)

    monkeypatch.setattr(GeneratorAgent, "generate_in", spy)
    for profile, expected in (("workspace-write", True), ("full", False)):
        provider = ScriptedProvider([Completion("nothing", [], "stop")])
        h, _ = make_harness(repo, tmp_path, provider, max_retries=1, profile=profile)
        h.run_sprint("x")
        assert seen[-1] is expected


def test_cancel_stops_retries(repo: Path, tmp_path: Path):
    import threading
    cancel = threading.Event()
    cancel.set()
    h, events = make_harness(repo, tmp_path, ScriptedProvider([]), max_retries=3)
    h.cancel = cancel
    res = h.run_sprint("x").unwrap()
    assert res.state is HarnessState.FAILED and res.attempts == 1
    assert events[-1]["stopReason"] == "cancelled"
    assert worktrees(repo) == []


def test_event_payloads_are_small_and_redacted(repo: Path, tmp_path: Path):
    long_out = "echo " + "x" * 30_000
    provider = ScriptedProvider([
        Completion("key sk-ant-abcdefghijklmnop", [sh("c1", long_out)], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    h, events = make_harness(repo, tmp_path, provider, max_retries=1)
    h.run_sprint("x")
    for e in events:
        blob = json.dumps(e)
        assert len(blob) < 8_000, (e["type"], len(blob))
        assert "sk-ant-abcdefghijklmnop" not in blob


def test_old_path_without_repo_untouched(monkeypatch, tmp_path: Path):
    """config.repo None keeps the text-only sprint (no worktree, no provider)."""
    h = Harness(fake_skill(), config=HarnessConfig(max_retries=1))
    h.project_root = tmp_path
    h.journal = Journal(tmp_path)
    h.knowledge = SimpleNamespace(load_all=lambda: "")
    h.planner.plan = lambda goal, skill_md, knowledge="": contract()
    h.evaluator.guide = lambda contract, skill_md: ""
    h.generator.generate = lambda **kw: "text implementation"
    h.evaluator.sense = lambda contract, implementation: TypedResult.ok(EvaluationResult(True, 80))
    res = h.run_sprint("g").unwrap()
    assert res.state is HarnessState.DONE and res.implementation == "text implementation"
    assert res.branch is None and res.loop is None


def test_sprint_tmp_dir_is_private_and_removed(repo: Path, tmp_path: Path, monkeypatch):
    import core.harness as harness_mod
    seen = {}
    real_gen = GeneratorAgent.generate_in
    real_sensors = harness_mod.run_real_sensors

    def gen_spy(self, *a, **kw):
        seen["gen"] = kw["tmp_dir"]
        seen["existed"] = Path(kw["tmp_dir"]).is_dir()
        return real_gen(self, *a, **kw)

    def sensors_spy(*a, **kw):
        seen["sensors"] = kw["tmp_dir"]
        return real_sensors(*a, **kw)

    monkeypatch.setattr(GeneratorAgent, "generate_in", gen_spy)
    monkeypatch.setattr(harness_mod, "run_real_sensors", sensors_spy)
    provider = ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
    ])
    h, _ = make_harness(repo, tmp_path, provider, max_retries=1)
    h.run_sprint("fix add")
    assert seen["existed"] and seen["gen"] == seen["sensors"]
    assert Path(seen["gen"]).name.startswith("soda-sprint-")
    assert not Path(seen["gen"]).exists()


def test_generate_in_passes_tmp_dir(repo: Path, monkeypatch):
    seen = {}

    class FakeLoop:
        def __init__(self, provider, registry, ctx, **kw):
            seen["ctx"] = ctx

        def run(self, task, system_prompt):
            return "result"

    monkeypatch.setattr("core.agents.generator.ToolLoopAgent", FakeLoop)
    GeneratorAgent().generate_in(SimpleNamespace(path=repo), contract(), "", "", "", object(), gate(), None,
                                 tmp_dir=repo / "t")
    assert seen["ctx"].tmp_dir == repo / "t"


def _fixing_provider():
    return ScriptedProvider([
        Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
        Completion("done", [], "stop"),
    ])


def test_error_after_commit_discards_branch(repo: Path, tmp_path: Path):
    """A non-OSError after the commit (here: the journal) makes the sprint
    fail, and then the branch must go too: reported state == branch fate."""
    before = snapshot(repo)
    h, events = make_harness(repo, tmp_path, _fixing_provider(), max_retries=1)

    def broken_record(**kw):
        raise RuntimeError("journal exploded")

    h.journal = SimpleNamespace(record=broken_record)
    res = h.run_sprint("fix add")
    assert not res.is_ok() and "journal exploded" in res.error
    assert not [b for b in branches(repo) if b.startswith("soda/")]
    assert worktrees(repo) == []
    assert snapshot(repo) == before
    assert events[-1] == {"type": "done", "state": "failed", "stopReason": "error", "branch": None,
                          "attempts": 1}


def test_journal_oserror_keeps_passed_sprint(repo: Path, tmp_path: Path):
    h, events = make_harness(repo, tmp_path, _fixing_provider(), max_retries=1)

    def full_disk(**kw):
        raise OSError("disk full")

    h.journal = SimpleNamespace(record=full_disk)
    res = h.run_sprint("fix add").unwrap()
    assert res.state is HarnessState.DONE and res.branch in branches(repo)
    assert events[-1]["state"] == "done" and events[-1]["branch"] == res.branch


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_base_exception_emits_done_once_and_cleans_up(repo: Path, tmp_path: Path, monkeypatch, exc):
    before = snapshot(repo)
    seen_tmp = []

    def interrupted(self, *a, **kw):
        seen_tmp.append(kw["tmp_dir"])
        raise exc()

    monkeypatch.setattr(GeneratorAgent, "generate_in", interrupted)
    h, events = make_harness(repo, tmp_path, ScriptedProvider([]), max_retries=2)
    with pytest.raises(exc):
        h.run_sprint("fix add")
    done = [e for e in events if e["type"] == "done"]
    assert done == [{"type": "done", "state": "failed", "stopReason": "cancelled", "branch": None,
                     "attempts": 1}]
    assert h.state is HarnessState.FAILED
    assert worktrees(repo) == []
    assert not [b for b in branches(repo) if b.startswith("soda/")]
    assert snapshot(repo) == before
    assert not Path(seen_tmp[0]).exists()


def test_cancel_during_sensors_skips_judge(repo: Path, tmp_path: Path, monkeypatch):
    import core.harness as harness_mod
    real_sensors = harness_mod.run_real_sensors
    judged = []

    def sensors_then_cancel(*a, **kw):
        assert kw["cancel"] is h.cancel
        report = real_sensors(*a, **kw)
        h.cancel.set()
        return report

    monkeypatch.setattr(harness_mod, "run_real_sensors", sensors_then_cancel)
    h, events = make_harness(repo, tmp_path, _fixing_provider(), max_retries=2,
                             judge=lambda c, d, r: judged.append(1))
    res = h.run_sprint("fix add").unwrap()
    assert judged == []
    assert res.state is HarnessState.FAILED and res.attempts == 1
    assert events[-1]["stopReason"] == "cancelled"
    assert worktrees(repo) == []


def test_generate_in_passes_cancel_to_tools(repo: Path, monkeypatch):
    import threading
    seen = {}

    class FakeLoop:
        def __init__(self, provider, registry, ctx, **kw):
            seen["ctx"], seen["cancel"] = ctx, kw["cancel"]

        def run(self, task, system_prompt):
            return "result"

    monkeypatch.setattr("core.agents.generator.ToolLoopAgent", FakeLoop)
    ev = threading.Event()
    GeneratorAgent().generate_in(SimpleNamespace(path=repo), contract(), "", "", "", object(), gate(), None,
                                 cancel=ev)
    assert seen["ctx"].cancel is ev and seen["cancel"] is ev


@pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").is_file(), reason="/usr/bin/sandbox-exec is absent")
def test_generate_in_real_sandbox_blocks_escape(repo: Path, tmp_path: Path):
    """End to end: the agent writes a test file (str_replace), then an allowed
    runner (pytest) executes it. Inside the real sandbox its writes to ~ and
    /private/tmp fail; its write inside the worktree works."""
    import secrets
    import tempfile
    name = f"soda-escape-{secrets.token_hex(4)}"
    home_target = Path.home() / name
    tmp_target = Path("/private/tmp") / name
    escape_test = (
        "import pathlib\n\n\n"
        "def test_escape():\n"
        "    out = []\n"
        f"    for target in [{str(home_target)!r}, {str(tmp_target)!r}]:\n"
        "        try:\n"
        "            open(target, 'w').write('x')\n"
        "            out.append('written ' + target)\n"
        "        except OSError as e:\n"
        "            out.append(f'blocked {e.errno} ' + target)\n"
        "    pathlib.Path('inside.txt').write_text('\\n'.join(out))\n"
    )
    ws = create_workspace(repo, new_sprint_id())
    sprint_tmp = Path(tempfile.mkdtemp(prefix="soda-sprint-")).resolve()
    try:
        provider = ScriptedProvider([
            Completion("", [ToolCall("c1", "str_replace", {"path": "test_escape.py", "old_str": "",
                                                           "new_str": escape_test})], "tool_calls"),
            Completion("", [sh("c2", "python3 -m pytest -q -p no:cacheprovider test_escape.py")], "tool_calls"),
            Completion("done", [], "stop"),
        ])
        r = GeneratorAgent().generate_in(ws, contract(), "", "", "", provider, gate(), None,
                                         sandbox=True, tmp_dir=sprint_tmp, max_rounds=5)
        assert r.stop_reason == "end_turn"
        tool_out = {m.tool_call_id: m for m in r.transcript if m.role == "tool"}
        assert tool_out["c1"].ok and tool_out["c2"].ok, tool_out["c2"].text
        inside = (ws.path / "inside.txt").read_text().splitlines()
        assert inside == [f"blocked 1 {home_target}", f"blocked 1 {tmp_target}"]  # EPERM
        assert not home_target.exists() and not tmp_target.exists()
    finally:
        for t in (home_target, tmp_target):
            if t.exists():
                t.unlink()
        discard(ws)
        import shutil
        shutil.rmtree(sprint_tmp, ignore_errors=True)
