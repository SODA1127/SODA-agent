import json
import os

from sodarun.protocol import (
    MAX_FRAME_BYTES, parse_hub_message, transcript_frames,
)
from sodarun.tail import TranscriptTail


def write(path, lines, mode="w"):
    with open(path, mode) as f:
        f.write("".join(f"{line}\n" for line in lines))


def test_backlog_last_n_and_since(tmp_path):
    p = tmp_path / "s.jsonl"
    write(p, [f'{{"n":{i}}}' for i in range(1, 301)])
    t = TranscriptTail(p)
    reset, lines = t.backlog(None)
    assert not reset and len(lines) == 200 and lines[0] == (101, b'{"n":101}') and lines[-1][0] == 300
    assert t.lines == 300
    reset, lines = TranscriptTail(p).backlog(295)
    assert not reset and [n for n, _ in lines] == [296, 297, 298, 299, 300]
    reset, lines = TranscriptTail(p).backlog(10, max_lines=3)
    assert [n for n, _ in lines] == [298, 299, 300]


def test_append_and_partial_line(tmp_path):
    p = tmp_path / "s.jsonl"
    write(p, ["a", "b"])
    with open(p, "a") as f:
        f.write('{"partial":')  # writer is mid-line
    t = TranscriptTail(p)
    _, lines = t.backlog(None)
    assert [n for n, _ in lines] == [1, 2]
    assert t.poll() == ("ok", [])
    with open(p, "a") as f:
        f.write(' true}\n{"next"')
    assert t.poll() == ("ok", [(3, b'{"partial": true}')])
    with open(p, "a") as f:
        f.write(":1}\n")
    assert t.poll() == ("ok", [(4, b'{"next":1}')])
    assert t.poll() == ("ok", [])


def test_truncate_resets(tmp_path):
    p = tmp_path / "s.jsonl"
    write(p, ["a", "b", "c"])
    t = TranscriptTail(p)
    t.backlog(None)
    write(p, ["x"])  # truncated and rewritten
    status, lines = t.poll()
    assert status == "reset" and lines == [(1, b"x")]
    write(p, ["y"], mode="a")
    assert t.poll() == ("ok", [(2, b"y")])


def test_rotation_resets(tmp_path):
    p = tmp_path / "s.jsonl"
    write(p, ["a", "b", "c", "d"])
    t = TranscriptTail(p)
    t.backlog(None)
    os.rename(p, tmp_path / "old.jsonl")
    assert t.poll() == ("missing", [])
    write(p, ["new1", "new2", "new3", "new4", "new5"])  # bigger than before, new inode
    status, lines = t.poll()
    assert status == "reset" and [n for n, _ in lines] == [1, 2, 3, 4, 5]


def test_since_past_the_end_means_reset(tmp_path):
    p = tmp_path / "s.jsonl"
    write(p, ["a", "b"])
    reset, lines = TranscriptTail(p).backlog(50)
    assert reset and [n for n, _ in lines] == [1, 2]


def test_transcript_frames_split_and_flags():
    events = [{"seq": i, "sub": 0, "kind": "message", "role": "user", "text": "x" * 1000} for i in range(1, 101)]
    frames = transcript_frames("sid", events, 140, reset=True, backlog=True, target_bytes=10_000)
    msgs = [json.loads(f) for f in frames]
    assert len(msgs) > 5 and all(len(f.encode()) < 12_000 for f in frames)
    assert msgs[0]["reset"] is True and all("reset" not in m for m in msgs[1:])
    assert all(m["backlog"] for m in msgs)
    assert [e["seq"] for m in msgs for e in m["events"]] == list(range(1, 101))
    assert msgs[-1]["cursor"] == 140 and msgs[0]["cursor"] == msgs[0]["events"][-1]["seq"]
    # An empty backlog still answers the subscribe.
    assert json.loads(transcript_frames("sid", [], 7, backlog=True)[0]) == {
        "type": "transcript", "sessionId": "sid", "events": [], "cursor": 7, "backlog": True}


def test_parse_hub_message():
    sid = "11111111-aaaa-4bbb-8ccc-000000000001"
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": sid, "since": 12})) == {
        "type": "subscribe", "sessionId": sid, "since": 12}
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": sid})) == {"type": "subscribe", "sessionId": sid}
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": sid, "since": -1}))["type"] == "subscribe"
    assert "since" not in parse_hub_message(json.dumps({"type": "subscribe", "sessionId": sid, "since": True}))
    assert parse_hub_message(json.dumps({"type": "unsubscribe", "sessionId": sid}))["type"] == "unsubscribe"
    assert parse_hub_message('{"type":"pong"}') == {"type": "pong"}
    assert parse_hub_message(json.dumps({"type": "subscribe", "sessionId": "../x"})) is None
    assert parse_hub_message(json.dumps({"type": "exec", "cmd": "rm -rf /"})) is None
    assert parse_hub_message("not json") is None
    assert parse_hub_message("x" * (MAX_FRAME_BYTES + 1)) is None
