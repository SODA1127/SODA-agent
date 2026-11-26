"""Tests for core.workspace: one git worktree per sprint."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.gitrepo import branches, git, make_repo, snapshot
from core.workspace import (
    WORKTREES_DIR,
    NotAGitRepoError,
    SprintWorkspace,
    commit_all,
    create_workspace,
    diff,
    diff_stat,
    discard,
    new_sprint_id,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path)


def test_sprint_id_format():
    sid = new_sprint_id()
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", sid)
    assert new_sprint_id() != sid


def test_create_workspace(repo: Path):
    before = snapshot(repo)
    ws = create_workspace(repo, "20261126-120000-abcdef")
    assert isinstance(ws, SprintWorkspace)
    assert ws.repo == repo.resolve()
    assert ws.path == repo.resolve() / WORKTREES_DIR / "20261126-120000-abcdef"
    assert ws.branch == "soda/20261126-120000-abcdef"
    assert ws.base_sha == before[1].strip()
    assert (ws.path / "app.py").read_text().startswith("def add")
    assert ws.branch in branches(repo)
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert f"/{WORKTREES_DIR}/" in exclude.splitlines()
    assert snapshot(repo) == before  # the worktree dir is not untracked noise


def test_exclude_line_added_once(repo: Path):
    a = create_workspace(repo, new_sprint_id())
    b = create_workspace(repo, new_sprint_id())
    lines = (repo / ".git" / "info" / "exclude").read_text().splitlines()
    assert lines.count(f"/{WORKTREES_DIR}/") == 1
    discard(a)
    discard(b)


def test_create_default_id(repo: Path):
    ws = create_workspace(repo)
    assert re.fullmatch(r"soda/\d{8}-\d{6}-[0-9a-f]{6}", ws.branch)
    discard(ws)


def test_subdirectory_resolves_to_toplevel(repo: Path):
    (repo / "pkg").mkdir()
    ws = create_workspace(repo / "pkg", new_sprint_id())
    assert ws.repo == repo.resolve()
    discard(ws)


@pytest.mark.parametrize("bad", ["", "../x", "a/b", ".hidden", "a b", "x" * 200])
def test_bad_sprint_id_refused(repo: Path, bad: str):
    with pytest.raises(ValueError):
        create_workspace(repo, bad)


def test_not_a_git_repo(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(NotAGitRepoError):
        create_workspace(plain, new_sprint_id())
    with pytest.raises(NotAGitRepoError):
        create_workspace(tmp_path / "missing", new_sprint_id())


def test_repo_without_commits_refused(tmp_path: Path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    with pytest.raises(NotAGitRepoError):
        create_workspace(empty, new_sprint_id())


def test_diff_includes_new_and_changed_files(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    assert diff(ws) == ""
    (ws.path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (ws.path / "new_mod.py").write_text("X = 1\n")
    d = diff(ws)
    assert "+    return a + b" in d
    assert "new_mod.py" in d and "+X = 1" in d
    stat = diff_stat(ws)
    assert "app.py" in stat and "new_mod.py" in stat and "2 files changed" in stat
    discard(ws)


def test_diff_skips_bytecode(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "__pycache__").mkdir()
    (ws.path / "__pycache__" / "app.cpython-315.pyc").write_bytes(b"\x00\x01")
    (ws.path / "x.pyc").write_bytes(b"\x00")
    assert diff(ws) == ""
    assert commit_all(ws, "nothing") is None
    discard(ws)


def test_diff_counts_agent_commits(repo: Path):
    """The agent may run `git commit` itself; diff is against base_sha, not HEAD."""
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "app.py").write_text("changed\n")
    git(ws.path, "add", "-A")
    git(ws.path, "commit", "-q", "-m", "agent commit")
    assert "+changed" in diff(ws)
    assert commit_all(ws, "sprint") == git(ws.path, "rev-parse", "HEAD").strip()
    discard(ws)


def test_commit_all_keeps_branch(repo: Path):
    before = snapshot(repo)
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (ws.path / "new_mod.py").write_text("X = 1\n")
    sha = commit_all(ws, "soda: fix add")
    assert sha and re.fullmatch(r"[0-9a-f]{40}", sha)
    assert git(repo, "rev-parse", ws.branch).strip() == sha
    files = git(repo, "show", "--name-only", "--format=", ws.branch).split()
    assert sorted(files) == ["app.py", "new_mod.py"]
    assert git(repo, "log", "-1", "--format=%s", ws.branch).strip() == "soda: fix add"
    assert snapshot(repo) == before


def test_commit_all_no_changes(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    assert commit_all(ws, "empty") is None
    discard(ws)


def test_commit_without_identity(repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    git(repo, "config", "--unset", "user.name")
    git(repo, "config", "--unset", "user.email")
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "noxdg"))
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "a.txt").write_text("a\n")
    assert commit_all(ws, "msg")
    discard(ws)


@pytest.mark.parametrize("dirty", ["clean", "modified", "untracked", "ignored", "nested_git"])
def test_discard_removes_everything(repo: Path, dirty: str):
    (repo / ".gitignore").write_text("*.log\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore")
    before = snapshot(repo)
    ws = create_workspace(repo, new_sprint_id())
    if dirty == "modified":
        (ws.path / "app.py").write_text("changed\n")
    elif dirty == "untracked":
        (ws.path / "deep" / "dir").mkdir(parents=True)
        (ws.path / "deep" / "dir" / "f.txt").write_text("x")
    elif dirty == "ignored":
        (ws.path / "build.log").write_text("x")
    elif dirty == "nested_git":
        (ws.path / "sub").mkdir()
        git(ws.path / "sub", "init", "-q")
    discard(ws)
    assert not ws.path.exists()
    assert ws.branch not in branches(repo)
    assert ws.path.name not in git(repo, "worktree", "list")
    assert snapshot(repo) == before


def test_discard_is_idempotent(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    discard(ws)
    discard(ws)  # no error
    assert not ws.path.exists()


def test_discard_after_dir_deleted(repo: Path):
    import shutil
    ws = create_workspace(repo, new_sprint_id())
    shutil.rmtree(ws.path)
    discard(ws)
    assert ws.branch not in branches(repo)
    assert ws.path.name not in git(repo, "worktree", "list")


def test_original_tree_untouched_with_dirty_original(repo: Path):
    """Uncommitted work in the original tree stays as it is."""
    (repo / "app.py").write_text("user edit\n")
    (repo / "notes.txt").write_text("mine\n")
    before = snapshot(repo)
    ws = create_workspace(repo, new_sprint_id())
    assert (ws.path / "app.py").read_text().startswith("def add")  # from HEAD
    assert not (ws.path / "notes.txt").exists()
    (ws.path / "app.py").write_text("agent edit\n")
    commit_all(ws, "agent")
    assert snapshot(repo) == before
    assert (repo / "app.py").read_text() == "user edit\n"
    ws2 = create_workspace(repo, new_sprint_id())
    (ws2.path / "app.py").write_text("x\n")
    discard(ws2)
    assert snapshot(repo) == before


def test_changed_files(repo: Path):
    from core.workspace import changed_files
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "app.py").write_text("x = 1\n")
    (ws.path / "sub").mkdir()
    (ws.path / "sub" / "new file.py").write_text("y = 2\n")
    (ws.path / "README.md").unlink()
    assert sorted(changed_files(ws)) == ["app.py", "sub/new file.py"]  # deleted files left out
    discard(ws)


def test_discard_keep_branch(repo: Path):
    before = snapshot(repo)
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / "app.py").write_text("x = 1\n")
    sha = commit_all(ws, "keep me")
    discard(ws, keep_branch=True)
    assert not ws.path.exists()
    assert git(repo, "rev-parse", ws.branch).strip() == sha
    assert ws.path.name not in git(repo, "worktree", "list")
    assert snapshot(repo) == before
    # the branch is free to check out elsewhere now
    git(repo, "worktree", "add", "-q", str(repo.parent / "other"), ws.branch)
