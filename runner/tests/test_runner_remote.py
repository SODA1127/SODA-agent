"""Remote control rules (sodarun/remote.py, control.py, projects.py). No cmux, no network."""

import asyncio
import json
import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from sodarun.config import RunnerConfig
from sodarun.control import RemoteControl, parse_new_workspace_output, screen_needs_trust
from sodarun.projects import attach_sessions, candidate_dirs, commit_time_iso, parse_git_status, scan_projects
from sodarun.protocol import parse_hub_message
from sodarun.remote import (
    HOOK_TIMEOUT_SECONDS, PROJECT_NAME_RE, AuditLog, RemoteError, audit_record, check_session_name, check_text,
    launcher_script, message_argv, new_project_path, new_workspace_argv, prepare_launch, remote_disabled,
    remote_settings, resolve_in_roots, sweep_launches,
)

SID = "30e0516d-0000-4000-8000-000000000001"
NASTY = "$(touch /tmp/soda-pwned) `id` \"; rm -rf ~; echo '\n두 번째 줄 $HOME \\ --flag"


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "git"
    (r / "alpha").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    return r


# ---- paths --------------------------------------------------------------------

def test_path_inside_root_resolves_to_realpath(root):
    assert resolve_in_roots(str(root / "alpha"), [str(root)]) == Path(os.path.realpath(root / "alpha"))
    assert resolve_in_roots(str(root / "alpha" / "sub" / ".."), [str(root)]) == Path(os.path.realpath(root / "alpha"))


@pytest.mark.parametrize("make", [
    lambda r: str(r),                                 # the root itself
    lambda r: str(r / ".." / "outside"),              # dot-dot
    lambda r: str(r.parent / "outside"),              # sibling
    lambda r: "/etc",
    lambda r: "relative/path",
    lambda r: "",
    lambda r: str(r / "alpha") + "\x00",
    lambda r: 42,
    lambda r: str(r) + "-evil/alpha",                 # prefix trick: /git-evil is not /git
])
def test_path_outside_roots_is_refused(root, make):
    with pytest.raises(RemoteError):
        resolve_in_roots(make(root), [str(root)])


def test_symlink_escape_is_refused(root):
    (root / "escape").symlink_to(root.parent / "outside")
    with pytest.raises(RemoteError) as e:
        resolve_in_roots(str(root / "escape"), [str(root)])
    assert e.value.code == "outside_roots"
    # A link that stays inside is fine; a root that is itself a link is followed.
    (root / "inner").symlink_to(root / "alpha")
    assert resolve_in_roots(str(root / "inner"), [str(root)]).name == "alpha"
    link_root = root.parent / "linkroot"
    link_root.symlink_to(root)
    assert resolve_in_roots(str(link_root / "alpha"), [str(link_root)]).name == "alpha"


def test_tilde_roots_expand(monkeypatch, root):
    monkeypatch.setenv("HOME", str(root.parent))
    assert resolve_in_roots("~/git/alpha", ["~/git"]).name == "alpha"


# ---- names and text -------------------------------------------------------------

@pytest.mark.parametrize("name", ["a", "soda-smoke-1", "my.app_2", "0x", "a" * 64])
def test_project_name_ok(name):
    assert PROJECT_NAME_RE.match(name)


@pytest.mark.parametrize("name", ["", "A", "-a", ".a", "_a", "a b", "a/b", "../x", "a" * 65, "한글", "a\n", "a;rm"])
def test_project_name_refused(name):
    assert not PROJECT_NAME_RE.match(name)


def test_new_project_path(root):
    assert new_project_path("beta", [str(root)]) == Path(os.path.realpath(root)) / "beta"
    with pytest.raises(RemoteError, match="exists") as e:
        new_project_path("alpha", [str(root)])
    assert e.value.code == "exists"
    with pytest.raises(RemoteError) as e:
        new_project_path("../x", [str(root)])
    assert e.value.code == "bad_name"


def test_text_and_name_checks():
    assert check_text("hi", 10) == "hi"
    for bad, code in (("", "bad_input"), ("   ", "bad_input"), ("a\x00", "bad_input"), ("가" * 6, "too_large")):
        with pytest.raises(RemoteError) as e:
            check_text(bad, 16)
        assert e.value.code == code
    assert check_session_name("  두   칸  ") == "두 칸"
    assert check_session_name(None) is None and check_session_name(" ") is None
    for bad in ("-n", "x" * 65, "a\x07b", 3):
        with pytest.raises(RemoteError):
            check_session_name(bad)


# ---- command building -------------------------------------------------------------

def test_new_workspace_argv_keeps_user_text_out_of_the_shell(tmp_path):
    script = tmp_path / "launch" / SID / "run.sh"
    argv = new_workspace_argv("/bin/cmux", title=NASTY, cwd=tmp_path, script=script)
    assert argv[:2] == ["/bin/cmux", "new-workspace"]
    assert argv[argv.index("--name") + 1] == NASTY  # its own argv element
    command = argv[argv.index("--command") + 1]
    assert command == shlex.quote(str(script))
    assert shlex.split(command) == [str(script)]
    assert argv[argv.index("--focus") + 1] == "false"


def test_message_argv_reads_stdin_and_checks_the_surface():
    argv = message_argv("/bin/cmux", "ECC81115-D2A2-4299-92B9-0389ADC5FF08")
    assert argv[-2:] == ["--", "-"] and argv[1:3] == ["agent", "message"]
    for bad in ("", "-x", "a b", "$(id)", "x" * 80):
        with pytest.raises(RemoteError):
            message_argv("/bin/cmux", bad)


def test_launcher_passes_prompt_as_one_argument_and_cleans_up(tmp_path):
    state = tmp_path / "state"
    settings = tmp_path / "settings.json"
    settings.write_text("{}")
    launch = prepare_launch(state, SID, NASTY, "제목 $(id)", settings)
    text = launch.script.read_text()
    assert NASTY not in text and "제목" not in text  # only runner values in the script
    assert stat.S_IMODE(launch.script.stat().st_mode) == 0o700
    assert stat.S_IMODE((launch.dir / "prompt.txt").stat().st_mode) == 0o600
    assert stat.S_IMODE(launch.dir.stat().st_mode) == 0o700
    # Fake `claude` on PATH that records its argv.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "argv.json"
    fake = bin_dir / "claude"
    fake.write_text(f"#!/usr/bin/env python3\nimport json,sys\njson.dump(sys.argv[1:], open({str(record)!r}, 'w'))\n")
    fake.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    subprocess.run([str(launch.script)], env=env, check=True, timeout=20)
    args = json.loads(record.read_text())
    assert args == ["--session-id", SID, "--settings", str(settings), "--model", "opus", "-n", "제목 $(id)", "--", NASTY]
    assert not launch.dir.exists()  # prompt file removed
    assert not Path("/tmp/soda-pwned").exists()


def test_stale_launch_folders_are_swept(tmp_path):
    settings = tmp_path / "s.json"
    old = prepare_launch(tmp_path / "state", SID, "p", None, settings)
    os.utime(old.dir, (0, 0))
    new = prepare_launch(tmp_path / "state", SID[:-1] + "2", "p", None, settings)
    assert not old.dir.exists() and new.dir.exists()
    (new.dir.parent / "not-a-uuid").mkdir()
    os.utime(new.dir.parent / "not-a-uuid", (0, 0))
    assert sweep_launches(new.dir.parent) == 0  # only launcher folders are touched


def test_launcher_model_is_the_runner_setting(tmp_path):
    text = launcher_script(launch_dir=tmp_path, session_id=SID, settings=tmp_path / "s.json", model="sonnet[1m]")
    assert "--model 'sonnet[1m]'" in text
    assert "--model" not in launcher_script(launch_dir=tmp_path, session_id=SID, settings=tmp_path / "s.json", model=None)
    with pytest.raises(ValueError):
        launcher_script(launch_dir=tmp_path, session_id=SID, settings=tmp_path / "s.json", model="opus; id")


def test_launcher_refuses_a_bad_session_id(tmp_path):
    with pytest.raises(ValueError):
        launcher_script(launch_dir=tmp_path, session_id="x; rm -rf /", settings=tmp_path / "s.json")


def test_remote_settings_hook():
    s = remote_settings("/venv/bin/python", ["/app/soda-hook", "--socket", "/x/runner.sock"])
    (group,) = s["hooks"]["PermissionRequest"]
    (hook,) = group["hooks"]
    assert hook == {
        "type": "command", "command": "/venv/bin/python", "args": ["/app/soda-hook", "--socket", "/x/runner.sock"],
        "timeout": HOOK_TIMEOUT_SECONDS, "onFailure": "block",
    }
    assert HOOK_TIMEOUT_SECONDS > 120
    assert list(s) == ["hooks"] and list(s["hooks"]) == ["PermissionRequest"]


def test_parse_new_workspace_output():
    assert parse_new_workspace_output("OK workspace:1000070099\n") == ("workspace:1000070099", "")
    assert parse_new_workspace_output("nothing") == ("", "")


# ---- switch and audit ----------------------------------------------------------------

def test_remote_disabled_switch(tmp_path):
    f = tmp_path / "remote.disabled"
    assert not remote_disabled(f)
    f.write_text("")
    assert remote_disabled(f)
    f.unlink()
    f.symlink_to(tmp_path / "missing")  # even a dangling link turns it off
    assert remote_disabled(f)


def test_audit_log_is_600_jsonl_and_redacted(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    log.write("send_message", "session token=abcdefghijklmnop123", "ok", detail="Bearer abcdefghijklmnopqrstuvwxyz0123", now=0)
    log.write("create_project", "x" * 1000, "refused", now=0)
    path = tmp_path / "logs" / "audit.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["ts"] == "1970-01-01T00:00:00Z" and lines[0]["command"] == "send_message"
    assert "abcdefghijklmnop123" not in lines[0]["target"] and "abcdefghijklmnopqrstuvwxyz0123" not in lines[0]["detail"]
    assert len(lines[1]["target"]) <= 300 and lines[1]["result"] == "refused"
    assert set(audit_record("a", "b", "c")) == {"ts", "command", "target", "result"}


def test_audit_log_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    AuditLog(blocker / "nested" / "audit.jsonl").write("x", "y", "z")  # parent is a file: logged, not raised


# ---- RemoteControl with a fake process runner ------------------------------------------

class FakeRun:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    async def __call__(self, argv, *, stdin=None, cwd=None, timeout=0, env=None):
        self.calls.append({"argv": argv, "stdin": stdin, "cwd": cwd})
        key = argv[1] if argv[0] != "git" else f"git {argv[1]}"
        r = self.results.get(key, (0, "OK workspace:77\n", ""))
        if isinstance(r, list):  # successive answers; the last one repeats
            return r.pop(0) if len(r) > 1 else r[0]
        return r


def make_control(tmp_path, root, sessions=(), results=None):
    cfg = RunnerConfig(
        url="wss://x/r", token="t" * 40, roots=(str(root),), socket=tmp_path / "s.sock",
        state_dir=tmp_path / "state", audit_log=tmp_path / "audit.jsonl", disable_file=tmp_path / "remote.disabled",
    )
    fake = FakeRun(results)
    ctl = RemoteControl(config=cfg, audit=AuditLog(cfg.audit_log), cmux=lambda: "/bin/cmux",
                        sessions=lambda: list(sessions), runner=fake, hook_command="/venv/python",
                        hook_script=Path("/app/soda-hook"))
    return ctl, fake, cfg


def run(coro):
    return asyncio.run(coro)


def test_disabled_refuses_every_write(tmp_path, root):
    ctl, fake, cfg = make_control(tmp_path, root)
    cfg.disable_file.write_text("")
    for msg in (
        {"type": "send_message", "reqId": "r" * 8, "sessionId": SID, "text": "hi"},
        {"type": "create_project", "reqId": "r" * 8, "name": "beta"},
        {"type": "create_session", "reqId": "r" * 8, "projectPath": str(root / "alpha"), "prompt": "go"},
    ):
        assert run(ctl.execute(msg)) == (False, None, "remote_disabled")
    assert fake.calls == [] and not (root / "beta").exists()
    audit = [json.loads(line) for line in cfg.audit_log.read_text().splitlines()]
    assert [a["result"] for a in audit] == ["refused"] * 3


def test_create_session(tmp_path, root):
    ctl, fake, cfg = make_control(tmp_path, root)
    ok, data, err = run(ctl.execute({"type": "create_session", "reqId": "r" * 8, "projectPath": str(root / "alpha"),
                                     "prompt": NASTY, "name": "빠른 수정"}))
    assert ok and err is None
    sid = data["sessionId"]
    assert data["title"] == "빠른 수정" and data["workspaceRef"] == "workspace:77"
    call, surfaces = fake.calls
    assert surfaces["argv"][1:] == ["list-pane-surfaces", "--workspace", "workspace:77", "--json"]
    argv = call["argv"]
    assert argv[argv.index("--name") + 1] == "빠른 수정"
    assert argv[argv.index("--cwd") + 1] == os.path.realpath(root / "alpha")
    script = cfg.state_dir / "launch" / sid / "run.sh"
    assert argv[argv.index("--command") + 1] == shlex.quote(str(script))
    assert NASTY not in " ".join(argv)
    assert (script.parent / "prompt.txt").read_text() == NASTY
    settings = json.loads((cfg.state_dir / "claude-settings.json").read_text())
    hook = settings["hooks"]["PermissionRequest"][0]["hooks"][0]
    assert hook["args"] == ["/app/soda-hook", "--socket", str(cfg.socket)]
    assert stat.S_IMODE((cfg.state_dir / "claude-settings.json").stat().st_mode) == 0o600
    # Listed as "starting" until cmux reports it.
    (item,) = ctl.starting_items(set())
    assert item["id"] == sid and item["status"] == "starting" and item["title"] == "빠른 수정"
    assert ctl.starting_items({sid}) == []


def test_create_session_refuses_outside_roots_and_cleans_up_on_cmux_failure(tmp_path, root):
    ctl, fake, cfg = make_control(tmp_path, root, results={"new-workspace": (1, "", "boom")})
    assert run(ctl.execute({"type": "create_session", "reqId": "r" * 8, "projectPath": str(root.parent / "outside"),
                            "prompt": "x"}))[2] == "outside_roots"
    assert run(ctl.execute({"type": "create_session", "reqId": "r" * 8, "projectPath": str(root / "alpha"),
                            "prompt": "x"}))[2] == "cmux_failed"
    assert list((cfg.state_dir / "launch").iterdir()) == []


def test_send_message(tmp_path, root):
    sessions = [
        {"id": SID, "surface": "ECC81115-D2A2-4299-92B9-0389ADC5FF08", "pidExists": True},
        {"id": SID[:-1] + "2", "surface": "S2", "pidExists": False},
    ]
    ctl, fake, _ = make_control(tmp_path, root, sessions)
    ok, data, _ = run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID, "text": NASTY}))
    assert ok and data == {"sessionId": SID}  # fake output is not JSON: no state
    (call,) = fake.calls
    assert call["stdin"] == NASTY.encode() and NASTY not in call["argv"]
    assert "--json" in call["argv"]
    assert run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID[:-1] + "2", "text": "x"}))[2] == "session_ended"
    assert run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID[:-1] + "9", "text": "x"}))[2] == "unknown_session"
    assert run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID, "text": "x" * 17000}))[2] == "too_large"


def test_create_project_with_real_git(tmp_path, root):
    ctl, _, _ = make_control(tmp_path, root)
    from sodarun.control import run as real_run
    ctl.runner = real_run
    env_ok = subprocess.run(["git", "config", "user.email"], capture_output=True).returncode == 0
    if not env_ok:
        pytest.skip("git identity not configured")
    ok, data, err = run(ctl.execute({"type": "create_project", "reqId": "r" * 8, "name": "beta", "description": "설명"}))
    assert ok, err
    repo = root / "beta"
    assert (repo / "README.md").read_text() == "# beta\n\n설명\n"
    head = subprocess.run(["git", "-C", str(repo), "log", "--format=%s", "-1"], capture_output=True, text=True).stdout
    branch = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"], capture_output=True, text=True).stdout
    assert head.strip() == "Initial commit" and branch.strip() == "main"
    assert run(ctl.execute({"type": "create_project", "reqId": "r" * 8, "name": "beta"}))[2] == "exists"


def test_create_project_rolls_back_when_git_fails(tmp_path, root):
    ctl, _, _ = make_control(tmp_path, root, results={"git commit": (1, "", "no identity")})
    assert run(ctl.execute({"type": "create_project", "reqId": "r" * 8, "name": "gamma"}))[2] == "git_failed"
    assert not (root / "gamma").exists()


def test_create_project_with_init_prompt_starts_a_session(tmp_path, root):
    ctl, fake, _ = make_control(tmp_path, root)
    ok, data, _ = run(ctl.execute({"type": "create_project", "reqId": "r" * 8, "name": "delta", "initPrompt": "README 다듬어"}))
    assert ok and data["session"]["cwd"].endswith("/delta")
    assert fake.calls[-2]["argv"][1] == "new-workspace"
    assert ctl.started[data["session"]["sessionId"]].auto_trust  # a folder the runner just made


def test_a_session_in_an_existing_project_is_not_auto_trusted(tmp_path, root):
    ctl, _fake, _ = make_control(tmp_path, root)
    ok, data, _ = run(ctl.execute({"type": "create_session", "reqId": "r" * 8, "projectPath": str(root / "alpha"), "prompt": "p"}))
    assert ok and not ctl.started[data["sessionId"]].auto_trust


# ---- protocol -----------------------------------------------------------------------------

def test_parse_commands():
    ok = {"type": "create_session", "reqId": "abcdefgh", "projectPath": "/x", "prompt": "p", "name": "n", "extra": 1}
    assert parse_hub_message(json.dumps(ok)) == {k: v for k, v in ok.items() if k != "extra"}
    assert parse_hub_message(json.dumps({**ok, "reqId": "short"})) is None
    assert parse_hub_message(json.dumps({**ok, "name": 5})) is None
    assert parse_hub_message(json.dumps({"type": "permission_decision", "reqId": "abcdefgh", "askId": "a" * 24, "allow": True}))
    assert parse_hub_message(json.dumps({"type": "permission_decision", "reqId": "abcdefgh", "askId": "a" * 24, "allow": 1})) is None
    assert parse_hub_message(json.dumps({"type": "send_message", "reqId": "abcdefgh", "sessionId": "../x", "text": "t"})) is None
    assert parse_hub_message(json.dumps({"type": "run_shell", "reqId": "abcdefgh", "cmd": "id"})) is None


# ---- projects -------------------------------------------------------------------------------

def test_parse_git_status():
    assert parse_git_status("# branch.oid abc\n# branch.head main\n") == ("main", False)
    assert parse_git_status("# branch.head (detached)\n1 .M N... 100644 100644 100644 a b f.txt\n") == (None, True)
    assert commit_time_iso("0\n") == "1970-01-01T00:00:00Z" and commit_time_iso("") is None


def test_candidate_dirs_skip_links_out_of_the_root(root):
    (root / "alpha" / ".git").mkdir()
    (root / "plain").mkdir()
    (root.parent / "outside" / ".git").mkdir()
    (root / "escape").symlink_to(root.parent / "outside")
    (root / ".hidden").mkdir()
    assert [p.name for p in candidate_dirs([str(root)])] == ["alpha"]


def test_attach_sessions_deepest_project_wins():
    projects = [{"name": "a", "path": "/r/a"}, {"name": "ab", "path": "/r/a/b"}, {"name": "c", "path": "/r/c"}]
    attach_sessions(projects, [{"id": "1", "cwd": "/r/a/b/x"}, {"id": "2", "cwd": "/r/a"}, {"id": "3", "cwd": "/r/ab"}])
    assert [p["sessions"] for p in projects] == [["2"], ["1"], []]


def test_scan_projects_on_real_repos(root):
    subprocess.run(["git", "init", "-q", "-b", "main", str(root / "alpha")], check=True)
    (root / "alpha" / "f.txt").write_text("x")
    items = asyncio.run(scan_projects([str(root)], [{"id": SID, "cwd": os.path.realpath(root / "alpha")}]))
    (item,) = items
    assert item["name"] == "alpha" and item["branch"] == "main" and item["lastCommitAt"] is None
    assert item["dirty"] is False  # untracked files do not count
    assert item["sessions"] == [SID]


def test_send_message_returns_cmux_id_and_state_and_audits_only_the_id(tmp_path, root):
    mid = "0b1c2d3e-1111-4222-8333-444455556666"
    sessions = [{"id": SID, "surface": "ECC81115-D2A2-4299-92B9-0389ADC5FF08", "pidExists": True}]
    out = json.dumps({"id": mid, "state": "queued", "body": "비밀 본문 text"})
    ctl, _, cfg = make_control(tmp_path, root, sessions, results={"agent": (0, out, "")})
    ok, data, _ = run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID, "text": "비밀 본문 text"}))
    assert ok and data == {"sessionId": SID, "messageId": mid, "state": "queued"}
    audit = cfg.audit_log.read_text()
    assert mid in audit and "비밀" not in audit and "text" not in audit.replace('"', " ").split()
    failed = json.dumps({"id": mid, "state": "failed"})
    ctl, _, _ = make_control(tmp_path, root, sessions, results={"agent": (0, failed, "")})
    assert run(ctl.execute({"type": "send_message", "reqId": "r" * 8, "sessionId": SID, "text": "x"}))[2] == "cmux_failed"

