"""One git worktree per sprint, so the agent never touches the user's tree.

``create_workspace`` checks out ``HEAD`` of the target repo into
``<repo>/.soda-worktrees/<sprint-id>`` on a new branch ``soda/<sprint-id>``.
The agent works there. A passed sprint keeps the branch (``commit_all``);
a failed one is removed with ``discard``: directory, worktree entry and
branch, also when the tree has uncommitted or untracked files.

The original working tree is never read for content or written: only git
metadata changes (the new branch, the worktree entry, one line in
``.git/info/exclude`` so ``.soda-worktrees/`` does not show as untracked).

Git runs with hooks off (``core.hooksPath=/dev/null``) and without external
diff or textconv drivers, so files the agent wrote cannot make git run code.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

WORKTREES_DIR = ".soda-worktrees"
BRANCH_PREFIX = "soda/"
EXCLUDE_LINE = f"/{WORKTREES_DIR}/"
GIT_TIMEOUT_S = 120
FALLBACK_NAME = "SODA-agent"
FALLBACK_EMAIL = "soda-agent@localhost"
SPRINT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
# Build junk that should never be part of a sprint diff or commit.
JUNK_PATHSPECS = (":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")
_SAFE_GIT = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


class NotAGitRepoError(ValueError):
    """The target is not a git repository with at least one commit."""


class GitError(RuntimeError):
    """A git command failed."""


@dataclass
class SprintWorkspace:
    repo: Path  # top level of the original repo (resolved)
    path: Path  # the sprint worktree
    branch: str  # soda/<sprint-id>
    base_sha: str  # HEAD of the repo when the sprint started


def new_sprint_id() -> str:
    """``YYYYMMDD-HHMMSS-<6 hex>``."""
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def _env() -> dict[str, str]:
    # GIT_DIR, GIT_INDEX_FILE etc. from a calling hook would point git elsewhere.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for k in ("GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"):  # test isolation knobs
        if k in os.environ:
            env[k] = os.environ[k]
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            ["git", *_SAFE_GIT, *args], cwd=cwd, env=_env(), capture_output=True, text=True,
            timeout=GIT_TIMEOUT_S, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError(f"git {' '.join(args)}: {e}") from e
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc


def _toplevel(repo: Path) -> Path:
    if not repo.is_dir():
        raise NotAGitRepoError(f"not a directory: {repo}")
    proc = _git(repo, "rev-parse", "--show-toplevel", check=False)
    if proc.returncode != 0:
        raise NotAGitRepoError(f"not a git repository: {repo}")
    return Path(proc.stdout.strip()).resolve()


def _add_exclude(top: Path) -> None:
    common = Path(_git(top, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = top / common
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if EXCLUDE_LINE in text.splitlines():
        return
    sep = "" if not text or text.endswith("\n") else "\n"
    with exclude.open("a", encoding="utf-8") as f:
        f.write(f"{sep}{EXCLUDE_LINE}\n")


def create_workspace(repo: Path | str, sprint_id: str | None = None) -> SprintWorkspace:
    sprint_id = sprint_id if sprint_id is not None else new_sprint_id()
    if not SPRINT_ID_RE.match(sprint_id):
        raise ValueError(f"bad sprint id {sprint_id!r}")
    top = _toplevel(Path(repo).expanduser())
    head = _git(top, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False)
    if head.returncode != 0:
        raise NotAGitRepoError(f"repository has no commits: {top}")
    base_sha = head.stdout.strip()
    _add_exclude(top)
    path = top / WORKTREES_DIR / sprint_id
    branch = BRANCH_PREFIX + sprint_id
    path.parent.mkdir(exist_ok=True)
    _git(top, "worktree", "add", "-q", "-b", branch, str(path), base_sha)
    logger.info("sprint worktree %s on %s (base %s)", path, branch, base_sha[:12])
    return SprintWorkspace(repo=top, path=path, branch=branch, base_sha=base_sha)


def _stage_intent(ws: SprintWorkspace) -> None:
    """Mark new files intent-to-add, so ``git diff`` shows them."""
    _git(ws.path, "add", "-A", "-N", "--", ".", *JUNK_PATHSPECS)


def diff(ws: SprintWorkspace) -> str:
    """Everything that changed since ``base_sha``: edits, new files, agent commits."""
    _stage_intent(ws)
    return _git(ws.path, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                ws.base_sha, "--", ".", *JUNK_PATHSPECS).stdout


def diff_stat(ws: SprintWorkspace) -> str:
    _stage_intent(ws)
    return _git(ws.path, "diff", "--stat", "--no-color", ws.base_sha,
                "--", ".", *JUNK_PATHSPECS).stdout.rstrip()


def changed_files(ws: SprintWorkspace) -> list[str]:
    """Paths (relative to the worktree) added or changed since ``base_sha``.
    Deleted files are left out."""
    _stage_intent(ws)
    out = _git(ws.path, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=d",
               ws.base_sha, "--", ".", *JUNK_PATHSPECS).stdout
    return [p for p in out.split("\0") if p]


def _identity(ws: SprintWorkspace) -> list[str]:
    args: list[str] = []
    if not _git(ws.path, "config", "user.name", check=False).stdout.strip():
        args += ["-c", f"user.name={FALLBACK_NAME}"]
    if not _git(ws.path, "config", "user.email", check=False).stdout.strip():
        args += ["-c", f"user.email={FALLBACK_EMAIL}"]
    return args


def commit_all(ws: SprintWorkspace, message: str) -> str | None:
    """Commit every change on the sprint branch. Return the branch head sha,
    or None when nothing changed since ``base_sha``."""
    _git(ws.path, "add", "-A", "--", ".", *JUNK_PATHSPECS)
    staged = _git(ws.path, "diff", "--cached", "--quiet", check=False).returncode != 0
    if staged:
        _git(ws.path, *_identity(ws), "commit", "-q", "--no-verify", "-m", message)
    head = _git(ws.path, "rev-parse", "HEAD").stdout.strip()
    return None if head == ws.base_sha else head


def _inside_worktrees_dir(ws: SprintWorkspace) -> bool:
    parent = ws.repo / WORKTREES_DIR
    return ws.path.parent == parent and not ws.path.is_symlink()


def discard(ws: SprintWorkspace, *, keep_branch: bool = False) -> None:
    """Remove the worktree directory, its git entry and the branch. Idempotent.

    ``keep_branch=True`` (a passed sprint) keeps the branch with its commit,
    so the user can merge or check it out; only the directory goes."""
    if ws.path.exists():
        proc = _git(ws.repo, "worktree", "remove", "--force", "--force", str(ws.path), check=False)
        if proc.returncode != 0:
            logger.info("git worktree remove failed (%s); removing the directory", proc.stderr.strip())
        if ws.path.exists() and _inside_worktrees_dir(ws):
            shutil.rmtree(ws.path, ignore_errors=True)
    _git(ws.repo, "worktree", "prune", check=False)
    if not keep_branch and _git(ws.repo, "rev-parse", "--verify", "-q", f"refs/heads/{ws.branch}",
                                check=False).returncode == 0:
        _git(ws.repo, "branch", "-D", ws.branch)
    if ws.path.exists():
        raise GitError(f"could not remove sprint worktree {ws.path}")
    logger.info("removed sprint worktree %s (branch %s %s)", ws.path, ws.branch,
                "kept" if keep_branch else "deleted")
