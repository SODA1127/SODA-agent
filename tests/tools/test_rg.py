from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from core.tools import rg as rg_mod
from core.tools.base import ToolContext
from core.tools.rg import MAX_RG_CONTEXT, MAX_RG_LINES, MAX_RG_OUTPUT_BYTES, RG_TIMEOUT_S, RgTool

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("import os\nTOKEN_X = 1\n")
    (ws / "b.txt").write_text("token_x in text\n")
    (ws / "sub").mkdir()
    (ws / "sub" / "c.py").write_text("print(TOKEN_X)\n")
    return ToolContext(cwd=ws.resolve(), max_result_bytes=1 << 20)


def test_limits():
    assert RG_TIMEOUT_S == 30
    assert MAX_RG_OUTPUT_BYTES == 50 * 1024
    assert MAX_RG_LINES == 2000
    assert MAX_RG_CONTEXT == 100
    t = RgTool()
    assert t.name == "rg" and t.read_only is True
    assert t.input_schema["required"] == ["pattern"]


@needs_rg
def test_matches_with_line_numbers(ctx: ToolContext):
    r = RgTool().run({"pattern": "TOKEN_X"}, ctx)
    assert r.ok, r.text
    assert "a.py:2:TOKEN_X = 1" in r.text
    assert "sub/c.py:1:" in r.text
    assert "b.txt" not in r.text


@needs_rg
def test_ignore_case(ctx: ToolContext):
    r = RgTool().run({"pattern": "TOKEN_X", "ignore_case": True}, ctx)
    assert "b.txt" in r.text


@needs_rg
def test_no_matches(ctx: ToolContext):
    r = RgTool().run({"pattern": "nothing_here_zzz"}, ctx)
    assert r.ok
    assert r.text == "no matches"


@needs_rg
def test_glob_filter(ctx: ToolContext):
    r = RgTool().run({"pattern": "TOKEN_X", "glob": "sub/**"}, ctx)
    assert r.ok
    assert "sub/c.py" in r.text
    assert "a.py:" not in r.text.replace("sub/c.py", "")


@needs_rg
def test_subpath(ctx: ToolContext):
    r = RgTool().run({"pattern": "TOKEN_X", "path": "sub"}, ctx)
    assert r.ok
    assert "c.py" in r.text and "a.py" not in r.text


@needs_rg
def test_pattern_starting_with_dash(ctx: ToolContext):
    (ctx.cwd / "d.txt").write_text("--flag\n")
    r = RgTool().run({"pattern": "--flag"}, ctx)
    assert r.ok
    assert "d.txt:1:--flag" in r.text


@needs_rg
def test_context_clamped(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rg_mod, "MAX_RG_CONTEXT", 1)
    (ctx.cwd / "ctx.txt").write_text("".join(f"L{i}\n" for i in range(1, 11)).replace("L5", "HIT"))
    r = RgTool().run({"pattern": "HIT", "path": "ctx.txt", "context": 10_000}, ctx)
    assert r.ok
    assert "L4" in r.text and "L6" in r.text
    assert "L3" not in r.text and "L7" not in r.text


@needs_rg
def test_bad_regex_fails(ctx: ToolContext):
    r = RgTool().run({"pattern": "("}, ctx)
    assert not r.ok


@needs_rg
def test_line_cap(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rg_mod, "MAX_RG_LINES", 3)
    (ctx.cwd / "many.txt").write_text("hit\n" * 50)
    r = RgTool().run({"pattern": "hit"}, ctx)
    assert r.ok
    lines = r.text.splitlines()
    assert len(lines) == 4
    assert "truncated" in lines[-1]


def test_escape_rejected(ctx: ToolContext):
    r = RgTool().run({"pattern": "x", "path": "../"}, ctx)
    assert not r.ok
    assert "escapes" in r.text


def test_rg_missing(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rg_mod.shutil, "which", lambda name: None)
    r = RgTool().run({"pattern": "x"}, ctx)
    assert not r.ok
    assert "not installed" in r.text


@needs_rg
def test_empty_workspace_is_no_matches(tmp_path: Path):
    ws = tmp_path / "empty"
    ws.mkdir()
    r = RgTool().run({"pattern": "x"}, ToolContext(cwd=ws.resolve()))
    assert r.ok
    assert r.text == "no matches"


@needs_rg
def test_glob_matching_nothing_is_no_matches(ctx: ToolContext):
    r = RgTool().run({"pattern": "x", "glob": "*.nothing"}, ctx)
    assert r.ok
    assert r.text == "no matches"


@needs_rg
def test_output_capture_is_bounded(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rg_mod, "MAX_RG_OUTPUT_BYTES", 200)
    (ctx.cwd / "many.txt").write_text("hit\n" * 5000)
    r = RgTool().run({"pattern": "hit"}, ctx)
    assert r.ok
    assert "output capture stopped at 200 bytes" in r.text
    assert len(r.text.encode()) < 400


@needs_rg
def test_does_not_buffer_whole_output(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    def boom(*a, **kw):
        raise AssertionError("subprocess.run buffers unbounded output")

    monkeypatch.setattr(rg_mod.subprocess, "run", boom)
    assert RgTool().run({"pattern": "TOKEN_X"}, ctx).ok
