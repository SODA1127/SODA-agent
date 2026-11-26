import json

from sodarun.sessions import parse_sessions, parse_sessions_json, parse_sessions_text

ID1 = "11111111-aaaa-4bbb-8ccc-000000000001"
ID2 = "22222222-aaaa-4bbb-8ccc-000000000002"
ID3 = "33333333-aaaa-4bbb-8ccc-000000000003"

TEXT = f"""\
claude {ID1}  workspace=WS-1  surface=SF-1  cwd=/Users/me/projects/alpha  active_ws=yes  active_surface=yes  updated=2026-11-26T09:30:57.218Z  scratch=no  session_dir=-  fork_command=yes  fork=yes  pid_exists=yes
claude {ID2}  workspace=WS-2  surface=SF-2  cwd=/Users/me/My Projects/beta app  active_ws=no  active_surface=no  updated=2026-11-26T10:00:00.000Z  scratch=no  session_dir=-  fork_command=no  fork=no  pid_exists=no
codex {ID3}  workspace=WS-3  surface=SF-3  cwd=/Users/me/x  updated=2026-11-26T11:00:00.000Z  pid_exists=yes
warning: something unrelated
"""


def test_text_form_first_two_tokens_then_key_values():
    items = parse_sessions_text(TEXT)
    assert [i["id"] for i in items] == [ID2, ID1]  # newest first, codex dropped
    beta, alpha = items
    assert alpha == {
        "id": ID1, "agent": "claude", "cwd": "/Users/me/projects/alpha", "workspace": "WS-1", "surface": "SF-1",
        "activeWorkspace": True, "activeSurface": True, "updated": "2026-11-26T09:30:57.218Z", "pidExists": True,
    }
    assert beta["cwd"] == "/Users/me/My Projects/beta app"  # spaces survive
    assert beta["pidExists"] is False and beta["activeSurface"] is False


def test_json_form():
    data = {"sessions": [
        {"session_id": ID1, "agent": "claude", "cwd": "/Users/me/alpha", "workspace_id": "WS-1", "surface_id": "SF-1",
         "active_for_workspace": True, "active_for_surface": False, "updated_at": "2026-11-26T09:00:00Z",
         "stored_pid_exists": True, "runtime_status": "running", "launch_arguments": ["--secret-flag"]},
        {"session_id": ID3, "agent": "antigravity", "cwd": "/x", "updated_at": "2026-11-26T12:00:00Z"},
        {"session_id": "../../etc/passwd", "agent": "claude"},
    ]}
    items = parse_sessions_json(json.dumps(data))
    assert items == [{
        "id": ID1, "agent": "claude", "cwd": "/Users/me/alpha", "workspace": "WS-1", "surface": "SF-1",
        "activeWorkspace": True, "activeSurface": False, "updated": "2026-11-26T09:00:00Z", "pidExists": True,
        "status": "running",
    }]


def test_dispatch_and_garbage():
    assert parse_sessions(json.dumps({"sessions": []})) == []
    assert [i["id"] for i in parse_sessions(TEXT)] == [ID2, ID1]
    assert parse_sessions("") == []
    assert parse_sessions("{broken json") == []


def test_cwd_is_redacted_and_duplicates_dropped():
    line = f"claude {ID1}  cwd=/tmp/x?token=abc123  updated=2026-11-26T09:00:00Z  pid_exists=yes\n"
    items = parse_sessions_text(line + line)
    assert len(items) == 1 and "abc123" not in items[0]["cwd"]


# ---- workspace titles --------------------------------------------------------

from sodarun.sessions import join_titles, parse_window_ids, parse_workspaces_json  # noqa: E402

WS_JSON = json.dumps({
    "window_ref": "window:1",
    "workspaces": [
        {"id": "WS-1", "ref": "workspace:7", "title": "soda-agent 하네스 (block/buzz 참고)", "custom_title": None,
         "has_custom_title": False, "current_directory": "/Users/me/a", "description": "private notes",
         "latest_conversation_message": "secret chat", "latest_submitted_message": "my prompt",
         "listening_ports": [3000]},
        {"id": "WS-2", "ref": "workspace:8", "title": "zsh", "custom_title": "  배포   스크립트  ", "has_custom_title": True},
        {"id": "WS-3", "ref": "not a ref", "title": "token=abcdef1234567890 leak", "has_custom_title": False},
        {"id": 5, "title": "bad id"},
        "junk",
    ],
})


def test_parse_workspaces_keeps_only_title_and_ref():
    ws = parse_workspaces_json(WS_JSON)
    assert ws["WS-1"] == {"title": "soda-agent 하네스 (block/buzz 참고)", "ref": "workspace:7", "index": 9_999,
                          "selected": False, "pinned": False, "cwd": "/Users/me/a"}
    assert ws["WS-2"]["title"] == "배포 스크립트" and ws["WS-2"]["ref"] == "workspace:8"  # custom title wins, spaces folded
    assert parse_workspaces_json(json.dumps({"workspaces": [{"id": "W", "index": 3, "selected": True}]}), 2)["W"]["index"] == 20_003
    assert ws["WS-3"]["ref"] == "" and "abcdef1234567890" not in ws["WS-3"]["title"]  # redacted
    assert set(ws) == {"WS-1", "WS-2", "WS-3"}
    dumped = json.dumps(ws, ensure_ascii=False)
    for private in ("private notes", "secret chat", "my prompt", "3000"):
        assert private not in dumped


def test_parse_window_ids():
    assert parse_window_ids('[{"id":"W1","index":0},{"id":2},{}]') == ["W1"]
    assert parse_window_ids('{"windows":[{"id":"W9"}]}') == ["W9"]


def test_join_titles_uses_workspace_title_else_cwd_basename():
    items = [
        {"id": ID1, "agent": "claude", "cwd": "/Users/me/projects/alpha", "workspace": "WS-1", "updated": "b", "pidExists": True},
        {"id": ID2, "agent": "claude", "cwd": "/Users/me/projects/beta/", "workspace": "WS-404", "updated": "a", "pidExists": False},
        {"id": ID3, "agent": "claude", "cwd": "/Users/me/x", "workspace": "WS-1", "updated": "c", "pidExists": False},
    ]
    out = join_titles(items, parse_workspaces_json(WS_JSON))
    assert out[0]["title"] == "soda-agent 하네스 (block/buzz 참고)" and out[0]["workspaceRef"] == "workspace:7"
    assert out[1]["title"] == "beta" and "workspaceRef" not in out[1]
    assert out[2]["title"] == out[0]["title"]  # several sessions can share a workspace
    assert "title" not in items[0]  # input untouched
    assert join_titles(items[:1], None)[0]["title"] == "alpha"
