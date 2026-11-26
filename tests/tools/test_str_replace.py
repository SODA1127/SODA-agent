from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from core.tools import str_replace as sr_mod
from core.tools.base import ToolContext
from core.tools.str_replace import (
    HINT_SCAN_LINES,
    MAX_DIFF_BYTES,
    MAX_EDIT_INPUT_BYTES,
    StrReplaceTool,
)


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(cwd=ws.resolve(), max_result_bytes=1 << 20)


def run(ctx: ToolContext, **args):
    return StrReplaceTool().run(args, ctx)


def test_limits():
    assert MAX_EDIT_INPUT_BYTES == 1024 * 1024
    assert MAX_DIFF_BYTES == 64 * 1024
    assert HINT_SCAN_LINES == 200
    t = StrReplaceTool()
    assert t.name == "str_replace"
    assert t.read_only is False
    assert set(t.input_schema["required"]) == {"path", "old_str", "new_str"}


def test_single_replace_returns_diff(ctx: ToolContext):
    f = ctx.cwd / "a.py"
    f.write_text("def f():\n    return 1\n")
    r = run(ctx, path="a.py", old_str="return 1", new_str="return 2")
    assert r.ok, r.text
    assert f.read_text() == "def f():\n    return 2\n"
    assert "-    return 1" in r.text
    assert "+    return 2" in r.text
    assert "a.py" in r.text


def test_zero_matches_gives_whitespace_insensitive_hint(ctx: ToolContext):
    f = ctx.cwd / "a.py"
    f.write_text("x = 1\nif  x  ==  1:\n    pass\n")
    r = run(ctx, path="a.py", old_str="if x == 1:", new_str="if x == 2:")
    assert not r.ok
    assert "not found" in r.text
    assert "at lines 2;" in r.text
    assert f.read_text() == "x = 1\nif  x  ==  1:\n    pass\n"


def test_zero_matches_without_hint(ctx: ToolContext):
    (ctx.cwd / "a.txt").write_text("alpha\n")
    r = run(ctx, path="a.txt", old_str="zzz", new_str="y")
    assert not r.ok
    assert "not found" in r.text


def test_multiple_matches_fail_with_line_numbers(ctx: ToolContext):
    f = ctx.cwd / "a.txt"
    f.write_text("foo\nbar\nfoo\nbaz\nfoo\n")
    r = run(ctx, path="a.txt", old_str="foo", new_str="qux")
    assert not r.ok
    assert "3" in r.text and "1" in r.text and "5" in r.text
    assert "lines 1, 3, 5" in r.text
    assert f.read_text() == "foo\nbar\nfoo\nbaz\nfoo\n"


def test_create_new_file_with_parents(ctx: ToolContext):
    r = run(ctx, path="new/dir/n.txt", old_str="", new_str="hello\n")
    assert r.ok, r.text
    assert (ctx.cwd / "new" / "dir" / "n.txt").read_text() == "hello\n"
    assert "+hello" in r.text


def test_empty_old_str_on_existing_file_fails(ctx: ToolContext):
    (ctx.cwd / "a.txt").write_text("keep\n")
    r = run(ctx, path="a.txt", old_str="", new_str="x")
    assert not r.ok
    assert (ctx.cwd / "a.txt").read_text() == "keep\n"


def test_missing_file_with_old_str_fails(ctx: ToolContext):
    r = run(ctx, path="nope.txt", old_str="a", new_str="b")
    assert not r.ok


def test_escape_rejected(ctx: ToolContext):
    r = run(ctx, path="../evil.txt", old_str="", new_str="x")
    assert not r.ok
    assert not (ctx.cwd.parent / "evil.txt").exists()


def test_input_cap(ctx: ToolContext):
    (ctx.cwd / "a.txt").write_text("a\n")
    r = run(ctx, path="a.txt", old_str="a", new_str="b" * (MAX_EDIT_INPUT_BYTES + 1))
    assert not r.ok
    assert (ctx.cwd / "a.txt").read_text() == "a\n"


def test_diff_capped(ctx: ToolContext):
    big = "".join(f"line {i}\n" for i in range(20_000))
    r = run(ctx, path="big.txt", old_str="", new_str=big)
    assert r.ok
    assert len(r.text.encode()) <= MAX_DIFF_BYTES + 200
    assert "elided" in r.text


def test_preserves_crlf(ctx: ToolContext):
    f = ctx.cwd / "w.txt"
    f.write_bytes(b"a\r\nb\r\n")
    r = run(ctx, path="w.txt", old_str="b", new_str="c")
    assert r.ok
    assert f.read_bytes() == b"a\r\nc\r\n"


def test_binary_rejected(ctx: ToolContext):
    (ctx.cwd / "b.bin").write_bytes(b"a\x00b")
    assert not run(ctx, path="b.bin", old_str="a", new_str="c").ok


def test_preserves_file_mode(ctx: ToolContext):
    f = ctx.cwd / "run.sh"
    f.write_text("echo a\n")
    f.chmod(0o751)
    assert run(ctx, path="run.sh", old_str="a", new_str="b").ok
    assert stat.S_IMODE(f.stat().st_mode) == 0o751
    assert f.read_text() == "echo b\n"


def test_write_is_atomic(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    f = ctx.cwd / "a.txt"
    f.write_text("old\n")

    def fail(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(sr_mod.os, "replace", fail)
    r = run(ctx, path="a.txt", old_str="old", new_str="new")
    assert not r.ok
    assert f.read_text() == "old\n"
    assert sorted(os.listdir(ctx.cwd)) == ["a.txt"]  # no temp file left


def test_crlf_hint(ctx: ToolContext):
    (ctx.cwd / "w.txt").write_bytes(b"a\r\nb\r\n")
    r = run(ctx, path="w.txt", old_str="a\nb", new_str="c")
    assert not r.ok
    assert "CRLF" in r.text


def test_no_crlf_hint_for_lf_file(ctx: ToolContext):
    (ctx.cwd / "u.txt").write_text("a\nb\n")
    r = run(ctx, path="u.txt", old_str="a\nc", new_str="x")
    assert not r.ok
    assert "CRLF" not in r.text
