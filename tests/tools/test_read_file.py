from __future__ import annotations

from pathlib import Path

import pytest

from core.tools import read_file as rf_mod
from core.tools.base import ToolContext
from core.tools.read_file import DEFAULT_READ_LIMIT, ReadFileTool


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(cwd=ws.resolve(), max_result_bytes=1 << 20)


def _write_lines(p: Path, n: int) -> None:
    p.write_text("".join(f"line{i}\n" for i in range(1, n + 1)))


def test_meta():
    t = ReadFileTool()
    assert t.name == "read_file"
    assert t.read_only is True
    assert t.input_schema["type"] == "object"
    assert "path" in t.input_schema["required"]
    assert DEFAULT_READ_LIMIT == 2000


def test_reads_with_line_numbers(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 3)
    r = ReadFileTool().run({"path": "f.txt"}, ctx)
    assert r.ok
    assert r.text == "1\tline1\n2\tline2\n3\tline3"


def test_offset_and_limit(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 10)
    r = ReadFileTool().run({"path": "f.txt", "offset": 4, "limit": 3}, ctx)
    assert r.ok
    lines = r.text.splitlines()
    assert lines[:3] == ["4\tline4", "5\tline5", "6\tline6"]
    assert lines[-1] == "[... more lines; use offset=7]"


def test_limit_reaching_exact_end_has_no_more_marker(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 5)
    r = ReadFileTool().run({"path": "f.txt", "offset": 3, "limit": 3}, ctx)
    assert r.ok
    assert "more lines" not in r.text
    assert r.text.splitlines()[-1] == "5\tline5"


def test_default_limit_2000(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 2005)
    r = ReadFileTool().run({"path": "f.txt"}, ctx)
    assert r.ok
    lines = r.text.splitlines()
    assert lines[1999] == "2000\tline2000"
    assert lines[-1] == "[... more lines; use offset=2001]"


def test_offset_past_end_fails(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 3)
    r = ReadFileTool().run({"path": "f.txt", "offset": 10}, ctx)
    assert not r.ok


def test_bad_offset_fails(ctx: ToolContext):
    _write_lines(ctx.cwd / "f.txt", 3)
    assert not ReadFileTool().run({"path": "f.txt", "offset": 0}, ctx).ok
    assert not ReadFileTool().run({"path": "f.txt", "limit": 0}, ctx).ok


def test_empty_file(ctx: ToolContext):
    (ctx.cwd / "e.txt").write_text("")
    r = ReadFileTool().run({"path": "e.txt"}, ctx)
    assert r.ok


def test_binary_rejected(ctx: ToolContext):
    (ctx.cwd / "b.bin").write_bytes(b"abc\x00def")
    r = ReadFileTool().run({"path": "b.bin"}, ctx)
    assert not r.ok
    assert "binary" in r.text


def test_too_large_rejected(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rf_mod, "MAX_FILE_BYTES", 10)
    (ctx.cwd / "big.txt").write_text("x" * 11)
    r = ReadFileTool().run({"path": "big.txt"}, ctx)
    assert not r.ok
    assert "too large" in r.text


def test_escape_rejected(ctx: ToolContext):
    (ctx.cwd.parent / "secret.txt").write_text("s")
    r = ReadFileTool().run({"path": "../secret.txt"}, ctx)
    assert not r.ok
    assert "escapes" in r.text


def test_missing_and_directory(ctx: ToolContext):
    assert not ReadFileTool().run({"path": "nope.txt"}, ctx).ok
    (ctx.cwd / "d").mkdir()
    assert not ReadFileTool().run({"path": "d"}, ctx).ok


def test_missing_path_arg(ctx: ToolContext):
    assert not ReadFileTool().run({}, ctx).ok
