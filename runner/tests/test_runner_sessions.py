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
