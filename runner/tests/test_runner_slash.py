"""Slash command catalog (catalog.py) and send_slash (slash.py, control.py). No cmux, no network."""

import asyncio
import json
from pathlib import Path

import pytest

from sodarun.catalog import (
    MAX_CATALOG_BYTES, MAX_DESCRIPTION_CHARS, MAX_ENTRIES, CatalogCache, build_catalog, command_name,
    parse_frontmatter,
)
from sodarun.config import RunnerConfig
from sodarun.control import RemoteControl
from sodarun.protocol import catalog_frame, parse_hub_message
from sodarun.remote import AuditLog, RemoteError
from sodarun.slash import check_slash, prompt_shows, send_text_argv, work_state

SID = "30e0516d-0000-4000-8000-000000000001"
WS = "FBCF008E-289C-41B3-81AD-1DEA1954D331"
SURFACE = "ECC81115-D2A2-4299-92B9-0389ADC5FF08"
SECRET = "sk-ant-" + "a" * 30


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path):
    """A synthetic ~/.claude tree."""
    h = tmp_path / "home"
    c = h / ".claude"
    write(c / "skills" / "deploy" / "SKILL.md", "---\nname: deploy\ndescription: Ship it\n---\nBODY-SECRET-TEXT\n")
    write(c / "skills" / "renamed-dir" / "SKILL.md", "---\nname: tidy\ndescription: >\n  Folded\n  description\n---\n")
    write(c / "skills" / "hidden" / "SKILL.md", "---\nname: hidden\ndescription: x\nuser-invocable: false\n---\n")
    write(c / "skills" / "leaky" / "SKILL.md", f"---\ndescription: \"uses token={SECRET} here\"\n---\n")
    write(c / "skills" / "long" / "SKILL.md", "---\ndescription: " + "가" * 500 + "\n---\n")
    write(c / "skills" / "nofm" / "SKILL.md", "# Just a heading\n\ntext\n")
    write(c / "commands" / "hello.md", "---\ndescription: 'Say hi'\nargument-hint: \"[name]\"\n---\nprompt body\n")
    write(c / "commands" / "frontend" / "component.md", "Make a component\n\nmore body")
    write(c / "commands" / "bad name.md", "x")
    write(c / "commands" / "clear.md", "---\ndescription: shadow builtin\n---\n")
    # plugins: one enabled, one disabled, one with a plugin.json name
    pl = c / "plugins"
    for mkt, name, ver in (("mk", "alpha", "1.0.0"), ("mk", "beta", "2.0.0"), ("other", "gamma", "0.1.0")):
        base = pl / "cache" / mkt / name / ver
        write(base / "skills" / "plan" / "SKILL.md", f"---\ndescription: {name} plan\n---\n")
        write(base / "commands" / "go.md", f"---\ndescription: {name} go\n---\n")
        write(base / "commands" / "sub" / "deep.md", f"---\ndescription: {name} deep\n---\n")
    write(pl / "cache" / "other" / "gamma" / "0.1.0" / ".claude-plugin" / "plugin.json", json.dumps({"name": "gam"}))
    write(pl / "installed_plugins.json", json.dumps({"version": 2, "plugins": {
        "alpha@mk": [{"scope": "user", "installPath": str(pl / "cache" / "mk" / "alpha" / "1.0.0")}],
        "beta@mk": [{"scope": "user", "installPath": str(pl / "cache" / "mk" / "beta" / "2.0.0")}],
        "gamma@other": [{"scope": "user", "installPath": str(pl / "cache" / "other" / "gamma" / "0.1.0")}],
    }}))
    write(c / "settings.json", json.dumps({"enabledPlugins": {"alpha@mk": True, "beta@mk": False}}))
    return h


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "proj"
    write(p / ".claude" / "skills" / "local" / "SKILL.md", "---\ndescription: project skill\n---\n")
    write(p / ".claude" / "commands" / "fix.md", "---\ndescription: project fix\n---\n")
    write(p / ".claude" / "commands" / "hello.md", "---\ndescription: project hello loses to user\n---\n")
    return p


def by_name(items):
    return {e["name"]: e for e in items}


# ---- frontmatter ----------------------------------------------------------------

def test_frontmatter_forms():
    f, body = parse_frontmatter("---\nname: x\ndescription: \"a: b\"\nlist:\n  - one\nhint: >-\n  two\n  lines\n---\nbody")
    assert f == {"name": "x", "description": "a: b", "list": "", "hint": "two lines"} and body == "body"
    assert parse_frontmatter("no frontmatter")[0] == {}
    assert parse_frontmatter("---\nunterminated: yes\n")[0] == {}
    f, _ = parse_frontmatter("---\ndescription: first\n  continued\nDescription-Key: 'it''s'\n---\n")
    assert f["description"] == "first continued" and f["description-key"] == "it's"


def test_command_name_uses_colons(tmp_path):
    assert command_name(tmp_path, tmp_path / "a" / "b" / "c.md") == "a:b:c"


# ---- catalog ----------------------------------------------------------------------

def test_catalog_sources_names_and_descriptions(home, project):
    items = build_catalog(str(project), home)
    names = by_name(items)
    assert names["clear"]["source"] == "builtin" and names["clear"]["description"] != "shadow builtin"
    assert names["model"]["interactive"] is True
    assert names["deploy"] == {"name": "deploy", "description": "Ship it", "source": "user"}
    assert names["tidy"]["description"] == "Folded description"  # frontmatter name beats the folder
    assert "renamed-dir" not in names and "hidden" not in names
    assert names["nofm"]["description"] == "Just a heading"
    assert names["hello"] == {"name": "hello", "description": "Say hi", "source": "user", "hint": "[name]"}
    assert names["frontend:component"]["description"] == "Make a component"
    assert "bad name" not in names
    assert names["local"]["source"] == "project" and names["fix"]["source"] == "project"
    # plugins: <plugin>:<name>, nested commands with colons, plugin.json name wins, disabled skipped
    assert names["alpha:plan"]["source"] == "plugin" and names["alpha:go"]["description"] == "alpha go"
    assert "alpha:sub:deep" in names
    assert "gam:plan" in names and "gamma:plan" not in names
    assert not any(n.startswith("beta:") for n in names)
    # built-ins first, then user, project, plugins
    order = [e["source"] for e in items]
    assert order == sorted(order, key=["builtin", "user", "project", "plugin"].index)


def test_catalog_never_sends_bodies_and_redacts(home):
    blob = json.dumps(build_catalog(None, home), ensure_ascii=False)
    assert "BODY-SECRET-TEXT" not in blob and "prompt body" not in blob and "more body" not in blob
    assert SECRET not in blob and "«redacted»" in blob
    long = by_name(build_catalog(None, home))["long"]["description"]
    assert len(long) == MAX_DESCRIPTION_CHARS and long.endswith("…")


def test_project_settings_can_disable_a_plugin(home, project):
    write(project / ".claude" / "settings.json", json.dumps({"enabledPlugins": {"alpha@mk": False}}))
    assert not any(n.startswith("alpha:") for n in by_name(build_catalog(str(project), home)))


def test_without_installed_plugins_json_the_cache_is_scanned(home):
    (home / ".claude" / "plugins" / "installed_plugins.json").unlink()
    names = by_name(build_catalog(None, home))
    assert "alpha:plan" in names and "gam:plan" in names and "beta:plan" not in names


def test_catalog_caps(home):
    for i in range(700):
        write(home / ".claude" / "commands" / f"c{i:03d}.md", "---\ndescription: " + "x" * 190 + "\n---\n")
    items = build_catalog(None, home)
    assert len(items) <= MAX_ENTRIES
    assert len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()) <= MAX_CATALOG_BYTES
    assert items[0]["source"] == "builtin"  # trimmed from the end
    assert len(catalog_frame(SID, items).encode()) < MAX_CATALOG_BYTES + 200


def test_cache_refreshes_after_ttl(home):
    t = [0.0]
    cache = CatalogCache(home=home, clock=lambda: t[0])
    first = cache.get(None)
    write(home / ".claude" / "commands" / "fresh.md", "fresh")
    assert cache.get(None) is first
    t[0] = 61
    assert "fresh" in cache.names(None)


# ---- validation ----------------------------------------------------------------------

NAMES = {"compact", "deploy", "alpha:go"}


@pytest.mark.parametrize("text", ["/compact", "/compact  keep the plan ", "/alpha:go now", "/deploy 한글 인자"])
def test_check_slash_ok(text):
    assert check_slash(text, NAMES) == text.rstrip(" ")


@pytest.mark.parametrize("text,code", [
    ("/nope", "unknown_command"),
    ("/compactx", "unknown_command"),
    ("compact", "bad_input"),
    (" /compact", "bad_input"),
    ("/compact\nrm -rf ~", "bad_input"),
    ("/compact\rx", "bad_input"),
    ("/compact\tx", "bad_input"),
    ("/compact \x1b[2J", "bad_input"),
    ("/compact a\\nb", "bad_input"),
    ("/compact  ", "bad_input"),
    ("/compact " + "x" * 2100, "too_large"),
    ("", "bad_input"),
    (None, "bad_input"),
])
def test_check_slash_refuses(text, code):
    with pytest.raises(RemoteError) as e:
        check_slash(text, NAMES)
    assert e.value.code == code


def test_send_text_argv_targets_one_surface():
    argv = send_text_argv("/bin/cmux", WS, SURFACE, "/compact --flag")
    assert argv == ["/bin/cmux", "send", "--workspace", WS, "--surface", SURFACE, "--", "/compact --flag"]
    assert "--force" not in argv
    with pytest.raises(RemoteError):
        send_text_argv("/bin/cmux", WS, "", "/compact")
    with pytest.raises(RemoteError):
        send_text_argv("/bin/cmux", "focused", SURFACE, "/compact")
    with pytest.raises(ValueError):
        send_text_argv("/bin/cmux", WS, SURFACE, "/compact\n")


def test_work_state():
    assert work_state([{"key": "claude_code", "text": "Running", "work": "running"}]) == "running"
    assert work_state([{"key": "claude_code", "text": "Idle"}]) == "ready"
    assert work_state([{"key": "claude_code", "text": "Waiting", "work": "waiting"}]) == "ready"
    assert work_state([{"key": "program_status", "text": "claude-code · 완료", "work": "done"}]) == "ready"
    assert work_state([{"key": "x", "work": "done"}, {"key": "claude_code", "text": "Running"}]) == "running"
    assert work_state([{"key": "soda_trust", "work": "needs_trust"}]) == "needs_trust"
    assert work_state([]) == "unknown"


def test_prompt_shows():
    assert prompt_shows("stuff\n╭────╮\n│ > /compact keep │\n╰────╯", "/compact keep")
    assert prompt_shows("❯ /deploy", "/deploy")
    assert not prompt_shows("> \n  ⎿ compacted", "/compact keep")


# ---- send_slash through RemoteControl ------------------------------------------------

class FakeRun:
    def __init__(self, sidebar="status_count=1\n  claude_code=Idle icon=pause.circle.fill\n", screens=None, fail=()):
        self.calls = []
        self.sidebar = sidebar
        self.screens = list(screens or ["> \n"])
        self.fail = set(fail)

    async def __call__(self, argv, *, stdin=None, cwd=None, timeout=0, env=None):
        self.calls.append(argv)
        cmd = argv[1]
        if cmd in self.fail:
            return 1, "", "nope"
        if cmd == "sidebar-state":
            return 0, self.sidebar, ""
        if cmd == "read-screen":
            return 0, self.screens.pop(0) if len(self.screens) > 1 else self.screens[0], ""
        return 0, "OK\n", ""


def make(tmp_path, home, run, sessions=None):
    cfg = RunnerConfig(
        url="wss://x/r", token="t" * 40, roots=(str(tmp_path),), socket=tmp_path / "s.sock",
        state_dir=tmp_path / "state", audit_log=tmp_path / "audit.jsonl", disable_file=tmp_path / "remote.disabled",
    )
    sessions = sessions if sessions is not None else [
        {"id": SID, "cwd": str(tmp_path / "proj"), "workspace": WS, "surface": SURFACE, "pidExists": True},
    ]

    async def no_sleep(_s):
        return None

    ctl = RemoteControl(config=cfg, audit=AuditLog(cfg.audit_log), cmux=lambda: "/bin/cmux",
                        sessions=lambda: list(sessions), runner=run, sleep=no_sleep,
                        catalog=CatalogCache(home=home))
    return ctl, cfg


def msg(text, sid=SID):
    return {"type": "send_slash", "reqId": "r" * 8, "sessionId": sid, "text": text}


def test_send_slash_types_then_presses_enter(tmp_path, home, project):
    run = FakeRun(screens=["│ > /compact keep plan │", "> "])
    ctl, cfg = make(tmp_path, home, run)
    ok, data, err = asyncio.run(ctl.execute(msg("/compact keep plan")))
    assert (ok, err) == (True, None)
    assert data == {"sessionId": SID, "command": "compact", "confirmed": True}
    kinds = [a[1] for a in run.calls]
    assert kinds == ["sidebar-state", "send", "send-key", "read-screen", "read-screen"]
    assert run.calls[1][-2:] == ["--", "/compact keep plan"]
    assert run.calls[2][-2:] == ["--", "enter"] and SURFACE in run.calls[2]
    (audit,) = [json.loads(x) for x in cfg.audit_log.read_text().splitlines()]
    assert audit["command"] == "send_slash" and audit["result"] == "ok"
    assert "keep plan" not in audit["detail"] and "/compact" in audit["detail"]


def test_send_slash_project_command_and_unconfirmed(tmp_path, home, project):
    run = FakeRun(screens=["> /fix"])
    ctl, _ = make(tmp_path, home, run)
    ok, data, _ = asyncio.run(ctl.execute(msg("/fix")))
    assert ok and data["confirmed"] is False  # still on screen after 2 s: ok, not confirmed
    assert [a[1] for a in run.calls].count("read-screen") == 5


@pytest.mark.parametrize("text,code", [
    ("/nope", "unknown_command"),
    ("/compact\x07", "bad_input"),
    ("/compact\nmore", "bad_input"),
    ("/compact " + "x" * 2100, "too_large"),
])
def test_send_slash_refuses_bad_text_without_touching_cmux(tmp_path, home, project, text, code):
    run = FakeRun()
    ctl, cfg = make(tmp_path, home, run)
    assert asyncio.run(ctl.execute(msg(text))) == (False, None, code)
    assert run.calls == []
    (audit,) = [json.loads(x) for x in cfg.audit_log.read_text().splitlines()]
    assert audit["result"] == "refused" and code in audit["detail"]


def test_send_slash_types_while_running_or_unknown(tmp_path, home, project):
    # Claude Code queues input typed while it works (same as typing in the cmux terminal),
    # and cmux itself refuses to type over a draft or into an open dialog.
    for sidebar in ("status_count=1\n  claude_code=Running icon=bolt.fill work=running\n", "cwd=/x\n"):
        run = FakeRun(sidebar=sidebar)
        ctl, _ = make(tmp_path, home, run)
        ok, _data, err = asyncio.run(ctl.execute(msg("/compact")))
        assert ok and err is None
        assert "send" in [a[1] for a in run.calls]
    run3 = FakeRun(fail={"sidebar-state"})
    ctl3, _ = make(tmp_path, home, run3)
    assert asyncio.run(ctl3.execute(msg("/compact")))[0] is True


def test_send_slash_refuses_trust_prompt_and_reports_cmux_refusal(tmp_path, home, project):
    run = FakeRun(sidebar="status_count=1\n  claude_code=trust this folder icon=bell.fill\n")
    ctl, _ = make(tmp_path, home, run)
    assert asyncio.run(ctl.execute(msg("/compact")))[2] == "needs_trust"
    assert "send" not in [a[1] for a in run.calls]
    run2 = FakeRun(fail={"send"})
    ctl2, _ = make(tmp_path, home, run2)
    assert asyncio.run(ctl2.execute(msg("/compact")))[2] == "prompt_busy"


def test_send_slash_disabled_switch(tmp_path, home, project):
    run = FakeRun()
    ctl, cfg = make(tmp_path, home, run)
    cfg.disable_file.write_text("")
    assert asyncio.run(ctl.execute(msg("/compact"))) == (False, None, "remote_disabled")
    assert run.calls == []


def test_send_slash_needs_a_live_session_with_a_surface(tmp_path, home, project):
    run = FakeRun()
    ctl, _ = make(tmp_path, home, run, sessions=[
        {"id": SID, "cwd": "/x", "workspace": WS, "surface": "", "pidExists": True},
        {"id": SID[:-1] + "2", "cwd": "/x", "workspace": WS, "surface": SURFACE, "pidExists": False},
    ])
    assert asyncio.run(ctl.execute(msg("/compact")))[2] == "no_surface"
    assert asyncio.run(ctl.execute(msg("/compact", SID[:-1] + "2")))[2] == "session_ended"
    assert asyncio.run(ctl.execute(msg("/compact", SID[:-1] + "9")))[2] == "unknown_session"
    assert run.calls == []


def test_send_slash_cmux_refusal(tmp_path, home, project):
    run = FakeRun(fail={"send"})
    ctl, _ = make(tmp_path, home, run)
    assert asyncio.run(ctl.execute(msg("/compact")))[2] == "prompt_busy"
    assert "send-key" not in [a[1] for a in run.calls]


def test_hub_message_send_slash_is_parsed():
    m = parse_hub_message(json.dumps(msg("/compact")))
    assert m == msg("/compact")
    assert parse_hub_message(json.dumps(msg("/compact", "bad id!"))) is None
    assert parse_hub_message(json.dumps({**msg("/x"), "text": 3})) is None


# ---- catalog delivery: on request and every 60 s ---------------------------------------

def make_runner(tmp_path, home, monkeypatch):
    from sodarun import client as client_mod
    from sodarun.client import Runner, Subscription

    monkeypatch.setenv("HOME", str(home))
    cfg = RunnerConfig(
        url="wss://x/r", token="t" * 40, roots=(str(tmp_path),), socket=tmp_path / "s.sock",
        state_dir=tmp_path / "state", audit_log=tmp_path / "audit.jsonl", disable_file=tmp_path / "remote.disabled",
    )
    runner = Runner(cfg)
    runner.sessions = [{"id": SID, "cwd": str(tmp_path / "proj"), "pidExists": True}]
    sent = []

    class WS:
        async def send(self, text):
            sent.append(json.loads(text))

    runner.ws = WS()
    return runner, sent, client_mod, Subscription


def test_hub_catalog_request_gets_a_fresh_catalog(tmp_path, home, project, monkeypatch):
    runner, sent, _mod, _sub = make_runner(tmp_path, home, monkeypatch)
    assert parse_hub_message(json.dumps({"type": "catalog", "sessionId": SID})) == {"type": "catalog", "sessionId": SID}
    assert parse_hub_message(json.dumps({"type": "catalog", "sessionId": "../x"})) is None

    class Reader:
        def __init__(self, frames):
            self.frames = list(frames)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self.frames:
                raise StopAsyncIteration
            return self.frames.pop(0)

    async def go():
        runner.control.catalog.get(str(tmp_path / "proj"))  # warm the cache
        write(project / ".claude" / "commands" / "brand-new.md", "new")
        await runner.read(Reader([json.dumps({"type": "catalog", "sessionId": SID}),
                                  json.dumps({"type": "catalog", "sessionId": SID[:-1] + "9"})]))  # unknown: ignored
        await asyncio.sleep(0.2)

    asyncio.run(go())
    assert [m["type"] for m in sent] == ["catalog"]
    assert sent[0]["sessionId"] == SID
    assert "brand-new" in {e["name"] for e in sent[0]["items"]}  # fresh: the 60 s cache was skipped


def test_subscribed_sessions_get_the_catalog_again_periodically(tmp_path, home, project, monkeypatch):
    runner, sent, mod, Subscription = make_runner(tmp_path, home, monkeypatch)
    monkeypatch.setattr(mod, "CATALOG_RESEND_SECONDS", 0.05)
    runner.subs[SID] = Subscription(SID, None)

    async def go():
        task = asyncio.create_task(runner.catalog_forever())
        await asyncio.sleep(0.18)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert len(sent) >= 2 and all(m["type"] == "catalog" and m["sessionId"] == SID for m in sent)


# ---- built-ins and terminal screens of interactive commands ------------------------------

from sodarun.catalog import BLOCKED_NAMES, BUILTINS  # noqa: E402
from sodarun.slash import SCREEN_MAX_BYTES, SCREEN_MAX_LINES, clean_screen, key_argv, screen_argv  # noqa: E402


def test_builtins_list_and_blocked_names(home):
    names = {b["name"] for b in BUILTINS}
    for want in ("status", "cost", "context", "model", "mcp", "agents", "permissions", "memory", "config", "doctor",
                 "usage", "hooks", "ide", "login", "clear", "compact"):
        assert want in names, want
    assert not names & BLOCKED_NAMES
    assert BLOCKED_NAMES == {"logout", "exit", "quit", "bug", "terminal-setup", "vim", "upgrade"}
    status = next(b for b in BUILTINS if b["name"] == "status")
    assert status["interactive"] is True
    assert not next(b for b in BUILTINS if b["name"] == "compact").get("interactive")
    # A user command or skill with a blocked name is never offered either.
    write(home / ".claude" / "commands" / "exit.md", "bye")
    write(home / ".claude" / "skills" / "vim" / "SKILL.md", "---\ndescription: v\n---\n")
    got = {e["name"] for e in build_catalog(None, home)}
    assert not got & BLOCKED_NAMES and "status" in got


def test_screen_argv_is_the_viewport_of_one_surface():
    assert screen_argv("/bin/cmux", WS, SURFACE) == ["/bin/cmux", "read-screen", "--workspace", WS, "--surface", SURFACE]
    with pytest.raises(RemoteError):
        screen_argv("/bin/cmux", WS, "")


def test_clean_screen_redacts_and_caps():
    s = clean_screen(f"\n\n  Status  \nkey token={SECRET}\x1b[0m\nAuthorization: Bearer abc.def\n\n\n")
    assert s.splitlines()[0] == "  Status"
    assert SECRET not in s and "abc.def" not in s and "\x1b" not in s and s.count("«redacted»") == 2
    long = clean_screen("\n".join(f"line {i}" for i in range(500)))
    assert len(long.splitlines()) == SCREEN_MAX_LINES and long.endswith("line 499")
    wide = clean_screen("\n".join("가" * 200 for _ in range(100)))
    assert len(wide.encode()) <= SCREEN_MAX_BYTES and wide.splitlines()[-1] == "가" * 200


def test_key_argv_allowlist():
    for key in ("escape", "left", "right", "up", "down", "tab", "enter"):
        assert key_argv("/bin/cmux", WS, SURFACE, key) == ["/bin/cmux", "send-key", "--workspace", WS, "--surface",
                                                           SURFACE, "--", key]
    for bad in ("ctrl+c", "c-c", "esc ", "a", "space", "backspace", "escape\n", "", "--force"):
        with pytest.raises(RemoteError) as e:
            key_argv("/bin/cmux", WS, SURFACE, bad)
        assert e.value.code == "bad_key"


STATUS_SCREEN = f"\n Settings  Status  Config\n Version: 2.1.400\n Model: opus\n api_key={SECRET}\n Esc to cancel\n"


def test_send_slash_interactive_returns_the_screen(tmp_path, home, project):
    run = FakeRun(screens=[STATUS_SCREEN])
    ctl, _ = make(tmp_path, home, run)
    ok, data, err = asyncio.run(ctl.execute(msg("/status")))
    assert ok, err
    assert [a[1] for a in run.calls] == ["sidebar-state", "send", "send-key", "read-screen"]
    assert run.calls[-1] == screen_argv("/bin/cmux", WS, SURFACE)
    assert data["command"] == "status" and data["confirmed"] is True
    assert "Version: 2.1.400" in data["screen"] and SECRET not in data["screen"]
    assert data["screenAt"].endswith("Z")


def test_read_screen_and_send_key_commands(tmp_path, home, project):
    run = FakeRun(screens=[STATUS_SCREEN])
    ctl, cfg = make(tmp_path, home, run)
    ok, data, _ = asyncio.run(ctl.execute({"type": "read_screen", "reqId": "r" * 8, "sessionId": SID}))
    assert ok and "Model: opus" in data["screen"] and [a[1] for a in run.calls] == ["read-screen"]
    run.calls.clear()
    ok, data, _ = asyncio.run(ctl.execute({"type": "send_key", "reqId": "r" * 8, "sessionId": SID, "key": "escape"}))
    assert ok and data["key"] == "escape" and "screen" in data
    assert run.calls[0][-2:] == ["--", "escape"] and SURFACE in run.calls[0] and "--force" not in run.calls[0]
    run.calls.clear()
    for key in ("ctrl+c", "x"):
        assert asyncio.run(ctl.execute({"type": "send_key", "reqId": "r" * 8, "sessionId": SID, "key": key}))[2] == "bad_key"
    assert run.calls == []
    audit = [json.loads(x) for x in cfg.audit_log.read_text().splitlines()]
    assert [(a["command"], a["result"]) for a in audit] == [
        ("read_screen", "ok"), ("send_key", "ok"), ("send_key", "refused"), ("send_key", "refused")]
    assert audit[1]["detail"] == "key=escape" and SECRET not in json.dumps(audit)
    cfg.disable_file.write_text("")
    assert asyncio.run(ctl.execute({"type": "send_key", "reqId": "r" * 8, "sessionId": SID, "key": "escape"}))[2] == "remote_disabled"
    assert asyncio.run(ctl.execute({"type": "read_screen", "reqId": "r" * 8, "sessionId": SID}))[2] == "remote_disabled"
    assert parse_hub_message(json.dumps({"type": "send_key", "reqId": "r" * 8, "sessionId": SID, "key": "escape"}))
    assert parse_hub_message(json.dumps({"type": "read_screen", "reqId": "r" * 8, "sessionId": "x"})) is None


def test_send_key_rate_limit_per_session_and_audit(tmp_path, home, project):
    run = FakeRun(screens=[STATUS_SCREEN])
    ctl, cfg = make(tmp_path, home, run, sessions=[
        {"id": SID, "cwd": "/x", "workspace": WS, "surface": SURFACE, "pidExists": True},
        {"id": SID[:-1] + "2", "cwd": "/x", "workspace": WS, "surface": SURFACE, "pidExists": True},
    ])
    t = [100.0]
    ctl.clock = lambda: t[0]

    def key(k, sid=SID):
        return asyncio.run(ctl.execute({"type": "send_key", "reqId": "r" * 8, "sessionId": sid, "key": k}))

    keys = ["left", "right", "up", "down", "tab", "enter", "escape", "left", "right", "up"]
    for k in keys:
        assert key(k)[0], k
    assert key("left") == (False, None, "rate_limited")
    assert key("left", SID[:-1] + "2")[0]  # another session has its own budget
    t[0] += 5.1
    assert key("down")[0]
    sent = [a[-1] for a in run.calls if a[1] == "send-key"]
    assert sent == [*keys, "left", "down"]
    audit = [json.loads(x) for x in cfg.audit_log.read_text().splitlines()]
    assert [a["detail"] for a in audit if a["result"] == "ok"][:3] == ["key=left", "key=right", "key=up"]
    assert audit[10]["result"] == "refused" and audit[10]["detail"].startswith("rate_limited")
