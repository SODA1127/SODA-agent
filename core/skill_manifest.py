"""Skill manifest: the schema of ``skills/**/config.yaml``, ``extends``
resolution and validation (``python cli.py skills validate``).

A skill is a directory under ``skills/`` with ``SKILL.md`` and
``config.yaml``. Its ``id`` is its path under ``skills/``
(``android/code-review``). Example::

    id: android/code-review
    name: Android Code Review
    category: android
    extends: android            # optional parent skill id
    profile: read-only          # read-only | workspace-write | full
    output: report              # diff | report (default: report for read-only, else diff)
    tools: [read_file, rg, tree, todo]   # omitted = every built-in tool
    verify: ["./gradlew test --offline"] # trusted default verify commands
    backend: lm_studio
    sandbox_writes: ["~/.gradle/caches"] # extra sandbox write roots (build caches)
    mcp_servers: []                      # Phase 5C

``extends`` merge (parent first, any depth, cycles are errors):

- SKILL.md: parent text, then the child's.
- Every field the child sets wins; fields it leaves out come from the parent.
  ``id``, ``name`` and ``extends`` are never inherited.
- ``tools``: a child that leaves it out or sets ``null`` gets the parent's;
  a child list is cut to the parent's (a child cannot add tools).
- ``profile``: a child cannot be wider than its parent.

``sandbox_writes`` must be one of the data-only build caches in
:data:`CACHE_DIRS` (or a directory below one). Cache roots that also hold
code run later outside the sandbox (``~/.gradle/init.d``, ``~/.cargo/bin``,
``~/.npm/_npx``, ``~/.cache/pre-commit`` …) are refused. Names are compared
case-insensitively and Unicode-normalized, as APFS and Seatbelt match them.
See :func:`check_sandbox_write`.
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from core.config import PROFILES
from core.tools.registry import default_registry

logger = logging.getLogger(__name__)

CATEGORIES = ("android", "ios", "web", "devops", "general", "tools")
BACKENDS = ("lm_studio", "claude", "gemini")
OUTPUTS = ("diff", "report")
PROFILE_RANK = {"read-only": 0, "workspace-write": 1, "full": 2}
# Build-cache directories under ~ that hold data only: downloaded archives,
# content-addressed blobs. Not their parents: ~/.gradle/init.d,
# ~/.cargo/bin (on PATH), ~/.npm/_npx, ~/.cache/pre-commit and
# ~/.konan/dependencies (LLVM toolchains) hold code that runs later
# without the sandbox.
CACHE_DIRS = (
    ".gradle/caches",
    ".gradle/wrapper/dists",
    ".m2/repository",
    ".cargo/registry",
    ".cargo/git",
    ".npm/_cacache",
    ".cache/pip",
    ".konan/cache",
    ".pnpm-store",
)
MAX_EXTENDS_DEPTH = 8
SKILL_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$")
NOT_INHERITED = ("id", "name", "extends")


def _tool_kinds() -> dict[str, bool]:
    """Built-in tool name → read_only."""
    reg = default_registry()
    return {name: bool(reg.get(name).read_only) for name in reg.names()}


TOOL_READ_ONLY = _tool_kinds()
KNOWN_TOOLS = tuple(TOOL_READ_ONLY)
READ_ONLY_TOOLS = tuple(n for n, ro in TOOL_READ_ONLY.items() if ro)


class ManifestError(ValueError):
    """A skill cannot be loaded or resolved."""


# ── sandbox_writes ───────────────────────────────────────────────────────

def _home() -> Path:
    return Path(os.path.realpath(os.path.expanduser("~")))


def _fold(name: str) -> str:
    """Compare form of a path component: Unicode NFC, case-folded (APFS and
    Seatbelt ignore case and normalization)."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _relative_to_home(path: Path, home: Path) -> tuple[str, ...] | None:
    """``path``'s components below ``home`` (compared folded), or None."""
    head = [_fold(p) for p in home.parts]
    parts = path.parts
    if [_fold(p) for p in parts[:len(head)]] != head:
        return None
    return parts[len(head):]


def _is_cache_dir(rel: tuple[str, ...]) -> bool:
    for allowed in CACHE_DIRS:
        want = allowed.split("/")
        got = rel[:len(want)]
        # the cache part must be ASCII: no look-alikes that fold to ASCII
        if len(got) == len(want) and all(p.isascii() for p in got) and [_fold(p) for p in got] == want:
            return True
    return False


def _check_under_home(path: Path, home: Path, raw: str, what: str) -> None:
    rel = _relative_to_home(path, home)
    if rel is None:
        raise ValueError(f"sandbox_writes {raw!r}: {what} is outside the home directory")
    if not rel:
        raise ValueError(f"sandbox_writes {raw!r}: {what} is the home directory itself")
    if not _is_cache_dir(rel):
        raise ValueError(f"sandbox_writes {raw!r}: {what} is not a data-only build cache; allowed: "
                         f"{', '.join('~/' + c for c in CACHE_DIRS)} (or a directory below one)")


def check_sandbox_write(raw: str) -> Path:
    """The absolute path for one ``sandbox_writes`` entry, or ``ValueError``.

    ``~`` and ``~/...`` expand to the home directory (``~user`` is refused).
    The path must be one of :data:`CACHE_DIRS` under home, or a directory
    below one, compared case-insensitively and Unicode-normalized. The check
    runs on the normalized text and again on the real path (symbolic links).
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("sandbox_writes: empty entry")
    text = raw.strip()
    if text.startswith("~") and not (text == "~" or text.startswith("~/")):
        raise ValueError(f"sandbox_writes {raw!r}: only ~ of the current user is supported")
    expanded = os.path.expanduser(text)
    if not os.path.isabs(expanded):
        raise ValueError(f"sandbox_writes {raw!r}: use an absolute path or ~/...")
    home = _home()
    plain_home = Path(os.path.normpath(os.path.expanduser("~")))
    normalized = Path(os.path.normpath(expanded))
    # Text check against home as written (e.g. /Users/x) and as resolved.
    base = plain_home if _relative_to_home(normalized, plain_home) is not None else home
    _check_under_home(normalized, base, raw, "path")
    real = Path(os.path.realpath(normalized))
    if _relative_to_home(real, home) is None:
        raise ValueError(f"sandbox_writes {raw!r}: path resolves outside the home directory ({real})")
    _check_under_home(real, home, raw, f"path resolves to {real}, which")
    return normalized


def sandbox_write_paths(raws: Any) -> tuple[Path, ...]:
    """Every entry checked with :func:`check_sandbox_write`; ``ValueError`` on the first bad one."""
    if raws is None:
        return ()
    if isinstance(raws, str):
        raws = [raws]
    if not isinstance(raws, (list, tuple)):
        raise ValueError("sandbox_writes must be a list of paths")
    out: list[Path] = []
    for raw in raws:
        p = check_sandbox_write(raw)
        if p not in out:
            out.append(p)
    return tuple(out)


# ── schema ───────────────────────────────────────────────────────────────

class McpServer(BaseModel):
    """One MCP server a skill wants (used by Phase 5C)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)


class SkillManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1)
    version: str = "1.0.0"
    category: Literal[CATEGORIES]  # type: ignore[valid-type]
    description: str = ""
    author: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    trigger: Optional[str] = None  # informational (e.g. a URL pattern the skill handles)
    extends: Optional[str] = None
    profile: Literal[PROFILES] = "workspace-write"  # type: ignore[valid-type]
    output: Optional[Literal[OUTPUTS]] = None  # type: ignore[valid-type]
    tools: Optional[list[str]] = None
    verify: list[str] = Field(default_factory=list)
    backend: Literal[BACKENDS] = "lm_studio"  # type: ignore[valid-type]
    mcp_servers: list[McpServer] = Field(default_factory=list)
    sandbox_writes: list[str] = Field(default_factory=list)

    @field_validator("id", "extends")
    @classmethod
    def _skill_id(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not SKILL_ID.match(v):
            raise ValueError(f"{v!r} is not a skill id (lowercase path like 'android/code-review')")
        return v

    @field_validator("tools")
    @classmethod
    def _tools(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if v is None:
            return v
        unknown = [t for t in v if t not in TOOL_READ_ONLY]
        if unknown:
            raise ValueError(f"unknown tool(s) {unknown}; known: {list(KNOWN_TOOLS)}")
        if len(set(v)) != len(v):
            raise ValueError("tools has duplicates")
        return v

    @field_validator("verify", mode="before")
    @classmethod
    def _verify(cls, v: Any) -> Any:
        if isinstance(v, str):
            v = [v]
        if isinstance(v, list) and any(not isinstance(c, str) or not c.strip() for c in v):
            raise ValueError("verify commands must be non-empty strings")
        return v

    @field_validator("sandbox_writes")
    @classmethod
    def _sandbox_writes(cls, v: list[str]) -> list[str]:
        sandbox_write_paths(v)
        return v

    @model_validator(mode="after")
    def _profile_rules(self) -> "SkillManifest":
        if self.profile == "read-only":
            writing = [t for t in (self.tools or []) if not TOOL_READ_ONLY[t]]
            if writing:
                raise ValueError(f"profile read-only cannot use writing tools {writing}")
            if self.output == "diff":
                raise ValueError("profile read-only cannot produce a diff; use output: report")
        return self

    @property
    def output_mode(self) -> str:
        """``output`` or its default: ``report`` for read-only, else ``diff``."""
        if self.output:
            return self.output
        return "report" if self.profile == "read-only" else "diff"

    def as_config(self) -> dict[str, Any]:
        """Plain dict for ``Skill.config`` (``output`` filled in)."""
        data = self.model_dump()
        data["output"] = self.output_mode
        return data


def format_validation_error(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "config"
        msg = err.get("msg", "invalid")
        out.append(f"{loc}: {msg}")
    return out


# ── loading ──────────────────────────────────────────────────────────────

@dataclass
class SkillEntry:
    """One skill directory as found on disk, before ``extends`` resolution."""

    id: str
    path: Path
    manifest: Optional[SkillManifest] = None
    skill_md: str = ""
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ResolvedSkill:
    manifest: SkillManifest
    skill_md: str
    chain: tuple[str, ...]  # root parent first, this skill last
    path: Optional[Path] = None


def _read_text(path: Path) -> tuple[Optional[str], Optional[str]]:
    try:
        return path.read_text(encoding="utf-8"), None
    except (OSError, UnicodeDecodeError) as e:
        return None, f"{path.name}: cannot read: {e}"


def load_entry(skills_dir: Path, skill_dir: Path) -> SkillEntry:
    sid = skill_dir.relative_to(skills_dir).as_posix()
    entry = SkillEntry(id=sid, path=skill_dir)
    md_path = skill_dir / "SKILL.md"
    if not md_path.exists():
        entry.errors.append("SKILL.md is missing")
    else:
        text, err = _read_text(md_path)
        if err:
            entry.errors.append(err)
        elif not text.strip():
            entry.errors.append("SKILL.md is empty")
        else:
            entry.skill_md = text
    cfg_path = skill_dir / "config.yaml"
    if not cfg_path.exists():
        entry.errors.append("config.yaml is missing")
        return entry
    text, err = _read_text(cfg_path)
    if err:
        entry.errors.append(err)
        return entry
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        entry.errors.append(f"config.yaml: invalid YAML: {e}")
        return entry
    if not isinstance(data, dict):
        entry.errors.append(f"config.yaml: top level must be a mapping, got {type(data).__name__}")
        return entry
    try:
        manifest = SkillManifest(**data)
    except ValidationError as e:
        entry.errors.extend(f"config.yaml: {m}" for m in format_validation_error(e))
        return entry
    except (TypeError, ValueError) as e:  # e.g. non-string keys
        entry.errors.append(f"config.yaml: {e}")
        return entry
    if manifest.id != sid:
        entry.errors.append(f"id {manifest.id!r} does not match the skill path {sid!r}")
    entry.manifest = manifest
    return entry


def build_index(skills_dir: Path) -> dict[str, SkillEntry]:
    """Every directory under ``skills_dir`` with a SKILL.md or config.yaml."""
    skills_dir = Path(skills_dir)
    dirs = {p.parent for pattern in ("SKILL.md", "config.yaml") for p in skills_dir.rglob(pattern)}
    index: dict[str, SkillEntry] = {}
    for d in sorted(dirs):
        if d == skills_dir:
            continue
        entry = load_entry(skills_dir, d)
        index[entry.id] = entry
    return index


def _merge(parent: ResolvedSkill, child: SkillManifest) -> SkillManifest:
    data = parent.manifest.model_dump()
    for name in child.model_fields_set:
        data[name] = getattr(child, name)
    for name in NOT_INHERITED:
        data[name] = getattr(child, name)
    data["mcp_servers"] = [s.model_dump() if isinstance(s, McpServer) else s for s in data["mcp_servers"]]
    if child.tools is None:
        data["tools"] = parent.manifest.tools  # null or left out: the parent's, never "all"
    elif parent.manifest.tools is not None:
        data["tools"] = [t for t in child.tools if t in parent.manifest.tools]
    profile = data["profile"]
    if PROFILE_RANK[profile] > PROFILE_RANK[parent.manifest.profile]:
        raise ManifestError(f"profile {profile!r} is wider than the parent "
                            f"{parent.manifest.id!r} profile {parent.manifest.profile!r}")
    try:
        return SkillManifest(**data)
    except ValidationError as e:
        raise ManifestError("after extends: " + "; ".join(format_validation_error(e))) from None


def resolve(skill_id: str, index: dict[str, SkillEntry]) -> ResolvedSkill:
    """The skill with its ``extends`` chain merged. ``ManifestError`` if the
    skill or any parent is invalid, missing or part of a cycle."""
    return _resolve(skill_id, index, ())


def _resolve(skill_id: str, index: dict[str, SkillEntry], seen: tuple[str, ...]) -> ResolvedSkill:
    if skill_id in seen:
        raise ManifestError(f"extends cycle: {' -> '.join((*seen, skill_id))}")
    if len(seen) >= MAX_EXTENDS_DEPTH:
        raise ManifestError(f"extends chain deeper than {MAX_EXTENDS_DEPTH}: {' -> '.join(seen)}")
    entry = index.get(skill_id)
    if entry is None:
        via = f" (extended by {seen[-1]!r})" if seen else ""
        raise ManifestError(f"unknown skill {skill_id!r}{via}")
    if entry.errors or entry.manifest is None:
        prefix = f"parent {skill_id!r}: " if seen else ""
        raise ManifestError(prefix + "; ".join(entry.errors or ["invalid manifest"]))
    m = entry.manifest
    if m.extends is None:
        return ResolvedSkill(m, entry.skill_md, (skill_id,), entry.path)
    parent = _resolve(m.extends, index, (*seen, skill_id))
    merged = _merge(parent, m)
    md = parent.skill_md.rstrip() + "\n\n" + entry.skill_md
    return ResolvedSkill(merged, md, (*parent.chain, skill_id), entry.path)


def validate_all(skills_dir: Path) -> dict[str, list[str]]:
    """Skill id → errors, for every skill that fails. Empty dict: all valid."""
    index = build_index(Path(skills_dir))
    errors: dict[str, list[str]] = {}
    for sid, entry in index.items():
        if entry.errors:
            errors[sid] = list(entry.errors)
            continue
        try:
            resolve(sid, index)
        except ManifestError as e:
            errors[sid] = [str(e)]
    return errors
