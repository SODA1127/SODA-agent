"""Temporary git repositories for workspace, sensor and harness tests."""
from __future__ import annotations

import subprocess
from pathlib import Path


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout


def make_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    """A repo at ``root/repo`` with one commit of ``files``."""
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    if files is None:
        files = {"app.py": "def add(a, b):\n    return a - b\n", "README.md": "hello\n"}
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def snapshot(repo: Path) -> tuple[str, str, str]:
    """Status, HEAD and current branch of a working tree."""
    return (git(repo, "status", "--porcelain", "--untracked-files=all"),
            git(repo, "rev-parse", "HEAD"),
            git(repo, "rev-parse", "--abbrev-ref", "HEAD"))


def branches(repo: Path) -> list[str]:
    return git(repo, "branch", "--format=%(refname:short)").split()
