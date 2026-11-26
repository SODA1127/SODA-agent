"""Claude Code slash commands and skills a session can run, for the console's ``/`` menu.

Sources, in priority order (the first entry with a name wins, as in Claude Code):

* built-ins: a fixed list with Korean descriptions (:data:`BUILTINS`);
* user skills ``~/.claude/skills/<dir>/SKILL.md`` and commands ``~/.claude/commands/**/*.md``;
* project skills and commands under ``<cwd>/.claude/``;
* plugins: ``~/.claude/plugins/installed_plugins.json`` (else the cache folders), minus the ones
  ``enabledPlugins`` turns off in ``~/.claude/settings.json`` or the project's settings. Read only.

Names follow Claude Code: a skill is its frontmatter ``name`` (else its folder); a command is
its path under ``commands/`` with ``/`` → ``:`` and no ``.md``; plugin entries get ``<plugin>:``.
``user-invocable: false`` hides a skill. Only the frontmatter (or, with no ``description``, the
first body line) is read, at most :data:`HEAD_BYTES` per file. Descriptions are redacted and cut
to :data:`MAX_DESCRIPTION_CHARS`; bodies never leave this module. The list is capped at
:data:`MAX_ENTRIES` entries and :data:`MAX_CATALOG_BYTES` of JSON.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Literal, TypedDict

from .redact import redact_secrets

MAX_ENTRIES = 500
MAX_CATALOG_BYTES = 64 * 1024
MAX_DESCRIPTION_CHARS = 200
MAX_HINT_CHARS = 100
HEAD_BYTES = 16 * 1024
#: Files read per source tree at most (a huge commands folder cannot stall the runner).
MAX_FILES_PER_TREE = 1000
MAX_COMMAND_DEPTH = 4
CACHE_TTL_SECONDS = 60.0
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

Source = Literal["builtin", "user", "project", "plugin"]


class Entry(TypedDict, total=False):
    name: str
    description: str
    source: Source
    #: Opens a picker or dialog in Claude Code when sent without arguments.
    interactive: bool
    #: ``argument-hint`` from the frontmatter.
    hint: str


#: Claude Code built-ins (checked against code.claude.com/docs/en/commands). ``interactive``: opens a
#: panel, picker or dialog in the terminal and writes nothing to the transcript, so ``send_slash``
#: returns a snapshot of the screen. Commands that end the session or touch the terminal setup
#: (:data:`BLOCKED_NAMES`) are never offered, whatever defines them.
BUILTINS: tuple[Entry, ...] = (
    {"name": "clear", "description": "대화 기록을 지우고 새로 시작", "source": "builtin"},
    {"name": "compact", "description": "대화를 요약해 컨텍스트를 줄임 (뒤에 요약 지시를 붙일 수 있음)", "source": "builtin"},
    {"name": "status", "description": "버전·모델·계정·연결 상태 보기", "source": "builtin", "interactive": True},
    {"name": "usage", "description": "세션 비용과 요금제 사용량 보기", "source": "builtin", "interactive": True},
    {"name": "cost", "description": "/usage와 같음: 세션 비용과 사용량", "source": "builtin", "interactive": True},
    {"name": "context", "description": "컨텍스트 사용량을 격자로 보기", "source": "builtin", "interactive": True},
    {"name": "model", "description": "모델 바꾸기 (예: /model sonnet). 인자 없으면 선택 창", "source": "builtin",
     "interactive": True},
    {"name": "config", "description": "설정 화면 열기 (key=value로 바로 바꿀 수도 있음)", "source": "builtin",
     "interactive": True},
    {"name": "memory", "description": "메모리 파일(CLAUDE.md)과 자동 메모리 관리", "source": "builtin", "interactive": True},
    {"name": "permissions", "description": "도구 권한 규칙 보기·바꾸기", "source": "builtin", "interactive": True},
    {"name": "mcp", "description": "MCP 서버 연결 관리", "source": "builtin", "interactive": True},
    {"name": "agents", "description": "서브에이전트 만들기·관리 안내", "source": "builtin"},
    {"name": "hooks", "description": "훅 설정 보기", "source": "builtin", "interactive": True},
    {"name": "ide", "description": "IDE 연동 관리와 상태", "source": "builtin", "interactive": True},
    {"name": "doctor", "description": "설치·설정 점검 후 고칠 점 제안", "source": "builtin"},
    {"name": "login", "description": "Anthropic 계정 로그인 (Mac에서 브라우저가 열림)", "source": "builtin", "interactive": True},
    {"name": "help", "description": "도움말과 명령 목록", "source": "builtin", "interactive": True},
    {"name": "resume", "description": "이전 대화 이어서 하기 (인자 없으면 선택 창)", "source": "builtin", "interactive": True},
    {"name": "review", "description": "코드 리뷰 (/code-review의 별칭)", "source": "builtin"},
    {"name": "init", "description": "프로젝트를 살펴보고 CLAUDE.md 만들기", "source": "builtin"},
)

#: Never offered or typed remotely: they end the session, change the terminal, or file reports.
BLOCKED_NAMES = frozenset({"logout", "exit", "quit", "bug", "terminal-setup", "vim", "upgrade"})


# ---- frontmatter -------------------------------------------------------------

def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        inner = v[1:-1]
        return inner.replace("''", "'") if v[0] == "'" else inner.replace('\\"', '"')
    return v


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """``(fields, body)`` of a Markdown file with an optional ``---`` YAML block.

    A small subset of YAML, enough for Claude Code files: ``key: value`` (quoted or not),
    folded/literal blocks (``>``/``|``) and plain values continued on indented lines.
    Lists and nested maps are skipped. Keys are lower-cased.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), None)
    if end is None:
        return {}, text
    fields: dict[str, str] = {}
    key: str | None = None
    block: list[str] = []
    for raw in lines[1:end]:
        m = re.match(r"^([A-Za-z0-9_-]+):(?:\s+(.*)|\s*)$", raw)
        if m and not raw[:1].isspace():
            if key is not None:
                fields[key] = " ".join(block).strip()
            key, block = m.group(1).lower(), []
            value = (m.group(2) or "").strip()
            if value and value[0] in "|>" and re.fullmatch(r"[|>][-+]?\d?", value):
                continue  # block scalar: the indented lines follow
            if value:
                block.append(_unquote(value))
            continue
        if key is not None and raw[:1].isspace() and raw.strip() and not raw.strip().startswith("- "):
            block.append(raw.strip())
    if key is not None:
        fields[key] = " ".join(block).strip()
    return fields, "\n".join(lines[end + 1:])


def _first_line(body: str) -> str:
    for ln in body.splitlines():
        s = ln.strip().lstrip("#").strip()
        if s:
            return s
    return ""


def clean_description(text: str, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    """Redacted, one line, at most ``limit`` characters (``…`` when cut)."""
    s = " ".join(redact_secrets(text).split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _read_head(path: Path) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read(HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return None


def _is_false(v: str | None) -> bool:
    return v is not None and v.strip().lower() in ("false", "no", "off", "0")


def _entry(name: str, fields: dict[str, str], body: str, source: Source) -> Entry | None:
    if not NAME_RE.match(name):
        return None
    desc = fields.get("description") or _first_line(body)
    e: Entry = {"name": name, "description": clean_description(desc), "source": source}
    hint = fields.get("argument-hint")
    if hint:
        e["hint"] = clean_description(hint, MAX_HINT_CHARS)
    return e


# ---- trees -------------------------------------------------------------------

def scan_skills(base: Path, source: Source, prefix: str = "") -> list[Entry]:
    """``<base>/<dir>/SKILL.md`` → entries named ``prefix + (frontmatter name or dir)``."""
    out: list[Entry] = []
    try:
        dirs = sorted(os.scandir(base), key=lambda d: d.name)
    except OSError:
        return out
    for d in dirs[:MAX_FILES_PER_TREE]:
        if d.name.startswith("."):
            continue
        skill = Path(d.path) / "SKILL.md"
        if not skill.is_file():
            continue
        text = _read_head(skill)
        if text is None:
            continue
        fields, body = parse_frontmatter(text)
        if _is_false(fields.get("user-invocable")):
            continue
        own = fields.get("name", "")
        name = own if _PART_RE.match(own) else d.name
        e = _entry(prefix + name, fields, body, source)
        if e:
            out.append(e)
    return out


def _walk_md(base: Path) -> Iterator[Path]:
    """``*.md`` under base, sorted, at most MAX_COMMAND_DEPTH folders deep and MAX_FILES_PER_TREE files."""
    count = 0
    for root, dirs, files in os.walk(base, followlinks=False):
        depth = len(Path(root).relative_to(base).parts)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < MAX_COMMAND_DEPTH else []
        for f in sorted(files):
            if f.endswith(".md") and not f.startswith("."):
                count += 1
                if count > MAX_FILES_PER_TREE:
                    return
                yield Path(root) / f


def command_name(base: Path, path: Path) -> str:
    """``frontend/component.md`` → ``frontend:component`` (Claude Code's naming)."""
    rel = path.relative_to(base).with_suffix("")
    return ":".join(rel.parts)


def scan_commands(base: Path, source: Source, prefix: str = "") -> list[Entry]:
    out: list[Entry] = []
    if not base.is_dir():
        return out
    for path in _walk_md(base):
        name = command_name(base, path)
        if not all(_PART_RE.match(p) for p in name.split(":")):
            continue
        text = _read_head(path)
        if text is None:
            continue
        fields, body = parse_frontmatter(text)
        e = _entry(prefix + name, fields, body, source)
        if e:
            out.append(e)
    return out


# ---- plugins -----------------------------------------------------------------

def _read_json(path: Path) -> Any:
    try:
        with open(path, "rb") as f:
            return json.loads(f.read(4 * 1024 * 1024))
    except (OSError, ValueError):
        return None


def enabled_plugins(*settings_files: Path) -> dict[str, bool]:
    """``enabledPlugins`` merged in order (later files win). Never writes."""
    out: dict[str, bool] = {}
    for p in settings_files:
        data = _read_json(p)
        ep = data.get("enabledPlugins") if isinstance(data, dict) else None
        if isinstance(ep, dict):
            out.update({k: v for k, v in ep.items() if isinstance(k, str) and isinstance(v, bool)})
    return out


@dataclass(frozen=True)
class Plugin:
    key: str  # "<plugin>@<marketplace>"
    name: str
    path: Path


def _newest_version(plugin_dir: Path) -> Path | None:
    try:
        versions = [Path(d.path) for d in os.scandir(plugin_dir) if d.is_dir() and not d.name.startswith(".")]
    except OSError:
        return None
    return max(versions, key=lambda p: p.stat().st_mtime, default=None)


def installed_plugins(plugins_dir: Path, cwd: str | None = None) -> list[Plugin]:
    """Installed plugins: ``installed_plugins.json`` (user scope, or project scope for ``cwd``),
    else every ``cache/<marketplace>/<plugin>/<newest version>``."""
    out: list[Plugin] = []
    data = _read_json(plugins_dir / "installed_plugins.json")
    rows = data.get("plugins") if isinstance(data, dict) else None
    cache = plugins_dir / "cache"
    if isinstance(rows, dict):
        for key, installs in sorted(rows.items()):
            if not isinstance(key, str) or not isinstance(installs, list):
                continue
            for inst in installs:
                if not isinstance(inst, dict) or not isinstance(inst.get("installPath"), str):
                    continue
                scope = inst.get("scope", "user")
                if scope not in ("user", "managed") and not (cwd and inst.get("projectPath") == cwd):
                    continue
                path = Path(inst["installPath"])
                out.append(Plugin(key, key.split("@", 1)[0], path))
                break
        return out
    try:
        markets = sorted(os.scandir(cache), key=lambda d: d.name)
    except OSError:
        return out
    for m in markets:
        if not m.is_dir():
            continue
        try:
            plugs = sorted(os.scandir(m.path), key=lambda d: d.name)
        except OSError:
            continue
        for p in plugs:
            v = _newest_version(Path(p.path)) if p.is_dir() else None
            if v:
                out.append(Plugin(f"{p.name}@{m.name}", p.name, v))
    return out


def plugin_name(plugin: Plugin) -> str:
    """``name`` from ``.claude-plugin/plugin.json`` when valid, else the install key's name."""
    data = _read_json(plugin.path / ".claude-plugin" / "plugin.json")
    n = data.get("name") if isinstance(data, dict) else None
    return n if isinstance(n, str) and _PART_RE.match(n) else plugin.name


# ---- the catalog -------------------------------------------------------------

def _cap(entries: list[Entry]) -> list[Entry]:
    out = entries[:MAX_ENTRIES]
    while out and len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_CATALOG_BYTES:
        out = out[: max(len(out) * 9 // 10, len(out) - 50)]
    return out


def build_catalog(cwd: str | None, home: Path | None = None) -> list[Entry]:
    """All entries for a session in ``cwd``, deduplicated by name (first wins), capped."""
    home = home if home is not None else Path(os.path.expanduser("~"))
    claude = home / ".claude"
    groups: list[list[Entry]] = [
        [dict(b) for b in BUILTINS],  # type: ignore[misc]
        scan_skills(claude / "skills", "user"),
        scan_commands(claude / "commands", "user"),
    ]
    project = Path(cwd) if cwd and os.path.isabs(cwd) else None
    if project is not None and project.resolve() != home.resolve() and (project / ".claude").is_dir():
        groups.append(scan_skills(project / ".claude" / "skills", "project"))
        groups.append(scan_commands(project / ".claude" / "commands", "project"))
    settings = [claude / "settings.json"]
    if project is not None:
        settings += [project / ".claude" / "settings.json", project / ".claude" / "settings.local.json"]
    enabled = enabled_plugins(*settings)
    for plugin in installed_plugins(claude / "plugins", str(project) if project else None):
        if enabled.get(plugin.key) is False:
            continue
        prefix = plugin_name(plugin) + ":"
        groups.append(scan_skills(plugin.path / "skills", "plugin", prefix))
        groups.append(scan_commands(plugin.path / "commands", "plugin", prefix))
    seen: set[str] = set()
    out: list[Entry] = []
    for group in groups:
        for e in group:
            if e["name"] not in seen and e["name"] not in BLOCKED_NAMES:
                seen.add(e["name"])
                out.append(e)
    return _cap(out)


@dataclass
class CatalogCache:
    """``build_catalog`` per cwd, rebuilt at most every ``ttl`` seconds."""
    home: Path | None = None
    ttl: float = CACHE_TTL_SECONDS
    clock: Any = time.monotonic
    _items: dict[str, tuple[float, list[Entry]]] = field(default_factory=dict)

    def get(self, cwd: str | None, *, fresh: bool = False) -> list[Entry]:
        """``fresh``: scan again even inside the TTL (a console asked; the hub rate-limits that)."""
        key = cwd or ""
        now = self.clock()
        hit = self._items.get(key)
        if hit and not fresh and now - hit[0] < self.ttl:
            return hit[1]
        items = build_catalog(cwd, self.home)
        if len(self._items) > 64:  # forget the oldest folders
            for k in sorted(self._items, key=lambda k: self._items[k][0])[:32]:
                self._items.pop(k, None)
        self._items[key] = (now, items)
        return items

    def names(self, cwd: str | None) -> set[str]:
        return {e["name"] for e in self.get(cwd)}

    def entry(self, cwd: str | None, name: str) -> Entry | None:
        return next((e for e in self.get(cwd) if e["name"] == name), None)
