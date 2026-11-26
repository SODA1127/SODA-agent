"""The harness applies the skill manifest: profile ceiling, tools, sandbox_writes."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import cli
from core.agents.generator import GeneratorAgent
from core.config import HarnessConfig
from core.harness import Harness, HarnessState
from core.journal import Journal
from core.llm.types import Completion
from core.agents.evaluator import EvaluationResult
from core.agents.result import TypedResult
from tests.fakes import ScriptedProvider
from tests.test_harness_loop import contract, edit, repo  # noqa: F401 — fixture

import core.harness as harness_mod


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def manifest_harness(repo: Path, tmp_path: Path, provider, config: dict, *, gate=None, **cfg):
    skill = SimpleNamespace(name="fake", skill_md="# fake\n", path="skills/fake", config=config)
    h = Harness(skill, config=HarnessConfig(repo=str(repo), max_retries=1, **cfg), provider=provider, gate=gate)
    h.project_root = tmp_path
    h.journal = Journal(tmp_path)
    h.knowledge = SimpleNamespace(load_all=lambda: "")
    h.planner.plan = lambda goal, skill_md, knowledge="": contract(verify=[])
    h.evaluator.guide = lambda contract, skill_md: ""
    h.evaluator.judge = lambda c, d, r: TypedResult.ok(EvaluationResult(True, 90, [], "ok"))
    return h


def spy_generate(monkeypatch) -> dict:
    seen: dict = {}
    real = GeneratorAgent.generate_in

    def spy(self, *a, **kw):
        seen.update(kw)
        seen["gate"] = a[6]
        return real(self, *a, **kw)

    monkeypatch.setattr(GeneratorAgent, "generate_in", spy)
    return seen


def test_sandbox_writes_reach_tools_and_sensors(repo: Path, tmp_path: Path, home: Path, monkeypatch):
    seen = spy_generate(monkeypatch)
    sensors = {}
    real_sensors = harness_mod.run_real_sensors

    def sensors_spy(*a, **kw):
        sensors.update(kw)
        return real_sensors(*a, **kw)

    monkeypatch.setattr(harness_mod, "run_real_sensors", sensors_spy)
    provider = ScriptedProvider([Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
                                 Completion("done", [], "stop")])
    (home / ".gradle" / "caches").mkdir(parents=True)
    h = manifest_harness(repo, tmp_path, provider, {"sandbox_writes": ["~/.gradle/caches", "~/.konan/cache"]})
    assert h.run_sprint("fix").unwrap().state is HarnessState.DONE
    want = (home / ".gradle" / "caches", home / ".konan" / "cache")
    assert seen["sandbox_writes"] == want
    assert sensors["extra_writes"] == want
    # an existing cache is a sandbox root; a missing one is skipped
    paths = seen["sandbox_roots"].paths
    assert str((home / ".gradle" / "caches").resolve()) in paths
    assert not any(p.endswith("/.konan/cache") for p in paths)


def test_sandbox_roots_are_resolved_once_per_sprint(repo: Path, tmp_path: Path, monkeypatch):
    from core.tools.sandbox import SandboxRoots

    seen = spy_generate(monkeypatch)
    sensors = {}
    real_sensors = harness_mod.run_real_sensors

    def sensors_spy(*a, **kw):
        sensors.update(kw)
        return real_sensors(*a, **kw)

    monkeypatch.setattr(harness_mod, "run_real_sensors", sensors_spy)
    provider = ScriptedProvider([Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
                                 Completion("done", [], "stop")])
    h = manifest_harness(repo, tmp_path, provider, {})
    assert h.run_sprint("fix").unwrap().state is HarnessState.DONE
    roots = seen["sandbox_roots"]
    assert isinstance(roots, SandboxRoots)
    assert sensors["sandbox_roots"] is roots  # the same object: never resolved again
    assert roots.paths[1] == str(sensors["tmp_dir"])
    assert ".soda-worktrees" in roots.paths[0]


def test_bad_sandbox_writes_fail_the_sprint(repo: Path, tmp_path: Path, home: Path):
    h = manifest_harness(repo, tmp_path, ScriptedProvider([]), {"sandbox_writes": ["~/.ssh"]})
    res = h.run_sprint("x")
    assert not res.is_ok() and ".ssh" in res.error


def test_generate_in_sets_extra_writes(repo: Path, monkeypatch):
    seen = {}

    class FakeLoop:
        def __init__(self, provider, registry, ctx, **kw):
            seen["ctx"], seen["registry"] = ctx, registry

        def run(self, task, system_prompt):
            return "r"

    monkeypatch.setattr("core.agents.generator.ToolLoopAgent", FakeLoop)
    GeneratorAgent().generate_in(SimpleNamespace(path=repo), contract(), "", "", "", object(), None, None,
                                 sandbox_writes=(repo / "cache",))
    assert seen["ctx"].sandbox_extra_writes == (repo / "cache",)


def test_tools_subset_from_manifest(repo: Path, tmp_path: Path, monkeypatch):
    seen = spy_generate(monkeypatch)
    h = manifest_harness(repo, tmp_path, ScriptedProvider([Completion("nothing", [], "stop")]),
                         {"tools": ["read_file", "rg", "str_replace"]})
    h.run_sprint("x")
    assert seen["registry"].names() == ["read_file", "rg", "str_replace"]


def test_skill_profile_is_a_ceiling(repo: Path, tmp_path: Path, monkeypatch):
    """A read-only skill runs read-only even if the config asks for more; the
    sandbox stays on and writing tools are dropped."""
    seen = spy_generate(monkeypatch)
    h = manifest_harness(repo, tmp_path, ScriptedProvider([Completion("report", [], "stop")]),
                         {"profile": "read-only", "output": "report"}, profile="full")
    h.run_sprint("x")
    assert seen["gate"].profile == "read-only"
    assert seen["sandbox"] is True
    assert set(seen["registry"].names()) == {"read_file", "rg", "tree", "todo"}


def test_config_can_narrow_skill_profile(repo: Path, tmp_path: Path, monkeypatch):
    seen = spy_generate(monkeypatch)
    h = manifest_harness(repo, tmp_path, ScriptedProvider([Completion("n", [], "stop")]),
                         {"profile": "full"}, profile="workspace-write")
    h.run_sprint("x")
    assert seen["gate"].profile == "workspace-write"


# ── cli: profile and backend come from the skill unless given ───────────

def parse(*argv: str):
    return cli.build_parser().parse_args(list(argv))


def test_cli_profile_defaults_to_skill():
    skill = SimpleNamespace(config={"profile": "read-only", "backend": "claude"})
    cfg = cli.config_from_args(parse("run", "--skill", "s", "--goal", "g", "--repo", "/r"), skill)
    assert cfg.profile == "read-only" and cfg.backend == "claude" and cfg.use_sandbox


def test_cli_profile_wider_than_skill_rejected():
    skill = SimpleNamespace(config={"profile": "read-only"})
    with pytest.raises(ValueError, match="read-only"):
        cli.config_from_args(parse("run", "--skill", "s", "--goal", "g", "--profile", "full"), skill)


def test_cli_no_sandbox_checked_against_effective_profile(monkeypatch, capsys):
    class SM:
        def discover_skills(self):
            pass

        def get_skill(self, name):
            return SimpleNamespace(name=name, config={"profile": "full"})

    monkeypatch.setattr(cli, "SkillManager", SM)
    called = []
    monkeypatch.setattr(cli, "Harness", lambda skill, config=None: called.append(config) or SimpleNamespace(
        run_sprint=lambda g: TypedResult.fail("stop")))
    monkeypatch.setattr(sys, "argv", ["cli.py", "run", "--skill", "x", "--goal", "g", "--repo", "/r",
                                      "--no-sandbox"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1  # the sprint "failed", but the option was accepted
    assert called[0].profile == "full" and called[0].sandbox is False


def test_mcp_servers_join_the_registry_and_close_at_sprint_end(repo: Path, tmp_path: Path, monkeypatch):
    from tests.protocols.test_mcp_client import fake, wait_dead

    seen = spy_generate(monkeypatch)
    starts = tmp_path / "starts.txt"
    provider = ScriptedProvider([Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
                                 Completion("done", [], "stop")])
    started = {}
    real_start = harness_mod.McpToolset.start

    def start_spy(self, *a, **kw):
        started["args"] = (a, kw)
        return real_start(self, *a, **kw)

    monkeypatch.setattr(harness_mod.McpToolset, "start", start_spy)
    h = manifest_harness(repo, tmp_path, provider, {"mcp_servers": [fake("f", "--start-count", str(starts))]},
                         profile="full")
    assert h.run_sprint("fix").unwrap().state is HarnessState.DONE
    assert "f__echo" in seen["registry"]
    assert started["args"] == ((), {})  # neutral cwd, not the worktree
    pid = int(starts.read_text().split()[0])
    assert wait_dead(pid)  # closed in finally
    # the model was offered the remote tool
    assert any(s["function"]["name"] == "f__echo" for s in provider.tools_seen[0])


def test_mcp_servers_are_not_started_for_read_only(repo: Path, tmp_path: Path, monkeypatch):
    from tests.protocols.test_mcp_client import fake

    seen = spy_generate(monkeypatch)
    starts = tmp_path / "starts.txt"
    provider = ScriptedProvider([Completion("report", [], "stop")])
    h = manifest_harness(repo, tmp_path, provider,
                         {"profile": "read-only", "mcp_servers": [fake("f", "--start-count", str(starts))]})
    h.evaluator.judge_report = lambda c, text, r: TypedResult.ok(EvaluationResult(True, 90, [], "ok"))
    h.run_sprint("look")
    assert "f__echo" not in seen["registry"]
    assert not starts.exists()


def test_mcp_servers_need_profile_full(repo: Path, tmp_path: Path, monkeypatch):
    """MCP servers run outside the sandbox: skill sprints start them only under full."""
    from tests.protocols.test_mcp_client import fake

    seen = spy_generate(monkeypatch)
    starts = tmp_path / "starts.txt"
    provider = ScriptedProvider([Completion("", [edit("c1", "return a - b", "return a + b")], "tool_calls"),
                                 Completion("done", [], "stop")])
    h = manifest_harness(repo, tmp_path, provider, {"mcp_servers": [fake("f", "--start-count", str(starts))]})
    h.run_sprint("fix")
    assert "f__echo" not in seen["registry"]
    assert not starts.exists()


def test_bad_mcp_servers_fail_the_sprint(repo: Path, tmp_path: Path):
    h = manifest_harness(repo, tmp_path, ScriptedProvider([]),
                         {"mcp_servers": [{"name": "a", "command": "x"}, {"name": "a", "command": "y"}]},
                         profile="full")
    res = h.run_sprint("x")
    assert not res.is_ok() and "duplicate MCP server" in res.error
