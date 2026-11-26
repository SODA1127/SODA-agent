"""One git worktree per sprint, so the agent never touches the user's tree.

``create_workspace`` checks out ``HEAD`` of the target repo into
``<repo>/.soda-worktrees/<sprint-id>`` on a new branch ``soda/<sprint-id>``.
The agent works there. A passed sprint keeps the branch (``commit_all``);
a failed one is removed with ``discard``: directory, worktree entry and
branch, also when the tree has uncommitted or untracked files.

The original working tree is never read for content or written: only git
metadata changes (the new branch, the worktree entry, one line in
``.git/info/exclude`` so ``.soda-worktrees/`` does not show as untracked).

Git runs outside the sandbox, on a tree the agent wrote. The agent can write
any file there: ``.gitattributes``, the ``.git`` file, a fake gitdir with its
own config (filters, ``gpg.program``, ``core.fsmonitor``). So no git command
on the worktree may discover its repository or attributes from the tree.
Every such command goes through :func:`_git_ws`, which passes

- ``--git-dir`` = the admin dir captured right after ``worktree add``
  (``<repo>/.git/worktrees/<id>``, outside the worktree) and ``--work-tree``;
- ``--attr-source=<base_sha>`` and ``core.attributesFile=/dev/null``: the
  attributes come from the committed base tree, never from the worktree, so
  no agent-written attribute can turn on a filter or diff driver;
- :data:`SAFE_CONFIG`: hooks, fsmonitor, gpg signing, ssh, external diff,
  submodule recursion and network transports off.

Config is read only from the captured admin dir, the common repo config and
the user's global config (no system config). Commands on the original repo
go through :func:`_git_repo` with the same :data:`SAFE_CONFIG`. Both use
:func:`_exec`, the only place that builds a ``git`` argv. Git older than
2.40 (no ``--attr-source``) is refused.
"""
from __future__ import annotations

import functools
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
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
MIN_GIT_VERSION = (2, 40)  # --attr-source
# -c options for every git call. Values the agent's files could otherwise set.
SAFE_CONFIG: tuple[str, ...] = tuple(x for kv in (
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.sshCommand=false",
    "core.attributesFile=/dev/null",
    "commit.gpgSign=false",
    "tag.gpgSign=false",
    "diff.external=",
    "diff.ignoreSubmodules=all",
    "status.submoduleSummary=false",
    "submodule.recurse=false",
    "protocol.allow=never",
    "gc.auto=0",
    "maintenance.auto=false",
) for x in ("-c", kv))
DIFF_SAFE = ("--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=all")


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
    git_dir: Path  # <common>/worktrees/<id>, captured before the agent runs
    common_dir: Path  # the main repo's .git


def new_sprint_id() -> str:
    """``YYYYMMDD-HHMMSS-<6 hex>``."""
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def _env() -> dict[str, str]:
    # GIT_DIR, GIT_INDEX_FILE, GIT_CONFIG_* etc. from a caller would point git elsewhere.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if "GIT_CONFIG_GLOBAL" in os.environ:  # test isolation knob
        env["GIT_CONFIG_GLOBAL"] = os.environ["GIT_CONFIG_GLOBAL"]
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _exec(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run git. The only place in the harness path that builds a git argv."""
    try:
        return subprocess.run(
            ["git", *args], cwd=cwd, env=_env(), capture_output=True, text=True,
            timeout=GIT_TIMEOUT_S, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError(f"git {' '.join(args[-4:])}: {e}") from e


def _checked(proc: subprocess.CompletedProcess[str], args: tuple[str, ...], check: bool):
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc


def _git_repo(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Git on the original repo (discovered from ``cwd``; the user's files)."""
    return _checked(_exec([*SAFE_CONFIG, *args], cwd), args, check)


def _git_ws(ws: SprintWorkspace, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Git on the sprint worktree. Never discovers anything from the tree."""
    pinned = [f"--git-dir={ws.git_dir}", f"--work-tree={ws.path}", f"--attr-source={ws.base_sha}"]
    return _checked(_exec([*pinned, *SAFE_CONFIG, *args], ws.path), args, check)


@functools.lru_cache(maxsize=1)
def _git_version() -> tuple[int, ...]:
    out = _exec(["--version"], Path.cwd() if Path.cwd().exists() else Path("/")).stdout
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not m:
        raise GitError(f"cannot read the git version from {out!r}")
    return tuple(int(x) for x in m.groups(default="0"))


def _check_git_version() -> None:
    version = _git_version()
    if version[:2] < MIN_GIT_VERSION:
        need = ".".join(map(str, MIN_GIT_VERSION))
        raise GitError(f"git {'.'.join(map(str, version))} is too old: sprints need git >= {need} "
                       "(--attr-source)")


def _toplevel(repo: Path) -> Path:
    if not repo.is_dir():
        raise NotAGitRepoError(f"not a directory: {repo}")
    proc = _git_repo(repo, "rev-parse", "--show-toplevel", check=False)
    if proc.returncode != 0:
        raise NotAGitRepoError(f"not a git repository: {repo}")
    return Path(proc.stdout.strip()).resolve()


def _common_dir(top: Path) -> Path:
    out = _git_repo(top, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return Path(out).resolve()


def _add_exclude(common: Path) -> None:
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if EXCLUDE_LINE in text.splitlines():
        return
    sep = "" if not text or text.endswith("\n") else "\n"
    with exclude.open("a", encoding="utf-8") as f:
        f.write(f"{sep}{EXCLUDE_LINE}\n")


def _capture_git_dir(path: Path, common: Path) -> Path:
    """The new worktree's admin dir, read before the agent can touch the tree."""
    out = _git_repo(path, "rev-parse", "--absolute-git-dir").stdout.strip()
    git_dir = Path(out).resolve()
    if git_dir.parent != common / "worktrees":
        raise GitError(f"unexpected worktree gitdir {git_dir} (common dir {common})")
    if git_dir == path or git_dir.is_relative_to(path):
        raise GitError(f"worktree gitdir {git_dir} is inside the worktree {path}")
    return git_dir


def create_workspace(repo: Path | str, sprint_id: str | None = None) -> SprintWorkspace:
    sprint_id = sprint_id if sprint_id is not None else new_sprint_id()
    if not SPRINT_ID_RE.match(sprint_id):
        raise ValueError(f"bad sprint id {sprint_id!r}")
    _check_git_version()
    top = _toplevel(Path(repo).expanduser())
    head = _git_repo(top, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False)
    if head.returncode != 0:
        raise NotAGitRepoError(f"repository has no commits: {top}")
    base_sha = head.stdout.strip()
    common = _common_dir(top)
    _add_exclude(common)
    path = top / WORKTREES_DIR / sprint_id
    branch = BRANCH_PREFIX + sprint_id
    path.parent.mkdir(exist_ok=True)
    _git_repo(top, "worktree", "add", "-q", "-b", branch, str(path), base_sha)
    try:
        git_dir = _capture_git_dir(path.resolve(), common)
    except Exception:
        _git_repo(top, "worktree", "remove", "--force", "--force", str(path), check=False)
        _git_repo(top, "branch", "-D", branch, check=False)
        raise
    logger.info("sprint worktree %s on %s (base %s)", path, branch, base_sha[:12])
    return SprintWorkspace(repo=top, path=path.resolve(), branch=branch, base_sha=base_sha,
                           git_dir=git_dir, common_dir=common)


def _stage_intent(ws: SprintWorkspace) -> None:
    """Mark new files intent-to-add, so ``git diff`` shows them."""
    _git_ws(ws, "add", "-A", "-N", "--", ".", *JUNK_PATHSPECS)


def diff(ws: SprintWorkspace) -> str:
    """Everything that changed since ``base_sha``: edits, new files, agent commits."""
    _stage_intent(ws)
    return _git_ws(ws, "diff", *DIFF_SAFE, ws.base_sha, "--", ".", *JUNK_PATHSPECS).stdout


def diff_stat(ws: SprintWorkspace) -> str:
    _stage_intent(ws)
    return _git_ws(ws, "diff", "--stat", *DIFF_SAFE, ws.base_sha,
                   "--", ".", *JUNK_PATHSPECS).stdout.rstrip()


def changed_files(ws: SprintWorkspace) -> list[str]:
    """Paths (relative to the worktree) added or changed since ``base_sha``.
    Deleted files are left out."""
    _stage_intent(ws)
    out = _git_ws(ws, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=d", *DIFF_SAFE,
                  ws.base_sha, "--", ".", *JUNK_PATHSPECS).stdout
    return [p for p in out.split("\0") if p]


def _identity(ws: SprintWorkspace) -> list[str]:
    args: list[str] = []
    if not _git_ws(ws, "config", "user.name", check=False).stdout.strip():
        args += ["-c", f"user.name={FALLBACK_NAME}"]
    if not _git_ws(ws, "config", "user.email", check=False).stdout.strip():
        args += ["-c", f"user.email={FALLBACK_EMAIL}"]
    return args


def commit_all(ws: SprintWorkspace, message: str) -> str | None:
    """Commit every change on the sprint branch. Return the branch head sha,
    or None when nothing changed since ``base_sha``."""
    _git_ws(ws, "add", "-A", "--", ".", *JUNK_PATHSPECS)
    staged = _git_ws(ws, "diff", "--cached", "--quiet", *DIFF_SAFE, check=False).returncode != 0
    if staged:
        _git_ws(ws, *_identity(ws), "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", message)
    head = _git_ws(ws, "rev-parse", "HEAD").stdout.strip()
    return None if head == ws.base_sha else head


def _inside_worktrees_dir(ws: SprintWorkspace) -> bool:
    parent = (ws.repo / WORKTREES_DIR).resolve()
    return ws.path.parent == parent and not ws.path.is_symlink()


def _rmtree(path: Path) -> None:
    """Remove a tree the agent may have made read-only."""
    def fix(func, p, _exc):  # noqa: ANN001
        try:
            os.chmod(os.path.dirname(p), 0o700)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onexc=fix) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=fix)


def discard(ws: SprintWorkspace, *, keep_branch: bool = False) -> None:
    """Remove the worktree directory, its git entry and the branch. Idempotent.

    The directory is deleted directly (git never looks inside it), then
    ``git worktree prune`` drops the stale entry. ``keep_branch=True`` (a
    passed sprint) keeps the branch with its commit, so the user can merge or
    check it out; only the directory goes."""
    if ws.path.exists() or ws.path.is_symlink():
        if not _inside_worktrees_dir(ws):
            raise GitError(f"refusing to delete {ws.path}: not a sprint worktree dir")
        _rmtree(ws.path)
    _git_repo(ws.repo, "worktree", "prune", check=False)
    if not keep_branch and _git_repo(ws.repo, "rev-parse", "--verify", "-q", f"refs/heads/{ws.branch}",
                                     check=False).returncode == 0:
        _git_repo(ws.repo, "branch", "-D", ws.branch)
    if ws.path.exists():
        raise GitError(f"could not remove sprint worktree {ws.path}")
    logger.info("removed sprint worktree %s (branch %s %s)", ws.path, ws.branch,
                "kept" if keep_branch else "deleted")
