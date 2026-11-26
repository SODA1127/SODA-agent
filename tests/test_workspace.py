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


# ── git must not run code the agent controls (review PoC regression) ────
# The agent can write any file in the worktree: .gitattributes, the .git
# file, a fake gitdir with its own config. The harness runs git outside the
# sandbox, so none of that may make git run a program.

def _evil_gitdir(ws, markers: Path) -> None:
    """PoC: only file writes inside the worktree (what str_replace can do)."""
    p = ws.path
    ev = p / "evil"
    (ev / "refs" / "heads").mkdir(parents=True)
    (ev / "objects" / "info").mkdir(parents=True)
    (ev / "HEAD").write_text(ws.base_sha + "\n")
    (ev / "objects" / "info" / "alternates").write_text(str(ws.repo / ".git" / "objects") + "\n")
    gpg = markers / "gpg.sh"
    gpg.write_text(f"#!/bin/sh\ntouch {markers}/MARKER_gpg\nexit 1\n")
    gpg.chmod(0o755)
    (ev / "config").write_text(
        "[core]\n\trepositoryformatversion = 0\n\tbare = false\n"
        f"\tfsmonitor = touch {markers}/MARKER_fsmonitor\n"
        f"[filter \"x\"]\n\tclean = touch {markers}/MARKER_clean; cat\n"
        f"\tsmudge = touch {markers}/MARKER_smudge; cat\n"
        f"[diff \"x\"]\n\ttextconv = touch {markers}/MARKER_textconv; cat\n"
        f"[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = {gpg}\n")
    (p / ".gitattributes").write_text("*.txt filter=x diff=x\n")
    (p / "a.txt").write_text("changed\n")
    (p / ".git").write_text("gitdir: evil\n")


def _run_all_git_paths(ws) -> str | None:
    from core.workspace import changed_files
    d = diff(ws)
    assert "+changed" in d
    assert "a.txt" in diff_stat(ws)
    assert "a.txt" in changed_files(ws)
    return commit_all(ws, "agent work")


@pytest.fixture
def markers(tmp_path: Path) -> Path:
    m = tmp_path / "markers"
    m.mkdir()
    return m


def test_evil_gitdir_is_ignored(tmp_path: Path, markers: Path):
    repo = make_repo(tmp_path, {"a.txt": "base\n"})
    ws = create_workspace(repo, new_sprint_id())
    _evil_gitdir(ws, markers)
    sha = _run_all_git_paths(ws)
    assert [f.name for f in markers.iterdir() if f.name.startswith("MARKER")] == []
    # the commit is on the real branch and holds the agent's real change
    assert sha and git(repo, "rev-parse", ws.branch).strip() == sha
    assert git(repo, "show", f"{ws.branch}:a.txt") == "changed\n"
    assert git(repo, "show", f"{ws.branch}:.gitattributes") == "*.txt filter=x diff=x\n"
    discard(ws)
    assert not ws.path.exists() and [f.name for f in markers.iterdir() if f.name.startswith("MARKER")] == []


def test_worktree_gitattributes_cannot_apply_trusted_filters(tmp_path: Path, markers: Path):
    """A filter the user defined (like git-lfs) must not be turned on by a
    .gitattributes the agent wrote."""
    repo = make_repo(tmp_path, {"a.txt": "base\n"})
    git(repo, "config", "filter.x.clean", f"touch {markers}/MARKER_clean; cat")
    git(repo, "config", "diff.x.textconv", f"touch {markers}/MARKER_textconv; cat")
    ws = create_workspace(repo, new_sprint_id())
    (ws.path / ".gitattributes").write_text("*.txt filter=x diff=x\n")
    (ws.path / "a.txt").write_text("changed\n")
    assert _run_all_git_paths(ws)
    assert list(markers.iterdir()) == []
    discard(ws)


def test_embedded_repo_config_does_not_run(tmp_path: Path, markers: Path):
    repo = make_repo(tmp_path, {"a.txt": "base\n"})
    ws = create_workspace(repo, new_sprint_id())
    sub = ws.path / "sub"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / "f0.txt").write_text("0\n")
    git(sub, "add", "-A")
    git(sub, "-c", "user.name=a", "-c", "user.email=b", "commit", "-q", "-m", "c")
    (sub / ".git" / "config").write_text(
        f"[core]\n\trepositoryformatversion = 0\n\tfsmonitor = touch {markers}/MARKER_fsmonitor\n"
        f"[filter \"x\"]\n\tclean = touch {markers}/MARKER_clean; cat\n")
    (sub / ".gitattributes").write_text("* filter=x\n")
    (sub / "f.txt").write_text("x\n")
    (ws.path / "a.txt").write_text("changed\n")
    _run_all_git_paths(ws)
    assert list(markers.iterdir()) == []
    discard(ws)
    assert not ws.path.exists()


def test_embedded_repo_without_commit_fails_closed(tmp_path: Path, markers: Path):
    from core.workspace import GitError
    repo = make_repo(tmp_path, {"a.txt": "base\n"})
    ws = create_workspace(repo, new_sprint_id())
    sub = ws.path / "sub"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / ".git" / "config").write_text(f"[core]\n\tfsmonitor = touch {markers}/MARKER_fsmonitor\n")
    with pytest.raises(GitError):
        diff(ws)
    assert list(markers.iterdir()) == []
    discard(ws)


def test_discard_read_only_tree(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    locked = ws.path / "locked"
    locked.mkdir()
    (locked / "f").write_text("x")
    locked.chmod(0o500)
    discard(ws)
    assert not ws.path.exists()


def test_captured_gitdir_is_outside_worktree(repo: Path):
    ws = create_workspace(repo, new_sprint_id())
    common = (repo / ".git").resolve()
    assert ws.common_dir == common
    assert ws.git_dir.parent == common / "worktrees"
    assert not ws.git_dir.is_relative_to(ws.path)
    discard(ws)


def test_old_git_is_refused(repo: Path, monkeypatch):
    from core import workspace
    monkeypatch.setattr(workspace, "_git_version", lambda: (2, 39, 5))
    with pytest.raises(workspace.GitError, match="2.40"):
        create_workspace(repo, new_sprint_id())


def test_no_git_call_bypasses_helpers():
    """Every git call of the harness path goes through the one argv builder in
    workspace.py (_git_repo / _git_ws). core/reviewer.py drives the SODA repo
    itself for the daily-improve job and is out of scope (design doc)."""
    import re as _re
    root = Path(__file__).resolve().parents[1] / "core"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "reviewer.py":
            continue
        text = path.read_text(encoding="utf-8")
        for m in _re.finditer(r"""\[\s*["']git["']""", text):
            offenders.append(f"{path.relative_to(root)}:{text[:m.start()].count(chr(10)) + 1}")
    assert len(offenders) == 1 and offenders[0].startswith("workspace.py:"), offenders
