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
