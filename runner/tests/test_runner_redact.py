from sodarun.redact import (
    REDACTED,
    TOOL_INPUT_MAX_BYTES,
    cut_edges,
    cut_head,
    redact_args,
    redact_secrets,
    safe_text,
    tool_input_summary,
)

# Synthetic secrets only.
SAMPLES = {
    "anthropic": "key sk-ant-api03-AbCdEfGh12345678 end",
    "openai": "OPENAI sk-proj_ABCDEFGH1234 end",
    "github": "ghp_0123456789abcdefABCDEF here",
    "github_pat": "github_pat_11AAAAAAA0123456789_abcdefXYZ",
    "slack": "xoxb-1234-5678-abcdefgh",
    "aws": "AKIAABCDEFGHIJKLMNOP",
    "bearer": "Authorization: Bearer abc.def-ghi_jkl",
    "kv": "curl 'https://x/y?api_key=12345&token=abcdef' password=\"p a s s\" MY_SECRET='zz'",
    "userinfo": "git clone https://alice:hunter2@github.com/org/repo.git",
}


def test_every_pattern_is_redacted():
    out = {k: redact_secrets(v) for k, v in SAMPLES.items()}
    assert "AbCdEfGh12345678" not in out["anthropic"]
    assert "ABCDEFGH1234" not in out["openai"]
    assert "0123456789abcdef" not in out["github"]
    assert "abcdefXYZ" not in out["github_pat"]
    assert "abcdefgh" not in out["slack"]
    assert "AKIA" not in out["aws"]
    assert out["bearer"] == f"Authorization: Bearer {REDACTED}"
    assert "12345" not in out["kv"] and "abcdef" not in out["kv"] and "p a s s" not in out["kv"] and "zz" not in out["kv"]
    assert f"api_key={REDACTED}" in out["kv"] and f"MY_SECRET={REDACTED}" in out["kv"]
    assert out["userinfo"] == f"git clone https://{REDACTED}@github.com/org/repo.git"


def test_plain_text_is_untouched():
    text = "ls -la ~/projects && echo 'sk- is a prefix' && open https://example.com/path"
    assert redact_secrets(text) == text


def test_redact_args_blanks_secret_keys_and_scans_strings():
    out = redact_args({"api_key": "plain", "nested": {"Authorization": "x", "cmd": "echo ghp_0123456789abcdefABCD"},
                       "list": ["token=abc"], "n": 3})
    assert out["api_key"] == REDACTED
    assert out["nested"]["Authorization"] == REDACTED
    assert REDACTED in out["nested"]["cmd"]
    assert out["list"] == [f"token={REDACTED}"]
    assert out["n"] == 3


def test_tool_input_summary_prefers_the_main_argument_and_caps_2kib():
    assert tool_input_summary({"command": "export TOKEN=abc && ls", "description": "x"}) == f"export TOKEN={REDACTED} && ls"
    assert tool_input_summary({"file_path": "/tmp/a.txt", "old_string": "a"}) == "/tmp/a.txt"
    assert tool_input_summary({"a": 1, "password": "pw"}) == f'{{"a":1,"password":"{REDACTED}"}}'
    long = tool_input_summary({"command": "x" * 10_000})
    assert len(long.encode()) <= TOOL_INPUT_MAX_BYTES and long.endswith("…")


def test_cut_edges_keeps_head_and_tail_without_splitting_utf8():
    text = "가" * 5000  # 3 bytes each
    out = cut_edges(text, 4096)
    head, _, tail = out.partition("\n… (")
    assert len(head.encode()) <= 4096 and len(tail.split(") …\n")[1].encode()) <= 4096
    assert "bytes omitted" in out
    assert cut_edges("short", 4096) == "short"
    assert cut_head("가나다", 7) == "가…"


def test_safe_text_redacts_before_cutting_and_handles_huge_input():
    secret = "sk-ant-api03-ZZZZZZZZZZZZZZZZ"
    # The secret straddles the 4 KiB cut: cutting first would leak its start.
    text = "a" * 4070 + " " + secret + " " + "b" * 10_000
    out = safe_text(text, 4096)
    assert "ZZZZ" not in out and "sk-ant-api03" not in out
    huge = secret + " " + "x" * 2_000_000 + " " + secret
    out = safe_text(huge, 4096)
    assert "ZZZZ" not in out and len(out.encode()) < 9000
