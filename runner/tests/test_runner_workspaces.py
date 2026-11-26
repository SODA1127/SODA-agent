"""cmux sidebar mirror: parsers on synthetic dumps, redaction, the snapshot, and diffing."""

import json

from sodarun.workspaces import (
    build_items, parse_notification_line, parse_notifications, parse_sidebar_state, parse_status_line, short_cwd,
)

SIDEBAR = """\
tab=11111111-0000-4000-8000-000000000001
color=none
cwd=/Users/me/Documents/git/알파 프로젝트
focused_cwd=/Users/me
git_branch=feat/사이드바
pr=none
ports=none
progress=none
status_count=3
  program_status=claude-code · Finding cmux commands icon=bolt.fill priority=2
  claude_code=Running icon=bolt.fill color=#4C8DFF work=running
  extra=value with token=abcdefghijklmnop1234 inside icon=bell.fill color=#FF9F0A
meta_block_count=0
log_count=0
"""


def test_sidebar_state():
    s = parse_sidebar_state(SIDEBAR)
    assert s["cwd"] == "/Users/me/Documents/git/알파 프로젝트"
    assert s["gitBranch"] == "feat/사이드바"
    first, second, third = s["statuses"]
    assert first == {"key": "program_status", "text": "claude-code · Finding cmux commands", "icon": "bolt.fill", "priority": 2}
    assert second == {"key": "claude_code", "text": "Running", "icon": "bolt.fill", "color": "#4C8DFF", "work": "running"}
    assert "abcdefghijklmnop1234" not in third["text"]  # redacted


def test_sidebar_state_edge_cases():
    assert parse_sidebar_state("") == {"statuses": []}
    s = parse_sidebar_state("cwd=/x\ngit_branch=none\nstatus_count=0\nmeta_block_count=0\n")
    assert s == {"cwd": "/x", "statuses": []}
    # Indented lines outside the status block are ignored; a status without attrs keeps its text.
    s = parse_sidebar_state("  stray=1\nstatus_count=1\n  claude_code=Idle\nlog_count=0\n  late=x icon=bell\n")
    assert s["statuses"] == [{"key": "claude_code", "text": "Idle"}]
    many = "status_count=6\n" + "".join(f"  s{i}=t{i} priority={i}\n" for i in range(6))
    assert [x["key"] for x in parse_sidebar_state(many)["statuses"]] == ["s5", "s4", "s3", "s2"]  # top 4 by priority


def test_status_line_values_with_spaces_and_bad_attrs():
    st = parse_status_line("  program_status=claude-code · 완료 icon=checkmark.circle.fill color=red work=done priority=x")
    assert st == {"key": "program_status", "text": "claude-code · 완료", "icon": "checkmark.circle.fill", "work": "done"}
    assert parse_status_line("not a status") is None
    assert parse_status_line("  BAD KEY=x") is None


def test_notification_line_split_from_both_ends():
    line = ("0:AAAA-1|WS-1|SF-1|unread|Claude Code|Waiting|본문에 | 파이프가 | 있음 token=abcdefghijklmnop1234"
            "|2026-11-26T10:00:00Z|pct:제목 | 파이프")
    n = parse_notification_line(line)
    assert n["id"] == "AAAA-1" and n["workspace"] == "WS-1" and n["read"] is False
    assert n["title"] == "Waiting"
    assert n["body"].startswith("본문에 | 파이프가 | 있음") and "abcdefghijklmnop1234" not in n["body"]
    assert n["at"] == "2026-11-26T10:00:00Z"


def test_notification_line_missing_fields():
    assert parse_notification_line("") is None
    assert parse_notification_line("0:a|b|c|read|app") is None
    assert parse_notification_line("0:a|b|2026-11-26T10:00:00Z|pct:x") is None
    n = parse_notification_line("3:a|WS|S|read|App|Completed in me||2026-11-26T10:00:00.5Z|pct:")
    assert n["body"] == "" and n["read"] is True


def test_notifications_json_preferred_and_capped():
    data = [{"id": "N1", "workspace_id": "WS-1", "is_read": False, "title": "Waiting", "body": "x" * 1000,
             "created_at": "2026-11-26T10:00:00Z", "surface_id": "S", "subtitle": "", "tab_title": "t"},
            {"id": "bad"}]
    (n,) = parse_notifications(json.dumps(data))
    assert len(n["body"]) == 300 and n["workspace"] == "WS-1"
    text = "0:N2|WS-2|S|unread|Claude Code|Waiting|Claude is waiting for your input|2026-11-26T10:00:00Z|pct:t\n"
    assert parse_notifications(text)[0]["workspace"] == "WS-2"


def test_short_cwd():
    assert short_cwd("/Users/me", "/Users/me") == "~"
    assert short_cwd("/Users/me/Documents/x", "/Users/me") == "~/Documents/x"
    assert short_cwd("/Users/meow", "/Users/me") == "/Users/meow"
    assert short_cwd("", "/Users/me") == ""


def test_build_items_snapshot():
    workspaces = {
        "WS-B": {"title": "두 번째", "ref": "workspace:2", "index": 1, "selected": True, "cwd": "/Users/me/b"},
        "WS-A": {"title": "첫 번째", "ref": "workspace:1", "index": 0, "cwd": "/Users/me"},
        "WS-C": {"title": "새 세션", "ref": "workspace:3", "index": 2, "cwd": "/Users/me/git/new"},
    }
    sidebars = {"WS-A": parse_sidebar_state(SIDEBAR)}
    notes = [
        {"id": "1", "workspace": "WS-A", "read": True, "title": "Completed", "body": "old", "at": "2026-11-26T09:00:00Z"},
        {"id": "2", "workspace": "WS-A", "read": False, "title": "Waiting", "body": "Claude is waiting for your input", "at": "2026-11-26T10:00:00Z"},
        {"id": "3", "workspace": "WS-A", "read": False, "title": "Waiting", "body": "again", "at": "2026-11-26T09:30:00Z"},
    ]
    sessions = [
        {"id": "s-old-live", "workspace": "WS-A", "pidExists": True, "updated": "2026-11-26T08:00:00Z"},
        {"id": "s-new-dead", "workspace": "WS-A", "pidExists": False, "updated": "2026-11-26T11:00:00Z"},
        {"id": "s-new-live", "workspace": "WS-A", "pidExists": True, "updated": "2026-11-26T10:00:00Z"},
        {"id": "s-starting", "workspaceRef": "workspace:3", "pidExists": True, "updated": "2026-11-26T12:00:00Z"},
    ]
    a, b, c = build_items(workspaces, sidebars, notes, sessions, trust_refs=["workspace:3"], home="/Users/me")
    assert [a["id"], b["id"], c["id"]] == ["WS-A", "WS-B", "WS-C"]  # sidebar order
    assert a["cwd"] == "~/Documents/git/알파 프로젝트"  # sidebar-state cwd wins, shortened
    assert a["gitBranch"] == "feat/사이드바" and a["unread"] == 2
    assert a["latestNotification"] == {"title": "Waiting", "body": "Claude is waiting for your input", "at": "2026-11-26T10:00:00Z"}
    assert [s["id"] for s in a["sessions"]] == ["s-new-live", "s-old-live", "s-new-dead"]
    assert a["primarySessionId"] == "s-new-live"
    assert b["selected"] is True and b["cwd"] == "~/b" and b["sessions"] == [] and "primarySessionId" not in b
    assert b["statuses"] == [] and b["unread"] == 0 and "latestNotification" not in b
    assert c["statuses"][0]["icon"] == "bell.fill" and c["primarySessionId"] == "s-starting"
    assert set(a) <= {"id", "ref", "title", "index", "selected", "pinned", "cwd", "statuses", "unread", "sessions",
                      "gitBranch", "latestNotification", "primarySessionId"}


def test_snapshot_diffing_is_value_equality():
    ws = {"W": {"title": "t", "ref": "workspace:1", "index": 0}}
    one = build_items(ws, {}, [], [], home="/h")
    assert one == build_items(ws, {}, [], [], home="/h")  # unchanged → runner sends nothing
    assert one != build_items(ws, {}, [{"id": "n", "workspace": "W", "read": False, "title": "x", "body": "", "at": "1"}], [], home="/h")


def test_runner_sends_workspaces_only_when_changed(tmp_path, monkeypatch):
    import asyncio

    from sodarun import client as client_mod
    from sodarun.client import Runner
    from sodarun.config import RunnerConfig

    snaps = [[{"id": "W", "title": "a"}], [{"id": "W", "title": "a"}], [{"id": "W", "title": "b"}]]

    async def fake_snapshot(_cmux, _ws, _sessions, _trust=()):
        return snaps.pop(0), 0.05

    monkeypatch.setattr(client_mod.sidebar, "snapshot", fake_snapshot)
    r = Runner(RunnerConfig("wss://x/r", "t" * 40, state_dir=tmp_path, audit_log=tmp_path / "a.jsonl"))
    r.workspaces = {}
    sent = []

    async def capture(text):
        sent.append(json.loads(text))

    r.send = capture  # type: ignore[method-assign]

    async def go():
        for _ in range(3):
            await r.refresh_sidebar("cmux")

    asyncio.run(go())
    assert [m["items"][0]["title"] for m in sent] == ["a", "b"]
    assert sent[0]["type"] == "workspaces" and r.sidebar_seconds == 0.05
