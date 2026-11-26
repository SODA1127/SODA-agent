"""Workflow schema, executor (shell / notify / sprint steps) and CLI."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

import cli
import core.workflow.executor as executor_mod
from core.agents.result import TypedResult
from core.harness import HarnessState, SprintResult
from core.tools.permission import PermissionGate
from core.workflow.executor import WorkflowExecutor, read_env_file
from core.workflow.schema import Workflow, list_workflows, load_workflow

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TOKEN = "123456:SECRET-token-value-abc"


def wf(*steps: dict, wid: str = "test-flow") -> Workflow:
    return Workflow(**{"id": wid, "steps": list(steps)})


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "root"
    r.mkdir()
    return r.resolve()


def make_executor(root: Path, tmp_path: Path, **kw) -> WorkflowExecutor:
    kw.setdefault("gate", PermissionGate("full", overrides_path=None, audit_path=None))
    kw.setdefault("env_file", root / "jobs" / ".env")
    return WorkflowExecutor(repo_root=root, log_dir=tmp_path / "logs", **kw)


def log_rows(run) -> list[dict]:
    return [json.loads(line) for line in Path(run.log_path).read_text().splitlines()]


class FakeResponse:
    def __init__(self, status_code: int = 200, body: dict | None = None):
        self.status_code = status_code
        self._body = body if body is not None else {"ok": True}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakePost:
    def __init__(self, *responses):
        self.responses = list(responses) or [FakeResponse()]
        self.calls: list[dict] = []

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def write_env(root: Path, **values: str) -> Path:
    p = root / "jobs" / ".env"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return p


# ── schema ───────────────────────────────────────────────────────────────

def test_schema_step_kinds():
    w = wf({"id": "a", "shell": {"command": "echo hi"}},
           {"id": "b", "if": "steps.a.status == 'done'", "notify": {"text": "{{ steps.a.summary }}"}},
           {"id": "c", "sprint": {"skill": "general", "goal": "x"}})
    assert [s.kind for s in w.steps] == ["shell", "notify", "sprint"]
    assert w.steps[1].if_ == "steps.a.status == 'done'"
    assert w.steps[0].shell.timeout_s == 600 and w.steps[2].sprint.repo == "."


@pytest.mark.parametrize("steps", [
    [{"id": "a"}],  # no kind
    [{"id": "a", "shell": {"command": "x"}, "notify": {"text": "y"}}],  # two kinds
    [{"id": "a", "shell": {"command": "x"}}, {"id": "a", "shell": {"command": "y"}}],  # dup id
    [{"id": "a", "if": "steps.a.status ==", "shell": {"command": "x"}}],  # bad if
    [{"id": "a", "if": "steps.b.status == 'done'", "shell": {"command": "x"}},
     {"id": "b", "shell": {"command": "y"}}],  # refers to a later step
    [{"id": "a", "notify": {"text": "{{ steps.zz.summary }}"}}],  # unknown step in template
    [{"id": "a", "notify": {"text": "hi", "channel": "slack"}}],
    [{"id": "a", "shell": {"command": "x", "env_file": "../secrets"}}],
    [{"id": "a", "shell": {"command": "x", "env_file": "/etc/passwd"}}],
    [{"id": "a", "shell": {"command": "x", "timeout_s": 999999}}],
    [{"id": "a", "shell": {"command": "x", "cwd": "/"}}],  # unknown key
    [{"id": "Bad Id", "shell": {"command": "x"}}],
    [],
])
def test_schema_rejects(steps):
    with pytest.raises(ValidationError):
        Workflow(id="w", steps=steps)


def test_load_workflow_id_must_match_file(tmp_path: Path):
    d = tmp_path / "workflows"
    d.mkdir()
    (d / "good.yaml").write_text(yaml.safe_dump({"id": "good", "steps": [{"id": "a", "shell": {"command": "true"}}]}))
    (d / "bad.yaml").write_text(yaml.safe_dump({"id": "other", "steps": [{"id": "a", "shell": {"command": "true"}}]}))
    (d / "broken.yaml").write_text("id: [\n")
    assert load_workflow(d / "good.yaml").id == "good"
    with pytest.raises(ValueError, match="file name"):
        load_workflow(d / "bad.yaml")
    found = dict(list_workflows(d))
    assert isinstance(found["good"], Workflow)
    assert isinstance(found["bad"], str) and isinstance(found["broken"], str)


def test_read_env_file(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text("# comment\nA=1\nexport B = two words \nC='quoted'\nD=\"dq\"\nbad line\n=x\nE=\n")
    assert read_env_file(p) == {"A": "1", "B": "two words", "C": "quoted", "D": "dq", "E": ""}
    assert read_env_file(tmp_path / "missing") == {}


# ── shell steps ──────────────────────────────────────────────────────────

def test_shell_step_runs_in_repo_root(root: Path, tmp_path: Path):
    run = make_executor(root, tmp_path).run(wf({"id": "a", "shell": {"command": "pwd; echo hello"}}))
    assert run.status == "done"
    a = run.steps["a"]
    assert a.status == "done" and "hello" in a.output and str(root) in a.output
    rows = log_rows(run)
    assert [r["event"] for r in rows] == ["start", "step", "end"]
    assert rows[1]["step"] == "a" and rows[1]["status"] == "done" and rows[-1]["status"] == "done"
    assert Path(run.log_path).parent == tmp_path / "logs"
    assert Path(run.log_path).name == f"{run.run_id}.jsonl" and run.run_id.startswith("test-flow-")


def test_shell_step_is_not_sandboxed(root: Path, tmp_path: Path):
    """Workflow shell steps are human-written jobs that need the network and
    their own files: no sandbox-exec. Writing outside the repo root works."""
    outside = tmp_path / "outside.txt"
    run = make_executor(root, tmp_path).run(wf({"id": "a", "shell": {"command": f"touch '{outside}'"}}))
    assert run.status == "done" and outside.exists()


def test_failure_skips_later_steps_without_if(root: Path, tmp_path: Path):
    run = make_executor(root, tmp_path).run(wf(
        {"id": "a", "shell": {"command": "echo boom; exit 3"}},
        {"id": "b", "shell": {"command": "echo never"}},
        {"id": "c", "if": "steps.a.status == 'failed'", "shell": {"command": "echo cleanup"}},
        {"id": "d", "if": "steps.a.status == 'done'", "shell": {"command": "echo no"}},
    ))
    assert run.status == "failed"
    assert {k: v.status for k, v in run.steps.items()} == {
        "a": "failed", "b": "skipped", "c": "done", "d": "skipped"}
    assert "exit_code: 3" in run.steps["a"].summary
    assert "cleanup" in run.steps["c"].output


def test_shell_step_denied_by_gate(root: Path, tmp_path: Path):
    run = make_executor(root, tmp_path).run(wf({"id": "a", "shell": {"command": "sudo ls"}}))
    assert run.steps["a"].status == "failed"
    assert "permission denied" in run.steps["a"].summary


def test_shell_step_uses_full_unattended_gate_by_default(root: Path, tmp_path: Path):
    ex = WorkflowExecutor(repo_root=root, log_dir=tmp_path / "logs")
    assert ex.gate.profile == "full" and ex.gate.interactive is False


def test_env_file_reaches_command_and_is_redacted(root: Path, tmp_path: Path, monkeypatch):
    write_env(root, SODA_WF_SECRET="s3cr3t-value-xyz", TELEGRAM_BOT_TOKEN=TOKEN)
    monkeypatch.delenv("SODA_WF_SECRET", raising=False)
    run = make_executor(root, tmp_path).run(wf(
        {"id": "a", "shell": {"command": "test \"$SODA_WF_SECRET\" = s3cr3t-value-xyz && echo $SODA_WF_SECRET",
                              "env_file": "jobs/.env"}}))
    assert run.status == "done"
    assert "s3cr3t-value-xyz" not in run.steps["a"].output
    log = Path(run.log_path).read_text()
    assert "s3cr3t-value-xyz" not in log and TOKEN not in log


def test_env_file_not_used_without_env_file_key(root: Path, tmp_path: Path, monkeypatch):
    write_env(root, SODA_WF_SECRET="s3cr3t-value-xyz")
    monkeypatch.delenv("SODA_WF_SECRET", raising=False)
    run = make_executor(root, tmp_path).run(wf({"id": "a", "shell": {"command": "test -z \"$SODA_WF_SECRET\""}}))
    assert run.status == "done"


def test_shell_timeout_up_to_workflow_cap(root: Path, tmp_path: Path, monkeypatch):
    seen = {}
    real = executor_mod.ShellTool

    class Spy(real):
        def _run(self, args, ctx):
            seen["max"], seen["t"], seen["sandbox"] = self.max_timeout_s, args["timeout_s"], ctx.sandbox
            return super()._run(args, ctx)

    monkeypatch.setattr(executor_mod, "ShellTool", Spy)
    make_executor(root, tmp_path).run(wf({"id": "a", "shell": {"command": "true", "timeout_s": 7200}}))
    assert seen == {"max": executor_mod.WORKFLOW_MAX_TIMEOUT_S, "t": 7200, "sandbox": False}


def test_shell_command_is_not_templated(root: Path, tmp_path: Path):
    """Step output never becomes shell code."""
    run = make_executor(root, tmp_path).run(wf(
        {"id": "a", "shell": {"command": "echo '$(touch pwned)'"}},
        {"id": "b", "shell": {"command": "echo '{{ steps.a.output }}'"}}))
    assert "{{ steps.a.output }}" in run.steps["b"].output
    assert not (root / "pwned").exists()


def test_runtime_if_type_error_fails_step(root: Path, tmp_path: Path):
    run = make_executor(root, tmp_path).run(wf(
        {"id": "a", "shell": {"command": "true"}},
        {"id": "b", "if": "steps.a.status < 3", "shell": {"command": "true"}}))
    assert run.steps["b"].status == "failed" and "if:" in run.steps["b"].summary


# ── notify ───────────────────────────────────────────────────────────────

def test_notify_posts_to_telegram(root: Path, tmp_path: Path, monkeypatch, caplog):
    write_env(root, TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    post = FakePost()
    monkeypatch.setattr("requests.post", post)
    caplog.set_level("DEBUG")
    run = make_executor(root, tmp_path).run(wf(
        {"id": "a", "shell": {"command": "echo built 3 files"}},
        {"id": "n", "if": "steps.a.status == 'done'",
         "notify": {"text": "Result: {{ steps.a.summary }} ({{ workflow.id }})"}}))
    assert run.status == "done" and run.steps["n"].status == "done"
    call = post.calls[0]
    assert call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert call["json"]["chat_id"] == "42"
    assert call["json"]["text"].startswith("Result: ") and "built 3 files" in call["json"]["text"]
    assert "test-flow" in call["json"]["text"]
    assert call["timeout"] > 0
    everything = Path(run.log_path).read_text() + caplog.text + json.dumps(
        {k: v.to_dict() for k, v in run.steps.items()})
    assert TOKEN not in everything


def test_notify_env_var_wins_over_file(root: Path, tmp_path: Path, monkeypatch):
    write_env(root, TELEGRAM_BOT_TOKEN="file-token-1234567", TELEGRAM_CHAT_ID="1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "9")
    post = FakePost()
    monkeypatch.setattr("requests.post", post)
    make_executor(root, tmp_path).run(wf({"id": "n", "notify": {"text": "hi"}}))
    assert TOKEN in post.calls[0]["url"] and post.calls[0]["json"]["chat_id"] == "9"


def test_notify_without_token_fails_without_posting(root: Path, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    post = FakePost()
    monkeypatch.setattr("requests.post", post)
    run = make_executor(root, tmp_path).run(wf({"id": "n", "notify": {"text": "hi"}}))
    assert run.steps["n"].status == "failed" and "TELEGRAM_BOT_TOKEN" in run.steps["n"].summary
    assert post.calls == []


@pytest.mark.parametrize("response", [
    FakeResponse(401, {"ok": False, "description": "Unauthorized"}),
    ConnectionError(f"Max retries exceeded with url: /bot{TOKEN}/sendMessage"),
])
def test_notify_errors_never_show_the_token(root: Path, tmp_path: Path, monkeypatch, response):
    write_env(root, TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setattr("requests.post", FakePost(response))
    run = make_executor(root, tmp_path).run(wf({"id": "n", "notify": {"text": "hi"}}))
    assert run.steps["n"].status == "failed"
    assert TOKEN not in json.dumps(run.steps["n"].to_dict())
    assert TOKEN not in Path(run.log_path).read_text()


def test_notify_text_cut_to_telegram_limit(root: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    post = FakePost()
    monkeypatch.setattr("requests.post", post)
    make_executor(root, tmp_path).run(wf({"id": "n", "notify": {"text": "x" * 10_000}}))
    assert len(post.calls[0]["json"]["text"]) <= 4096


# ── sprint ───────────────────────────────────────────────────────────────

def test_sprint_step(root: Path, tmp_path: Path):
    seen = {}

    class FakeHarness:
        def __init__(self, skill, config):
            seen["skill"], seen["config"] = skill, config

        def run_sprint(self, goal):
            seen["goal"] = goal
            return TypedResult.ok(SprintResult(goal=goal, state=HarnessState.DONE, attempts=1,
                                               branch="soda/x", diff_stat=" 1 file changed, 2 insertions(+)",
                                               implementation="fixed it"))

    skill = SimpleNamespace(name="general", config={"profile": "workspace-write"})
    ex = make_executor(root, tmp_path, harness_factory=FakeHarness,
                       skill_lookup=lambda name: skill if name == "general" else None)
    run = ex.run(wf(
        {"id": "a", "shell": {"command": "echo add tests"}},
        {"id": "s", "sprint": {"skill": "general", "goal": "Do: {{ steps.a.summary }}", "repo": "sub",
                               "max_rounds": 5}},
        {"id": "x", "sprint": {"skill": "nope", "goal": "y"}, "if": "true"}))
    assert run.steps["s"].status == "done"
    assert "soda/x" in run.steps["s"].summary and run.steps["s"].output == "fixed it"
    assert seen["goal"] == "Do: exit_code: 0 — add tests"
    cfg = seen["config"]
    assert cfg.repo == str(root / "sub") and cfg.interactive is False and cfg.max_rounds == 5
    assert cfg.profile == "workspace-write"
    assert run.steps["x"].status == "failed" and "nope" in run.steps["x"].summary


def test_sprint_step_failure(root: Path, tmp_path: Path):
    class FailingHarness:
        def __init__(self, skill, config):
            pass

        def run_sprint(self, goal):
            return TypedResult.fail("not a git repository: /x")

    ex = make_executor(root, tmp_path, harness_factory=FailingHarness,
                       skill_lookup=lambda name: SimpleNamespace(name=name, config={}))
    run = ex.run(wf({"id": "s", "sprint": {"skill": "general", "goal": "g"}}))
    assert run.status == "failed" and "not a git repository" in run.steps["s"].summary


def test_step_exception_is_a_failed_step(root: Path, tmp_path: Path):
    def boom(name):
        raise RuntimeError("lookup exploded")

    run = make_executor(root, tmp_path, skill_lookup=boom).run(
        wf({"id": "s", "sprint": {"skill": "general", "goal": "g"}}))
    assert run.steps["s"].status == "failed" and "lookup exploded" in run.steps["s"].summary
    assert log_rows(run)[-1]["event"] == "end"


# ── the real workflows/ ──────────────────────────────────────────────────

def test_real_workflows_mirror_the_four_jobs():
    jobs = yaml.safe_load((PROJECT_ROOT / "jobs" / "config.yaml").read_text())["jobs"]
    found = dict(list_workflows(PROJECT_ROOT / "workflows"))
    assert all(isinstance(w, Workflow) for w in found.values()), found
    assert set(found) == {j["id"] for j in jobs}
    for job in jobs:
        w = found[job["id"]]
        assert len(w.steps) == 1 and w.steps[0].kind == "shell"
        assert f"jobs/{job['script']}" in w.steps[0].shell.command
        assert (PROJECT_ROOT / "jobs" / job["script"]).exists()
        assert w.schedule == job["schedule"]


# ── cli ──────────────────────────────────────────────────────────────────

def test_cli_workflow_list(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "list"])
    cli.main()
    out = capsys.readouterr().out
    for wid in ("compose-blog-tue", "compose-blog-thu", "daily-agent-improvement", "daily-economy-briefing"):
        assert wid in out


def test_cli_workflow_run(tmp_path: Path, monkeypatch, capsys):
    d = tmp_path / "workflows"
    d.mkdir()
    (d / "hello.yaml").write_text(yaml.safe_dump({"id": "hello", "steps": [
        {"id": "a", "shell": {"command": "echo hi"}}]}))
    (d / "sad.yaml").write_text(yaml.safe_dump({"id": "sad", "steps": [
        {"id": "a", "shell": {"command": "exit 1"}}]}))
    monkeypatch.setattr(executor_mod, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "run", "hello", "--dir", str(d)])
    cli.main()
    out = capsys.readouterr().out
    assert "done" in out and "a" in out and str(tmp_path / "logs") in out
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "run", "sad", "--dir", str(d)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "run", "missing", "--dir", str(d)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1


@pytest.mark.parametrize("wid", ["../evil", "a/b", "/tmp/evil", ".hidden", "_x", "x" * 65, "a b", "a\nb"])
def test_cli_workflow_run_rejects_bad_ids(tmp_path: Path, monkeypatch, capsys, wid: str):
    d = tmp_path / "workflows"
    d.mkdir()
    marker = tmp_path / "ran"
    (tmp_path / "evil.yaml").write_text(yaml.safe_dump({"id": "evil", "steps": [
        {"id": "a", "shell": {"command": f"touch {marker}"}}]}))
    monkeypatch.setattr(executor_mod, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "run", wid, "--dir", str(d)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    assert not marker.exists()
    assert "invalid workflow id" in capsys.readouterr().out


def test_cli_workflow_run_rejects_a_link_out_of_the_dir(tmp_path: Path, monkeypatch, capsys):
    d = tmp_path / "workflows"
    d.mkdir()
    marker = tmp_path / "ran"
    (tmp_path / "evil.yaml").write_text(yaml.safe_dump({"id": "evil", "steps": [
        {"id": "a", "shell": {"command": f"touch {marker}"}}]}))
    (d / "evil.yaml").symlink_to(tmp_path / "evil.yaml")
    monkeypatch.setattr(executor_mod, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(sys, "argv", ["cli.py", "workflow", "run", "evil", "--dir", str(d)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    assert not marker.exists()
    assert "outside" in capsys.readouterr().out


def test_real_workflow_commands_pass_the_full_gate():
    from core.llm.types import ToolCall
    from core.tools.permission import Decision
    from core.tools.shell import ShellTool
    gate = PermissionGate("full", audit_path=None)  # with the real config/permissions.yaml
    for wid, w in list_workflows(PROJECT_ROOT / "workflows"):
        call = ToolCall("x", "shell", {"command": w.steps[0].shell.command})
        assert gate.evaluate(call, ShellTool())[0] is Decision.ALLOW, wid
