"""Subagent sub-sessions: id form, safe path resolution, sidechain mapping. Synthetic files only."""

import json
import os

from sodarun.client import Runner, is_sub, map_lines
from sodarun.config import RunnerConfig
from sodarun.protocol import parse_hub_message
from sodarun.subagents import split_stream_id, subagent_stream_id, subagent_transcript
from sodarun.tail import TranscriptTail
from sodarun.transcript import map_line

SID = "11111111-aaaa-4bbb-8ccc-000000000001"
AGENT = "a0123456789abcdef"
TS = "2026-11-26T09:00:00.000Z"


def side(kind, content, **extra):
    return {"type": kind, "isSidechain": True, "agentId": AGENT, "sessionId": SID, "timestamp": TS,
            "message": {"role": kind, "content": content}, **extra}


def make_tree(tmp_path):
    proj = tmp_path / "projects" / "-Users-me"
    (proj / SID / "subagents").mkdir(parents=True)
    parent = proj / f"{SID}.jsonl"
    parent.write_text('{"type":"user","message":{"role":"user","content":"hi"}}\n')
    sub = proj / SID / "subagents" / f"agent-{AGENT}.jsonl"
    lines = [
        side("user", "Look at the repo layout"),
        side("assistant", [{"type": "thinking", "thinking": "private"},
                           {"type": "tool_use", "id": "toolu_s1", "name": "Bash", "input": {"command": "ls"}}]),
        side("user", [{"type": "tool_result", "tool_use_id": "toolu_s1", "content": "README.md\nsrc", "is_error": False}]),
        side("assistant", [{"type": "text", "text": "Done. token=abc123 was in .env"}]),
        {"type": "api-request", "agentId": AGENT},
    ]
    sub.write_text("".join(json.dumps(o) + "\n" for o in lines))
    (proj / SID / "subagents" / f"agent-{AGENT}.meta.json").write_text('{"agentType":"Explore","description":"d"}')
    return proj, parent, sub


def test_stream_ids():
    sid = subagent_stream_id(SID, AGENT)
    assert sid == f"{SID}.agent.{AGENT}" and split_stream_id(sid) == (SID, AGENT) and is_sub(sid)
    assert split_stream_id(SID) == (SID, None) and not is_sub(SID)
    for bad in (f"{SID}.agent.../x", f"{SID}.agent.XYZ", f"{SID}.agent.", f"{SID}.agent.{AGENT}/x", f"{SID}:agent:{AGENT}",
                f"../{SID}.agent.{AGENT}", f"{SID}.agent.abc"):
        assert split_stream_id(bad) is None, bad


def test_resolves_only_inside_the_parents_subagents_folder(tmp_path):
    proj, parent, sub = make_tree(tmp_path)
    assert subagent_transcript(parent, AGENT) == sub.resolve()
    assert subagent_transcript(parent, "a0000000000000000") is None  # no such file
    for bad in ("../../x", "ABCDEF0123", "a01/../x", "", "a" * 41, f"{AGENT}.jsonl"):
        assert subagent_transcript(parent, bad) is None, bad


def test_refuses_symlinks(tmp_path):
    proj, parent, sub = make_tree(tmp_path)
    outside = tmp_path / "secret.jsonl"
    outside.write_text('{"type":"user","message":{"role":"user","content":"secret"}}\n')
    link = proj / SID / "subagents" / "agent-bbbbbbbbbbbbbbbb.jsonl"
    os.symlink(outside, link)
    assert subagent_transcript(parent, "bbbbbbbbbbbbbbbb") is None
    # A symlinked subagents/ folder, even one that points at real transcripts, is refused.
    other = tmp_path / "elsewhere" / "subagents"
    other.mkdir(parents=True)
    (other / "agent-cccccccccccccccc.jsonl").write_text("{}\n")
    sid2 = "22222222-aaaa-4bbb-8ccc-000000000002"
    (proj / f"{sid2}.jsonl").write_text("{}\n")
    (proj / sid2).mkdir()
    os.symlink(other, proj / sid2 / "subagents")
    assert subagent_transcript(proj / f"{sid2}.jsonl", "cccccccccccccccc") is None
    # A symlinked session folder too.
    sid3 = "33333333-aaaa-4bbb-8ccc-000000000003"
    (proj / f"{sid3}.jsonl").write_text("{}\n")
    os.symlink(other.parent, proj / sid3)
    assert subagent_transcript(proj / f"{sid3}.jsonl", "cccccccccccccccc") is None


def test_maps_a_subagent_transcript(tmp_path):
    _, _, sub = make_tree(tmp_path)
    _, lines = TranscriptTail(sub).backlog(None)
    assert map_lines(lines) == []  # a parent never shows sidechain lines
    events = map_lines(lines, sidechain=True)
    assert [(e["seq"], e["kind"]) for e in events] == [(1, "message"), (2, "tool_call"), (3, "tool_result"), (4, "message")]
    assert events[0]["role"] == "user" and events[0]["text"] == "Look at the repo layout"
    assert "private" not in json.dumps(events)  # thinking stays out
    assert "abc123" not in events[3]["text"]  # redacted like any chat


def test_agent_result_carries_the_agent_id():
    line = {"type": "user", "timestamp": TS, "toolUseResult": {"status": "completed", "agentId": AGENT},
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_a", "content": "report"}]}}
    assert map_line(1, line)[0]["agentId"] == AGENT
    line["toolUseResult"]["agentId"] = "../../etc"
    assert "agentId" not in map_line(1, line)[0]


def test_protocol_accepts_sub_ids_for_reading_only():
    sid = f"{SID}.agent.{AGENT}"
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": sid, "since": 3})) == {
        "type": "subscribe", "sessionId": sid, "since": 3}
    assert parse_hub_message(json.dumps({"type": "unsubscribe", "sessionId": sid}))
    assert parse_hub_message(json.dumps({"type": "history", "reqId": "req-0001", "sessionId": sid, "beforeSeq": 10,
                                         "limit": 50}))
    for t, extra in (("send_message", {"text": "x"}), ("trust_folder", {}), ("close_session", {})):
        assert parse_hub_message(json.dumps({"type": t, "reqId": "req-0002", "sessionId": sid, **extra})) is None, t
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": f"{SID}.agent.../x"})) is None


def test_runner_knows_sub_sessions_of_listed_sessions(tmp_path):
    proj, parent, sub = make_tree(tmp_path)
    cfg = RunnerConfig("ws://127.0.0.1:1/runner/connect", "k" * 40, roots=(str(tmp_path / "roots"),),
                       socket=tmp_path / "r.sock", state_dir=tmp_path / "state", audit_log=tmp_path / "audit.jsonl",
                       disable_file=tmp_path / "remote.disabled")
    runner = Runner(cfg, projects_dir=tmp_path / "projects")
    runner.sessions = [{"id": SID, "agent": "claude", "cwd": "/x", "updated": TS, "pidExists": True}]
    sid = f"{SID}.agent.{AGENT}"
    assert runner.known(sid) and runner.transcript_of(sid) == sub.resolve()
    assert runner.transcript_of(SID) == parent
    assert not runner.known(f"99999999-aaaa-4bbb-8ccc-000000000009.agent.{AGENT}")
    assert runner.transcript_of(f"{SID}.agent.ffffffffffffffff") is None
