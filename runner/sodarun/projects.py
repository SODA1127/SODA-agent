"""Git repositories one level under the configured roots → ``projects{items}`` for the console."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Iterable, TypedDict

from .redact import redact_secrets
from .remote import real_roots

log = logging.getLogger(__name__)

MAX_PROJECTS = 300
GIT_TIMEOUT_SECONDS = 5.0
GIT_CONCURRENCY = 8


class ProjectItem(TypedDict, total=False):
    name: str
    path: str
    branch: str | None
    dirty: bool
    lastCommitAt: str | None
    sessions: list[str]


def candidate_dirs(roots: Iterable[str]) -> list[Path]:
    """Direct children of each root that look like git repos and stay inside the root."""
    out: list[Path] = []
    for root in real_roots(roots):
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if e.name.startswith("."):
                continue
            real = Path(os.path.realpath(e.path))
            if real == root or not real.is_relative_to(root) or not real.is_dir():
                continue  # a link that points out of the root
            if os.path.lexists(real / ".git") and real not in out:
                out.append(real)
            if len(out) >= MAX_PROJECTS:
                return out
    return out


def parse_git_status(text: str) -> tuple[str | None, bool]:
    """``git status --porcelain=v2 --branch --untracked-files=no`` → (branch, dirty)."""
    branch: str | None = None
    dirty = False
    for line in text.splitlines():
        if line.startswith("# branch.head "):
            head = line[len("# branch.head "):].strip()
            branch = None if head == "(detached)" else head
        elif line and not line.startswith("#"):
            dirty = True
    return branch, dirty


def commit_time_iso(text: str) -> str | None:
    """``git log --format=%ct`` (unix seconds) → UTC ISO time, or None (no commits yet)."""
    text = text.strip()
    if not text.isdigit():
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(text)))


def attach_sessions(projects: list[ProjectItem], sessions: Iterable[dict[str, Any]]) -> list[ProjectItem]:
    """Adds the ids of sessions whose cwd is the project or inside it (deepest project wins)."""
    paths = sorted(((Path(p["path"]), p) for p in projects), key=lambda t: len(str(t[0])), reverse=True)
    for p in projects:
        p["sessions"] = []
    for s in sessions:
        cwd = s.get("cwd") or ""
        if not cwd or not os.path.isabs(cwd):
            continue
        c = Path(cwd)
        for path, p in paths:
            if c == path or c.is_relative_to(path):
                p["sessions"].append(s["id"])
                break
    return projects


async def _git(path: Path, *args: str) -> str | None:
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", str(path), *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"},
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), GIT_TIMEOUT_SECONDS)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    return out.decode("utf-8", errors="replace") if proc.returncode == 0 else None


async def project_info(path: Path) -> ProjectItem:
    status = await _git(path, "status", "--porcelain=v2", "--branch", "--untracked-files=no")
    branch, dirty = parse_git_status(status or "")
    last = commit_time_iso((await _git(path, "log", "-1", "--format=%ct")) or "")
    return {
        "name": path.name,
        "path": redact_secrets(str(path)),
        "branch": branch,
        "dirty": dirty,
        "lastCommitAt": last,
    }


async def scan_projects(roots: Iterable[str], sessions: Iterable[dict[str, Any]] = ()) -> list[ProjectItem]:
    dirs = await asyncio.to_thread(candidate_dirs, list(roots))
    sem = asyncio.Semaphore(GIT_CONCURRENCY)

    async def one(p: Path) -> ProjectItem:
        async with sem:
            return await project_info(p)

    items = list(await asyncio.gather(*(one(d) for d in dirs)))
    attach_sessions(items, list(sessions))
    items.sort(key=lambda p: (len(p["sessions"]) > 0, p.get("lastCommitAt") or ""), reverse=True)
    return items
