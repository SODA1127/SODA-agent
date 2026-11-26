"""Older pages: offset index, truncation, partial lines, hasMore, size split, frames, validation."""

import json
import os

from sodarun.client import map_lines
from sodarun.history import LineIndex, history_page
from sodarun.protocol import history_frames, parse_hub_message
from sodarun.redact import REDACTED

SID = "30e0516d-b86d-4f49-b045-35a9a3405911"


def line(i, text=None):
    return json.dumps({"type": "assistant", "timestamp": "2026-11-26T09:00:00Z",
                       "message": {"role": "assistant", "content": [{"type": "text", "text": text or f"m{i}"}]}}) + "\n"


def write(path, n, start=1):
    with open(path, "a") as f:
        for i in range(start, start + n):
            f.write(line(i))


def test_index_is_built_once_extended_on_append_and_rebuilt_on_truncation(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, 5)
    with open(p, "a") as f:
        f.write('{"partial')  # no newline yet
    idx = LineIndex(p)
    idx.refresh()
    assert idx.count == 5 and idx.builds == 1
    assert [n for n, _ in idx.read(2, 4)] == [2, 3, 4]
    assert json.loads(idx.read(5, 5)[0][1])["message"]["content"][0]["text"] == "m5"
    with open(p, "a") as f:
        f.write('": 1}\n')
    write(p, 3, start=7)
    idx.refresh()
    assert idx.count == 9 and idx.builds == 1  # extended, not rebuilt
    assert idx.read(9, 9)[0][1].endswith(b"}")
    # Truncated (smaller than indexed): rebuilt.
    p.write_text(line(1) + line(2))
    idx.refresh()
    assert idx.count == 2 and idx.builds == 2
    # Replaced by another file (new inode) of a bigger size: rebuilt too.
    q = tmp_path / "new.jsonl"
    write(q, 12)
    os.replace(q, p)
    idx.refresh()
    assert idx.count == 12 and idx.builds == 3
    assert idx.read(0, 3) == [] and idx.read(5, 13) == []


def test_pages_walk_back_to_the_start(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, 450)
    idx = LineIndex(p)
    before, pages = 10**9, []
    while True:
        page = history_page(p, before, 200, map_lines, index=idx)
        pages.append((page.from_seq, page.to_seq, len(page.events), page.has_more))
        if not page.has_more:
            break
        before = page.from_seq
    assert pages == [(251, 450, 200, True), (51, 250, 200, True), (1, 50, 50, False)]
    assert idx.builds == 1
    assert history_page(p, 1, 200, map_lines, index=idx).events == []
    assert history_page(p, 10, 500, map_lines, index=idx).from_seq == 1  # limit capped at 200, before 10 → 1..9


def test_page_after_truncation_counts_from_the_new_end(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, 300)
    idx = LineIndex(p)
    assert history_page(p, 250, 100, map_lines, index=idx).to_seq == 249
    p.write_text("".join(line(i) for i in range(1, 41)))
    page = history_page(p, 250, 100, map_lines, index=idx)
    assert (page.from_seq, page.to_seq, page.has_more) == (1, 40, False)


def test_same_mapping_and_redaction_as_live(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text(line(1, "key sk-ant-api03-SECRETSECRETSECRET") + '{"type":"system","x":1}\n' + "not json\n" + line(4))
    page = history_page(p, 99, 200, map_lines, index=LineIndex(p))
    assert [e["seq"] for e in page.events] == [1, 4]
    assert REDACTED in page.events[0]["text"] and "SECRETSECRET" not in json.dumps(page.events)


def test_too_big_page_is_cut_at_whole_lines_and_never_empty(tmp_path):
    p = tmp_path / "t.jsonl"
    with open(p, "w") as f:
        for i in range(1, 21):
            f.write(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"a{i}", "content": "x" * 3000},
                {"type": "tool_result", "tool_use_id": f"b{i}", "content": "y" * 3000}]}}) + "\n")
    idx = LineIndex(p)
    page = history_page(p, 21, 200, map_lines, max_bytes=20_000, index=idx)
    assert page.has_more and page.from_seq > 1 and page.to_seq == 20
    seqs = [e["seq"] for e in page.events]
    assert all(seqs.count(s) == 2 for s in set(seqs))  # both events of each line, or none
    assert sum(len(json.dumps(e)) for e in page.events) <= 20_000
    tiny = history_page(p, 21, 200, map_lines, max_bytes=10, index=idx)
    assert {e["seq"] for e in tiny.events} == {20} and tiny.from_seq == 20 and tiny.has_more
    # Paging on from the cut reaches the start.
    before, n = page.from_seq, 0
    while before > 1:
        before = history_page(p, before, 200, map_lines, max_bytes=20_000, index=idx).from_seq
        n += 1
    assert n >= 2


def test_history_frames_and_hub_message_validation():
    events = [{"seq": i, "sub": 0, "kind": "message", "role": "assistant", "text": "z" * 500} for i in range(1, 30)]
    frames = [json.loads(f) for f in history_frames(SID, "r" * 8, events, from_seq=1, to_seq=29, has_more=False,
                                                     target_bytes=4000)]
    assert len(frames) > 1 and [f["final"] for f in frames].count(True) == 1 and frames[-1]["final"]
    assert all(f["history"] and f["reqId"] == "r" * 8 and f["fromSeq"] == 1 and f["hasMore"] is False for f in frames)
    assert sum(len(f["events"]) for f in frames) == 29
    empty = json.loads(history_frames(SID, "r" * 8, [], from_seq=1, to_seq=0, has_more=False, error="no_transcript")[0])
    assert empty["final"] and empty["error"] == "no_transcript" and empty["events"] == []
    ok = {"type": "history", "reqId": "r" * 8, "sessionId": SID, "beforeSeq": 120, "limit": 200}
    assert parse_hub_message(json.dumps(ok)) == ok
    for bad in ({"limit": 201}, {"limit": 0}, {"beforeSeq": 0}, {"beforeSeq": "9"}, {"sessionId": "../x"}):
        assert parse_hub_message(json.dumps({**ok, **bad})) is None


def _runner(tmp_path, sessions):
    from sodarun.client import Runner
    from sodarun.config import RunnerConfig
    cfg = RunnerConfig("ws://127.0.0.1:9/runner/connect", "t" * 40, roots=(str(tmp_path),), socket=tmp_path / "s.sock",
                       state_dir=tmp_path / "state", audit_log=tmp_path / "audit.jsonl",
                       disable_file=tmp_path / "remote.disabled")
    r = Runner(cfg, projects_dir=tmp_path / "projects")
    r.sessions = sessions
    sent = []

    class WS:
        async def send(self, text):
            sent.append(json.loads(text))
    r.ws = WS()
    return r, sent


def test_runner_answers_every_history_request_and_logs_no_content(tmp_path, caplog, monkeypatch):
    import asyncio
    import logging
    import sodarun.client as client
    (tmp_path / "projects" / "-p").mkdir(parents=True)
    p = tmp_path / "projects" / "-p" / f"{SID}.jsonl"
    write(p, 30)
    r, sent = _runner(tmp_path, [{"id": SID, "cwd": "/x", "pidExists": True}])
    caplog.set_level(logging.INFO, logger="soda-runner")
    msg = {"type": "history", "reqId": "r" * 8, "sessionId": SID, "beforeSeq": 25, "limit": 200}
    asyncio.run(r.history(msg))
    assert sent[-1]["final"] and sent[-1]["fromSeq"] == 1 and sent[-1]["toSeq"] == 24 and len(sent[-1]["events"]) == 24
    line = [rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("history ")][-1]
    assert SID in line and "before=25" in line and "lines 1-24" in line and "m1" not in line
    # A crash while reading still answers (final, with an error), so the console never waits.
    monkeypatch.setattr(client, "history_page", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    asyncio.run(r.history(msg))
    assert sent[-1]["final"] and sent[-1]["error"] == "read_failed" and sent[-1]["events"] == []
    # Unknown session: answered too.
    asyncio.run(r.history({**msg, "sessionId": "11111111-2222-4333-8444-555555555555"}))
    assert sent[-1]["error"] == "no_transcript" and sent[-1]["final"]
