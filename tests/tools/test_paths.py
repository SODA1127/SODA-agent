from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.tools.paths import MAX_FILE_BYTES, PathEscapeError, resolve_in_workspace


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    d = tmp_path / "ws"
    d.mkdir()
    return d.resolve()


def test_max_file_bytes():
    assert MAX_FILE_BYTES == 10 * 1024 * 1024


def test_relative_path_ok(ws: Path):
    (ws / "a").mkdir()
    (ws / "a" / "b.txt").write_text("x")
    assert resolve_in_workspace("a/b.txt", ws) == ws / "a" / "b.txt"


def test_dot_is_workspace(ws: Path):
    assert resolve_in_workspace(".", ws) == ws


def test_parent_escape_rejected(ws: Path):
    with pytest.raises(PathEscapeError):
        resolve_in_workspace("../x", ws)


def test_absolute_outside_rejected(ws: Path):
    with pytest.raises(PathEscapeError):
        resolve_in_workspace("/etc/passwd", ws)


def test_absolute_inside_ok(ws: Path):
    assert resolve_in_workspace(str(ws / "f.txt"), ws) == ws / "f.txt"


def test_sibling_prefix_rejected(ws: Path):
    # /tmp/ws_evil must not pass as inside /tmp/ws
    evil = ws.parent / (ws.name + "_evil")
    evil.mkdir()
    with pytest.raises(PathEscapeError):
        resolve_in_workspace(str(evil / "x"), ws)


def test_symlink_pointing_outside_rejected(ws: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    os.symlink(outside, ws / "link")
    with pytest.raises(PathEscapeError):
        resolve_in_workspace("link/secret.txt", ws)
    with pytest.raises(PathEscapeError):
        resolve_in_workspace("link/new.txt", ws)


def test_symlink_inside_ok(ws: Path):
    (ws / "real").mkdir()
    os.symlink(ws / "real", ws / "alias")
    assert resolve_in_workspace("alias/x.txt", ws) == ws / "real" / "x.txt"


def test_nonexistent_path_judged_by_parent(ws: Path):
    assert resolve_in_workspace("new/dir/file.txt", ws) == ws / "new" / "dir" / "file.txt"
    with pytest.raises(PathEscapeError):
        resolve_in_workspace("new/../../x.txt", ws)


def test_unresolved_cwd_is_handled(tmp_path: Path):
    # cwd given with a ".." component still works
    (tmp_path / "ws2").mkdir()
    cwd = tmp_path / "ws2" / ".." / "ws2"
    assert resolve_in_workspace("f", cwd) == (tmp_path / "ws2").resolve() / "f"
