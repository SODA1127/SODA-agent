from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.tools import tree as tree_mod
from core.tools.base import ToolContext
from core.tools.tree import EXCLUDED_DIRS, MAX_TREE_DEPTH, MAX_TREE_LINES, TreeTool


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(cwd=ws.resolve(), max_result_bytes=1 << 20)


def test_meta():
    t = TreeTool()
    assert t.name == "tree"
    assert t.read_only is True
    assert MAX_TREE_DEPTH == 50
    assert MAX_TREE_LINES == 2000
    assert {".git", "node_modules", "__pycache__", ".soda-worktrees"} <= set(EXCLUDED_DIRS)


def test_lists_and_excludes(ctx: ToolContext):
    (ctx.cwd / "src").mkdir()
    (ctx.cwd / "src" / "main.py").write_text("")
    (ctx.cwd / "README.md").write_text("")
    for d in (".git", "node_modules", "__pycache__", ".soda-worktrees"):
        (ctx.cwd / d).mkdir()
        (ctx.cwd / d / "inner.txt").write_text("")
    r = TreeTool().run({}, ctx)
    assert r.ok
    assert "src/" in r.text
    assert "main.py" in r.text
    assert "README.md" in r.text
    for d in (".git", "node_modules", "__pycache__", ".soda-worktrees"):
        assert d not in r.text
    assert "inner.txt" not in r.text


def test_depth_limit(ctx: ToolContext):
    p = ctx.cwd
    for name in ("d1", "d2", "d3", "d4"):
        p = p / name
        p.mkdir()
    (p / "deep.txt").write_text("")
    r = TreeTool().run({"depth": 2}, ctx)
    assert r.ok
    assert "d1/" in r.text and "d2/" in r.text
    assert "d3" not in r.text
    r = TreeTool().run({"depth": 5}, ctx)
    assert "deep.txt" in r.text


def test_depth_clamped_to_max(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tree_mod, "MAX_TREE_DEPTH", 2)
    p = ctx.cwd
    for name in ("d1", "d2", "d3"):
        p = p / name
        p.mkdir()
    r = TreeTool().run({"depth": 10_000}, ctx)
    assert r.ok
    assert "d2/" in r.text
    assert "d3" not in r.text


def test_line_cap(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tree_mod, "MAX_TREE_LINES", 5)
    for i in range(20):
        (ctx.cwd / f"f{i:02}.txt").write_text("")
    r = TreeTool().run({}, ctx)
    assert r.ok
    lines = r.text.splitlines()
    assert len(lines) <= 6
    assert "truncated" in lines[-1]


def test_subpath(ctx: ToolContext):
    (ctx.cwd / "a").mkdir()
    (ctx.cwd / "a" / "x.txt").write_text("")
    (ctx.cwd / "b.txt").write_text("")
    r = TreeTool().run({"path": "a"}, ctx)
    assert r.ok
    assert "x.txt" in r.text
    assert "b.txt" not in r.text


def test_escape_rejected(ctx: ToolContext):
    r = TreeTool().run({"path": ".."}, ctx)
    assert not r.ok


def test_symlinked_dir_not_followed(ctx: ToolContext, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("")
    os.symlink(outside, ctx.cwd / "link")
    r = TreeTool().run({}, ctx)
    assert r.ok
    assert "link" in r.text
    assert "secret.txt" not in r.text


def test_not_a_directory(ctx: ToolContext):
    (ctx.cwd / "f.txt").write_text("")
    assert not TreeTool().run({"path": "f.txt"}, ctx).ok


def test_non_utf8_filename(ctx: ToolContext):
    name = os.fsencode(ctx.cwd) + b"/bad\xff.txt"
    try:
        fd = os.open(name, os.O_CREAT | os.O_WRONLY)
    except OSError:
        pytest.skip("filesystem rejects non-UTF-8 names")
    os.close(fd)
    r = TreeTool().run({}, ctx)
    assert r.ok
    r.text.encode("utf-8")
