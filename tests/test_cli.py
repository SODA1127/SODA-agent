"""Tests for cli.py run options."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import cli
from core.agents.result import TypedResult
from core.harness import HarnessState, SprintResult


def parse(*argv: str):
    return cli.build_parser().parse_args(list(argv))


def test_run_defaults():
    a = parse("run", "--skill", "general", "--goal", "g")
    assert a.repo is None and a.profile is None and a.backend is None
    cfg = cli.config_from_args(a)  # no skill: workspace-write on lm_studio
    assert cfg.profile == "workspace-write" and cfg.backend == "lm_studio"
    assert a.model is None and a.max_rounds == 30 and a.interactive is False and a.no_sandbox is False


def test_run_all_options():
    a = parse("run", "--skill", "s", "--goal", "g", "--repo", "/r", "--profile", "full",
              "--backend", "claude", "--model", "m", "--max-rounds", "5", "--interactive", "--no-sandbox")
    cfg = cli.config_from_args(a)
    assert (cfg.repo, cfg.profile, cfg.backend, cfg.model, cfg.max_rounds, cfg.interactive, cfg.sandbox) == (
        "/r", "full", "claude", "m", 5, True, False)
    assert cfg.use_sandbox is False


def test_bad_profile_rejected():
    with pytest.raises(SystemExit):
        parse("run", "--skill", "s", "--goal", "g", "--profile", "root")


def test_no_sandbox_needs_full(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cli.py", "run", "--skill", "s", "--goal", "g", "--profile",
                                      "workspace-write", "--no-sandbox"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2
    assert "--no-sandbox" in capsys.readouterr().err


def test_sandbox_default_by_profile():
    assert cli.config_from_args(parse("run", "--skill", "s", "--goal", "g")).use_sandbox is True
    assert cli.config_from_args(parse("run", "--skill", "s", "--goal", "g", "--profile", "full")).sandbox is None


class FakeHarness:
    instances: list = []

    def __init__(self, skill, config=None, **kw):
        self.skill, self.config = skill, config
        FakeHarness.instances.append(self)

    def run_sprint(self, goal):
        loop = SimpleNamespace(stop_reason="end_turn", rounds=3, tool_calls=[1, 2], handoffs=0)
        return TypedResult.ok(SprintResult(goal=goal, state=HarnessState.DONE, attempts=1,
                                           branch="soda/20261126-1-abc", diff_stat=" a.py | 2 +-",
                                           loop=loop, implementation="fixed"))


@pytest.fixture
def fake_env(monkeypatch):
    FakeHarness.instances.clear()
    monkeypatch.setattr(cli, "Harness", FakeHarness)

    class SM:
        def discover_skills(self):
            pass

        def get_skill(self, name):
            return SimpleNamespace(name=name) if name == "general" else None

    monkeypatch.setattr(cli, "SkillManager", SM)


def test_run_repo_prints_branch_diff_stat_stop_reason(fake_env, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["cli.py", "run", "--skill", "general", "--goal", "fix",
                                      "--repo", str(tmp_path), "--interactive"])
    cli.main()
    out = capsys.readouterr().out
    assert "soda/20261126-1-abc" in out and "a.py | 2 +-" in out and "end_turn" in out
    cfg = FakeHarness.instances[0].config
    assert cfg.repo == str(tmp_path) and cfg.interactive is True


def test_run_repo_failure_exits_1(fake_env, monkeypatch, capsys, tmp_path):
    def failing(self, goal):
        return TypedResult.fail("not a git repository: /x")

    monkeypatch.setattr(FakeHarness, "run_sprint", failing)
    monkeypatch.setattr(sys, "argv", ["cli.py", "run", "--skill", "general", "--goal", "g", "--repo", str(tmp_path)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    assert "not a git repository" in capsys.readouterr().out


def test_run_without_repo_keeps_old_output(fake_env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cli.py", "run", "--skill", "general", "--goal", "g"])
    cli.main()
    out = capsys.readouterr().out
    assert "[IMPLEMENTATION]" in out
    assert FakeHarness.instances[0].config.repo is None
