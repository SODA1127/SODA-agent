"""JSONL mapper. Fixtures are synthetic but shaped like Claude Code transcript lines."""

import json

from sodarun.redact import REDACTED
from sodarun.transcript import IMAGE_PLACEHOLDER, find_transcript, map_line, map_raw_line

TS = "2026-11-26T09:00:00.000Z"


def user(content, **extra):
    return {"type": "user", "uuid": "u", "sessionId": "s", "timestamp": TS,
            "message": {"role": "user", "content": content}, **extra}


def assistant(*blocks):
    return {"type": "assistant", "uuid": "a", "sessionId": "s", "timestamp": TS,
            "message": {"role": "assistant", "model": "m", "content": list(blocks), "stop_reason": "tool_use"}}


def test_user_string_and_assistant_text():
    assert map_line(3, user("빌드 고쳐줘")) == [
        {"kind": "message", "role": "user", "text": "빌드 고쳐줘", "seq": 3, "sub": 0, "ts": TS}]
    assert map_line(4, assistant({"type": "text", "text": "확인할게요."})) == [
        {"kind": "message", "role": "assistant", "text": "확인할게요.", "seq": 4, "sub": 0, "ts": TS}]


def test_thinking_is_never_sent():
    line = assistant({"type": "thinking", "thinking": "private reasoning", "signature": "sig"},
                     {"type": "redacted_thinking", "data": "xx"})
    assert map_line(1, line) == []


def test_tool_use_and_tool_result():
    call = assistant({"type": "tool_use", "id": "toolu_01", "name": "Bash", "caller": {"type": "direct"},
                      "input": {"command": "npm test", "description": "run tests"}})
    assert map_line(5, call) == [
        {"kind": "tool_call", "id": "toolu_01", "name": "Bash", "input": "npm test", "seq": 5, "sub": 0, "ts": TS}]
    ok = user([{"type": "tool_result", "tool_use_id": "toolu_01", "content": "12 passed", "is_error": False}],
              toolUseResult={"stdout": "12 passed"}, sourceToolUseID="toolu_01")
    assert map_line(6, ok)[0] == {"kind": "tool_result", "id": "toolu_01", "ok": True, "text": "12 passed",
                                  "seq": 6, "sub": 0, "ts": TS}
    err = user([{"type": "tool_result", "tool_use_id": "toolu_02", "is_error": True,
                 "content": [{"type": "text", "text": "Exit code 1"}, {"type": "image", "source": {"data": "AAAA"}},
                             {"type": "tool_reference", "tool_name": "x"}]}])
    ev = map_line(7, err)[0]
    assert ev["ok"] is False and ev["text"] == f"Exit code 1\n{IMAGE_PLACEHOLDER}"
    assert "AAAA" not in json.dumps(ev)


def test_images_become_placeholders_and_texts_merge():
    line = user([{"type": "text", "text": "이 화면 봐줘"},
                 {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo"}}])
    ev = map_line(2, line)
    assert ev == [{"kind": "message", "role": "user", "text": f"이 화면 봐줘\n\n{IMAGE_PLACEHOLDER}",
                   "seq": 2, "sub": 0, "ts": TS}]


def test_meta_sidechain_compact_and_other_types_are_skipped():
    assert map_line(1, user("hook context", isMeta=True)) == []
    assert map_line(1, user("subagent prompt", isSidechain=True)) == []
    assert map_line(1, user("summary of earlier", isCompactSummary=True)) == []
    for t in ("system", "attachment", "api-request", "file-history-snapshot", "ai-title", "mode", "last-prompt"):
        assert map_line(1, {"type": t, "content": "x", "message": {"content": "x"}}) == []
    assert map_raw_line(1, b"{not json") == []
    assert map_raw_line(1, b"[1,2]") == []


def test_command_and_local_output_tags():
    cmd = user("<command-message>review</command-message>\n<command-name>/review</command-name>\n"
               "<command-args>42</command-args>")
    assert map_line(1, cmd)[0]["text"] == "/review 42"
    assert map_line(1, user("<local-command-stdout>output</local-command-stdout>")) == []
    assert map_line(1, user("<local-command-caveat>Caveat</local-command-caveat>")) == []
    assert map_line(1, user("<bash-input>git status</bash-input>"))[0]["text"] == "! git status"
    text = user([{"type": "text", "text": "질문<system-reminder>hidden context</system-reminder>"}])
    assert map_line(1, text)[0]["text"] == "질문"


def test_multiple_events_in_one_line_get_sub_indexes():
    line = user([{"type": "tool_result", "tool_use_id": "a", "content": "A"},
                 {"type": "tool_result", "tool_use_id": "b", "content": "B"}])
    assert [(e["seq"], e["sub"], e["id"]) for e in map_line(9, line)] == [(9, 0, "a"), (9, 1, "b")]


def test_every_text_field_is_redacted_and_capped():
    secret = "sk-ant-api03-SECRETSECRETSECRET"
    lines = [
        user(f"my key is {secret}"),
        assistant({"type": "text", "text": f"export GITHUB_TOKEN=ghp_abcdefghijklmnop1234 {secret}"}),
        assistant({"type": "tool_use", "id": "t1", "name": "Bash",
                   "input": {"command": f"curl -H 'Authorization: Bearer {secret}' https://u:pw@x.example"}}),
        assistant({"type": "tool_use", "id": "t2", "name": "Custom", "input": {"api_key": "plain-value", "x": 1}}),
        user([{"type": "tool_result", "tool_use_id": "t1", "content": f"token={secret}\n" + "y" * 20_000}]),
    ]
    events = [e for i, line in enumerate(lines) for e in map_line(i + 1, line)]
    blob = json.dumps(events, ensure_ascii=False)
    assert "SECRETSECRET" not in blob and "ghp_abc" not in blob and "plain-value" not in blob and ":pw@" not in blob
    assert blob.count(REDACTED) >= 5
    result = events[-1]["text"]
    assert len(result.encode()) < 2 * 4096 + 64 and "bytes omitted" in result
    assert len(events[2]["input"].encode()) <= 2048


def test_find_transcript_searches_every_project_dir(tmp_path):
    sid = "44444444-aaaa-4bbb-8ccc-000000000004"
    (tmp_path / "-Users-me-other").mkdir()
    (tmp_path / "-Users-me").mkdir()
    target = tmp_path / "-Users-me" / f"{sid}.jsonl"
    target.write_text("")
    assert find_transcript(sid, tmp_path) == target
    assert find_transcript("55555555-aaaa-4bbb-8ccc-000000000005", tmp_path) is None
