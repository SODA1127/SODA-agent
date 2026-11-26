"""Permission gate: decides ALLOW / DENY / ASK for each tool call.

The agent does not know the policy. It calls :meth:`PermissionGate.authorize`
before it runs a tool and gets an :class:`AuthResult` back.

Profiles (tool → decision):

=====================  =========  ===============  =====
tool                   read-only  workspace-write  full
=====================  =========  ===============  =====
``read_only`` tools    ALLOW      ALLOW            ALLOW
``str_replace``        DENY       ALLOW            ALLOW
``shell``              DENY       shell rules      shell rules (ASK → ALLOW)
other writing tools    DENY       ASK              ALLOW
=====================  =========  ===============  =====

Shell rules, in order (first match wins):

1. built-in deny patterns (:data:`DENY_RULES`, plus ``rm`` outside the
   workspace) → DENY in every profile, even ``full``. No override lifts them.
2. override ``deny`` → DENY, override ``ask`` → ASK, override ``allow`` → ALLOW.
   ``allow`` applies only to a simple command (no ``; & | ` $( < >`` or
   newline), so ``^git status`` cannot approve ``git status; rm x``.
3. profile default: read-only → DENY; workspace-write → built-in ask patterns
   (:data:`ASK_RULES`) → ASK, else ALLOW; full → ALLOW.

ASK: ``interactive=True`` calls ``asker(call, reason) -> bool`` (default
:func:`console_asker`, y/n on the terminal). Unattended runs (cron, workflow)
turn ASK into DENY. The ACP server (Phase 5C) passes its own asker that sends
``session/request_permission``.

This is a guardrail, not a sandbox. The shell tool has no path guard, so these
regexes are the only control on what a command does. Each pattern is searched
in the whole command text (so ``bash -c '...'``, ``;``/``&&``/``||`` chains,
``$(...)`` and backticks are covered), after whitespace is collapsed, and
again after quotes, backslashes and ``$IFS`` are removed (so ``s''udo``,
``su\\do``, ``sudo${IFS}ls`` and ``rm  -rf  /`` are caught). It cannot catch:

- commands built at run time: ``a=su; ${a}do``, ``$(echo c3Vkbw== | base64 -d)``
  (base64 decode and ``eval`` are ASK), ANSI-C quotes like ``$'\\x73udo'``;
- code in a script or interpreter: ``bash script.sh``, ``python -c``,
  ``node -e``, ``make``, ``npm run`` (the script can do anything);
- cwd changes: ``cd / && rm -rf usr``; relative paths are taken as inside
  the workspace;
- writes outside the workspace by ``cp``, ``mv``, ``ln``, ``sed -i``,
  ``touch``, ``mkdir`` and the like (only ``rm``, ``>`` and every ``tee``
  file are checked);
- aliases and functions. Git aliases are covered only where they are set:
  ``git -c alias.*``, ``git config alias.*`` (and ``push``/``send-pack`` as
  any word after ``git`` is DENY, so ``git commit -m push`` is DENY too);
- a process that leaves the process group with ``setsid`` (see shell.py).

It also has false positives: a pattern inside a quoted string is still a
match (``echo "sudo"`` is DENY). That is the safe side for a guardrail.
Real isolation (container, seatbelt) is later work.
"""
from __future__ import annotations

import json
import logging
import posixpath
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from core.llm.types import ToolCall
from core.tools.base import Tool

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OVERRIDES_PATH = REPO_ROOT / "config" / "permissions.yaml"
DEFAULT_AUDIT_PATH = REPO_ROOT / "logs" / "permissions.jsonl"
PROFILES = ("read-only", "workspace-write", "full")
DEFAULT_PROFILE = "workspace-write"
SHELL_TOOL = "shell"
WORKSPACE_WRITE_TOOLS = frozenset({"str_replace"})  # path-guarded by the tool itself
ARGS_PREVIEW_CHARS = 200
OVERRIDE_KEYS = ("deny", "ask", "allow")


class Decision(Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(frozen=True)
class AuthResult:
    """Final answer of :meth:`PermissionGate.authorize`.

    ``decision`` is the policy decision before ASK was resolved, so the loop
    can tell "asked and approved/rejected" from a plain ALLOW/DENY.
    """

    allowed: bool
    reason: str
    decision: Decision


Asker = Callable[[ToolCall, str], bool]
"""Asks a person about one call: ``asker(call, reason) -> approved``."""


def console_asker(call: ToolCall, reason: str) -> bool:
    """Ask y/n on the terminal. No answer (EOF) is no."""
    preview = _args_preview(call.args)
    try:
        answer = input(f"[permission] {call.name} {preview}\n  {reason}\n  Allow? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


# ── shell rules ──────────────────────────────────────────────────────────

_SHELLS = r"(?:ba|z|da|k|fi)?sh"
_INTERPRETERS = rf"(?:{_SHELLS}|python[\d.]*|perl|ruby|node)"
# git global options that may come before the subcommand: -C dir, -c k=v, --no-pager, ...
_GIT = r"\bgit(?:\s+(?:-C|-c|--git-dir|--work-tree|--namespace)(?:\s+|=)\S+|\s+-{1,2}[\w-]+(?:=\S+)?)*"
# a path outside the workspace: absolute, home, or parent; /dev/null & co. are fine
_OUTSIDE = r"(?!/dev/(?:null|stdout|stderr|tty|fd/\d+)\b)(?:/|~|\$\{?HOME\b|\.\.(?:/|\s|$))"

# git config keys that run a command or replace a subcommand (git keys ignore case)
_GIT_EXEC_KEYS = r"(?i:alias\.|core\.(?:pager|sshcommand|hookspath|editor|fsmonitor)\b|credential\.)"
# `git` and anything up to the end of its simple command
_GIT_CMD = r"\bgit\b[^;&|\n]*"

DENY_RULES: list[tuple[str, re.Pattern[str]]] = [(label, re.compile(rx)) for label, rx in [
    ("sudo", r"\bsudo(?:edit)?\b"),
    ("doas", r"\bdoas\b"),
    ("pkexec", r"\bpkexec\b"),
    ("runuser", r"\brunuser\b"),
    ("su", r"(?:^|[\s;&|(`])(?:\S*/)?su(?:\s|$)"),
    ("download piped to a shell", rf"\b(?:curl|wget)\b[^;&]*?\|\s*(?:sudo\s+)?(?:\S*/)?{_INTERPRETERS}\b"),
    ("download run by a shell", rf"\b(?:eval|{_SHELLS}\s+-c)\s+\$\(\s*(?:curl|wget)\b"),
    ("download run by a shell", rf"(?:\bsource|(?:^|[\s;&|(])\.|\b{_SHELLS})\s+<\(\s*(?:curl|wget)\b"),
    # Any `push`/`send-pack` word after `git` in the same simple command, so
    # quoting and global options do not matter. Also hits `git commit -m push`:
    # the safe side.
    ("git push", _GIT_CMD + r"\s(?:push|send-pack)\b"),
    ("git push", r"\bgit-(?:send-pack|receive-pack)\b"),
    ("git -c with a command key", _GIT_CMD + r"\s(?:-c\s*|--config-env[=\s]\s*)" + _GIT_EXEC_KEYS),
    ("git --upload-pack/--receive-pack", _GIT_CMD + r"\s--(?:upload|receive)-pack\b"),
    ("git config alias", _GIT_CMD + r"\sconfig\b[^;&|\n]*\s(?i:alias\.)"),
    ("git reset --hard", _GIT + r"\s+reset\b[^;&|\n]*\s--hard\b"),
    ("redirect outside the workspace", r">\|?\s*" + _OUTSIDE),
    ("mkfs", r"\bmkfs(?:\.\w+)?\b"),
    ("dd to a device", r"\bdd\b[^;&|]*\bof=/dev/"),
    ("shutdown/reboot", r"\b(?:shutdown|reboot|halt|poweroff)\b"),
    ("fork bomb", r":\(\)\s*\{"),
    ("chmod/chown on / or ~", r"\bch(?:mod|own|grp)\s+(?:-\S+\s+)*\S+\s+(?:/|~/?)(?:\s|$|[;&|)])"),
]]

ASK_RULES: list[tuple[str, re.Pattern[str]]] = [(label, re.compile(rx)) for label, rx in [
    ("package install", r"\bpip3?(?:\.\d+)?\s+install\b"),
    ("package install", r"\buv\s+(?:pip\s+install|add|tool\s+install)\b"),
    ("package install", r"\bpoetry\s+add\b"),
    ("package install", r"\bnpm\s+(?:i|install|add|ci)\b"),
    ("package install", r"\bpnpm\s+(?:add|i|install)\b"),
    ("package install", r"\byarn\s+add\b"),
    ("package install", r"\bbrew\s+(?:install|reinstall|upgrade)\b"),
    ("package install", r"\bapt(?:-get)?\s+install\b"),
    ("package install", r"\b(?:cargo|gem|go)\s+install\b"),
    ("network access (curl)", r"\bcurl\b"),
    ("network access (wget)", r"\bwget\b"),
    ("eval", r"\beval\b"),
    ("base64 decode", r"\bbase64\s+(?:-d|-D|--decode)\b"),
    ("pipe into a shell", rf"\|\s*(?:\S*/)?{_SHELLS}\b"),
]]

# rm / tee and their arguments up to the end of the simple command
_ARGS_END = r"\s+([^;&|`()<>\n]*)"
_RM = re.compile(r"(?:^|[\s;&|(`{!])(?:\S*/)?rm" + _ARGS_END)
_TEE = re.compile(r"(?:^|[\s;&|(`{!])(?:\S*/)?tee" + _ARGS_END)
_IFS = re.compile(r"\$\{?IFS\}?")
_UNSIMPLE = re.compile(r"[;&|`<>\n]|\$\(")


def _command_forms(command: str) -> list[str]:
    """The command as written (whitespace collapsed) and with quoting removed."""
    collapsed = re.sub(r"\s+", " ", command).strip()
    dequoted = re.sub(r"\s+", " ", _IFS.sub(" ", re.sub(r"[\"'\\]", "", command))).strip()
    return [collapsed] if dequoted == collapsed else [collapsed, dequoted]


def _outside_target(arg: str) -> bool:
    if arg.startswith(("/", "~", "$HOME", "${HOME}")):
        return True
    norm = posixpath.normpath(arg)
    return norm == ".." or norm.startswith("../")


def _args_outside(rx: re.Pattern[str], text: str) -> bool:
    """True if any file argument of a command matched by ``rx`` is outside."""
    for m in rx.finditer(text):
        only_paths = False
        for tok in m.group(1).split():
            if tok == "--" and not only_paths:
                only_paths = True
                continue
            if tok.startswith("-") and not only_paths:
                continue
            if _outside_target(tok):
                return True
    return False


def _first_match(rules: list[tuple[str, re.Pattern[str]]], forms: list[str]) -> str | None:
    for label, rx in rules:
        if any(rx.search(f) for f in forms):
            return label
    return None


def builtin_deny(command: str) -> str | None:
    """Label of the built-in deny rule the command hits, or None."""
    forms = _command_forms(command)
    if any(_args_outside(_RM, f) for f in forms):
        return "rm outside the workspace"
    if any(_args_outside(_TEE, f) for f in forms):
        return "tee outside the workspace"
    return _first_match(DENY_RULES, forms)


def shell_decision(command: str) -> tuple[Decision, str]:
    """Built-in rules only (workspace-write, no overrides)."""
    label = builtin_deny(command)
    if label:
        return Decision.DENY, f"shell: {label} is never allowed"
    label = _first_match(ASK_RULES, _command_forms(command))
    if label:
        return Decision.ASK, f"shell: {label} needs approval"
    return Decision.ALLOW, ""


# ── overrides ────────────────────────────────────────────────────────────

def load_overrides(path: Path | str | None) -> dict[str, list[re.Pattern[str]]]:
    """Read ``{deny: [regex], ask: [regex], allow: [regex]}``. Missing file → none.

    A broken file raises ``ValueError``: a policy typo must not silently
    fall back to the defaults.
    """
    empty: dict[str, list[re.Pattern[str]]] = {k: [] for k in OVERRIDE_KEYS}
    if path is None or not Path(path).is_file():
        return empty
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: invalid YAML: {e}") from e
    if data is None:
        return empty
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping with keys {', '.join(OVERRIDE_KEYS)}")
    unknown = set(data) - set(OVERRIDE_KEYS)
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}; use {', '.join(OVERRIDE_KEYS)}")
    out = dict(empty)
    for key in OVERRIDE_KEYS:
        items = data.get(key) or []
        if not isinstance(items, list):
            raise ValueError(f"{path}: '{key}' must be a list of regexes")
        try:
            out[key] = [re.compile(str(rx)) for rx in items]
        except re.error as e:
            raise ValueError(f"{path}: bad regex in '{key}': {e}") from e
    return out


def _args_preview(args: Any) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(args)
    return text[:ARGS_PREVIEW_CHARS]


# ── gate ─────────────────────────────────────────────────────────────────

class PermissionGate:
    """Policy + ASK handling + audit log. See the module docstring for the rules.

    ``overrides_path`` and ``audit_path`` default to ``config/permissions.yaml``
    and ``logs/permissions.jsonl`` in the SODA repo; pass ``None`` to turn
    either off (tests pass a temp path).
    """

    def __init__(
        self,
        profile: str = DEFAULT_PROFILE,
        overrides_path: Path | str | None = DEFAULT_OVERRIDES_PATH,
        interactive: bool = False,
        asker: Asker | None = None,
        audit_path: Path | str | None = DEFAULT_AUDIT_PATH,
    ) -> None:
        if profile not in PROFILES:
            raise ValueError(f"unknown permission profile {profile!r}; use one of {', '.join(PROFILES)}")
        self.profile = profile
        self.overrides = load_overrides(overrides_path)
        self.interactive = interactive
        self.asker: Asker = asker or console_asker
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self._audit_lock = threading.Lock()

    # policy only

    def check(self, call: ToolCall, tool: Tool) -> Decision:
        return self.evaluate(call, tool)[0]

    def evaluate(self, call: ToolCall, tool: Tool) -> tuple[Decision, str]:
        """Policy decision and its reason. Never asks anyone."""
        if tool.name == SHELL_TOOL:
            args = call.args if isinstance(call.args, dict) else {}
            command = args.get("command", "")
            return self._shell(command if isinstance(command, str) else str(command))
        if tool.read_only:
            return Decision.ALLOW, ""
        if self.profile == "read-only":
            return Decision.DENY, f"profile read-only: {tool.name} can change files"
        if self.profile == "full" or tool.name in WORKSPACE_WRITE_TOOLS:
            return Decision.ALLOW, ""
        return Decision.ASK, f"profile workspace-write: {tool.name} is not a built-in workspace tool"

    def _shell(self, command: str) -> tuple[Decision, str]:
        label = builtin_deny(command)
        if label:
            return Decision.DENY, f"shell: {label} is never allowed"
        forms = _command_forms(command)
        for key, decision in (("deny", Decision.DENY), ("ask", Decision.ASK)):
            rx = self._override_hit(key, forms)
            if rx:
                return decision, f"shell: matches {key} override {rx!r}"
        if not _UNSIMPLE.search(command):
            rx = self._override_hit("allow", forms)
            if rx:
                return Decision.ALLOW, f"shell: matches allow override {rx!r}"
        if self.profile == "read-only":
            return Decision.DENY, "profile read-only: shell is not allowed"
        if self.profile == "full":
            return Decision.ALLOW, ""
        return shell_decision(command)

    def _override_hit(self, key: str, forms: list[str]) -> str | None:
        for rx in self.overrides[key]:
            if any(rx.search(f) for f in forms):
                return rx.pattern
        return None

    # final answer

    def authorize(self, call: ToolCall, tool: Tool) -> AuthResult:
        decision, reason = self.evaluate(call, tool)
        if decision is Decision.ALLOW:
            allowed = True
        elif decision is Decision.DENY:
            allowed = False
        elif not self.interactive:
            allowed, reason = False, f"{reason}; no one can approve it in an unattended run"
        else:
            try:
                allowed = bool(self.asker(call, reason))
            except Exception as e:  # noqa: BLE001 — a broken asker denies
                logger.warning("permission asker failed: %s", e)
                allowed = False
            reason = f"{'approved' if allowed else 'rejected'} by user: {reason}"
        result = AuthResult(allowed, reason, decision)
        self._audit(call, tool, result)
        return result

    def _audit(self, call: ToolCall, tool: Tool, result: AuthResult) -> None:
        if self.audit_path is None:
            return
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "profile": self.profile,
            "tool": tool.name,
            "call_id": call.id,
            "args_preview": _args_preview(call.args),
            "decision": result.decision.value,
            "final": "allow" if result.allowed else "deny",
            "reason": result.reason,
        }
        try:
            with self._audit_lock:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("permission audit log write failed (%s): %s", self.audit_path, e)
