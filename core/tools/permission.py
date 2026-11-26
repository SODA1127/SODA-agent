"""Permission gate: decides ALLOW / DENY / ASK for each tool call.

The agent does not know the policy. It calls :meth:`PermissionGate.authorize`
before it runs a tool and gets an :class:`AuthResult` back.

Profiles (tool → decision):

=====================  =========  ===============  =====
tool                   read-only  workspace-write  full
=====================  =========  ===============  =====
``read_only`` tools    ALLOW      ALLOW            ALLOW
``str_replace``        DENY       ALLOW            ALLOW
``shell``              DENY       allowlist-first  deny list, else ALLOW
other writing tools    DENY       ASK              ALLOW
=====================  =========  ===============  =====

Shell rules, in order:

1. Layer 1, deny list (:data:`DENY_RULES`, plus ``rm`` and ``tee`` files
   outside the workspace) → DENY in every profile. No override lifts it.
2. read-only → DENY. Overrides do not change this.
3. Override ``deny`` → DENY (every profile).
4. full → ALLOW. ``ask`` and ``allow`` overrides do nothing in full.
5. workspace-write, layer 2 (:func:`allowlist_decision`): the command is
   parsed with ``shlex`` and split into simple commands. A simple command is
   ALLOW only if its head is on the allowlist (:data:`SAFE_COMMANDS`,
   :data:`RUNNERS`, git with a :data:`GIT_SUBCOMMANDS` subcommand, ``cd`` to a
   relative path) and every argument passes the checks. A write target of
   ``rm``/``cp``/``mv``/``tee``/``sed -i`` or of a redirect outside the
   workspace (``$``, backticks and ``..`` count as outside) → DENY. Anything
   else → ASK: unknown heads, interpreters, network tools, a head that is not
   a plain name, absolute/home/``..`` paths, ``$`` and backticks, subshells,
   process substitution, bad quoting.
6. workspace-write overrides: a layer 2 DENY stays DENY; then ``ask`` → ASK;
   then ``allow`` → ALLOW, only for a compound-free command (no
   ``; & | ` $( < >`` or newline), so ``^pip list`` cannot approve
   ``pip list; nc x``.

ASK: ``interactive=True`` calls ``asker(call, reason) -> bool`` (default
:func:`console_asker`, y/n on the terminal). Unattended runs (cron, workflow)
turn ASK into DENY. The ACP server (Phase 5C) passes its own asker that sends
``session/request_permission``. The asker gets the full call; the audit log
and the ``permission_ask`` event get the :func:`redact_args` form.

This is a guardrail, not a sandbox. The shell tool has no path guard, so these
checks are the only control on what a command does. Layer 1 regexes search the
whole command text (so ``bash -c '...'``, chains, ``$(...)`` and backticks are
covered), after whitespace is collapsed and again after quotes, backslashes
and ``$IFS`` are removed. Layer 2 sees what the shell would parse, but not what
the command then does. Neither layer can catch:

- code that an allowed runner executes: ``pytest`` runs ``conftest.py``,
  ``make`` runs the Makefile, ``npm test``/``npm run`` run package.json
  scripts, ``./gradlew`` runs build scripts, ``cargo build`` runs ``build.rs``.
  The agent can write those files with ``str_replace``, so in workspace-write
  this is a path to any command. Git does the same through hooks and a
  crafted repository (``core.fsmonitor`` in a nested or bare repository the
  agent wrote);
- what a path resolves to: symbolic links that point outside the workspace,
  and ``cd`` into such a link. Paths are checked as text only;
- commands built at run time in ``full``: ``a=su; ${a}do``,
  ``$(echo c3Vkbw== | base64 -d)``, ANSI-C quotes like ``$'\\x73udo'``
  (workspace-write asks for any ``$``);
- aliases and functions. Git aliases are covered only where they are set:
  ``git -c alias.*``, ``git config alias.*``. ``push``/``send-pack`` as any
  word after ``git`` is DENY, so ``git commit -m push`` is DENY too;
- reads inside the workspace: ``cat .env`` is ALLOW;
- a process that leaves the process group with ``setsid`` (see shell.py).

False positives are on the safe side: a deny pattern inside a quoted string is
still a match (``echo "sudo"`` is DENY), and workspace-write asks for
``awk '{print $1}'`` or ``echo http://x``.

Safety layers, outermost first: this gate (regex + ``shlex``) is the
guardrail that decides what may start. The OS sandbox
(:mod:`core.tools.sandbox`, macOS ``sandbox-exec``) is the layer that closes
the "allowed runners execute agent-written code" gap: whatever the runner
then does, it has no network and can write only in the workspace and the
sprint's own temp dir. The harness turns it on for sprint shells and verify commands (default
on for read-only and workspace-write, off for full). The per-sprint git
worktree (:mod:`core.workspace`) keeps the user's tree out of reach. The
sandbox does not limit reads, and it is absent off macOS (a warning is
logged and only this gate applies).
"""
from __future__ import annotations

import json
import logging
import posixpath
import re
import shlex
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
REDACTED = "«redacted»"
OVERRIDE_KEYS = ("deny", "ask", "allow")

# ── workspace-write shell allowlist (layer 2) ────────────────────────────
# A simple command is ALLOW only if its head is listed here and its arguments
# pass the checks in :func:`allowlist_decision`. Anything else is ASK.

SAFE_COMMANDS = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "rg", "sort", "uniq", "cut", "tr",
    "diff", "echo", "printf", "pwd", "test", "true", "false", "mkdir", "touch",
    "cp", "mv", "rm", "tee", "sed", "awk", "basename", "dirname", "which", "stat",
    "file", "du", "find",
})
# find actions that run a command, delete or write a file
FIND_ASK_ACTIONS = frozenset({
    "-exec", "-execdir", "-delete", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls",
})
# other arguments of allowed heads that run a command or write a file
HEAD_ARG_ASK: dict[str, re.Pattern[str]] = {head: re.compile(rx) for head, rx in {
    "sort": r"^--compress-program\b",
    "rg": r"^--pre(?:=|$)",
    "awk": r"^-f|system|getline|[|<>]",
    "sed": r"^-f|^--file\b|(?:^|[;{}\n\d/])\s*[wWrRe](?:\s|$)",
    "git": r"^(?:-O|--open-files-in-pager\b|--ext-diff\b|--upload-pack\b|--receive-pack\b|--exec\b)",
    "go": r"^--?(?:exec|toolexec)\b",
    "cargo": r"^--config\b",
    "npm": r"^--script-shell\b",
    "pnpm": r"^--script-shell\b",
    "yarn": r"^--script-shell\b",
}.items()}
# git is ALLOW only with one of these subcommands as its first argument
GIT_SUBCOMMANDS = frozenset({
    "status", "diff", "log", "show", "add", "commit", "switch", "checkout", "restore",
    "stash", "branch", "rev-parse", "ls-files", "blame", "grep", "merge-base",
})
# test and build runners: head → allowed argument prefixes ("*" = any one word,
# an empty prefix = any arguments). They run workspace code, see the docstring.
RUNNERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "pytest": ((),),
    "python": (("-m", "pytest"),),
    "python3": (("-m", "pytest"),),
    "npm": (("test",), ("run", "*")),
    "pnpm": (("test",), ("run", "*")),
    "yarn": (("test",),),
    "make": ((),),
    "./gradlew": ((),),
    "gradle": ((),),
    "cargo": (("test",), ("build",)),
    "go": (("test",), ("build",)),
}
CD_COMMANDS = frozenset({"cd", "pushd"})
# leading VAR=val assignments with these names change what a command runs
UNSAFE_ENV_NAME = re.compile(
    r"^(?:GIT_\w*|LD_\w*|DYLD_\w*|PATH|PAGER|EDITOR|VISUAL|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|"
    r"PS4|IFS|PROMPT_COMMAND|NODE_OPTIONS|PYTHONSTARTUP|PYTHONHOME|PERL5OPT|RUBYOPT)$")
# redirect targets that are never files in the workspace but are fine
SAFE_REDIRECT_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})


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
    """Ask y/n on the terminal. No answer (EOF) is no.

    Shows the whole call, not redacted and not cut: a person must see what
    they approve.
    """
    preview = _args_json(call.args)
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


# ── layer 2: workspace-write allowlist ───────────────────────────────────

_PUNCT = "();<>|&\n"
_SEPARATOR_CHARS = frozenset(";&|\n")
_OUTPUT_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", ">&", "<>"})
_INPUT_REDIRECTS = frozenset({"<", "<<", "<<<", "<&"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PATH_PARTS = re.compile(r"[/=:,]")
_ATTACHED_PATH = re.compile(r"(?:[=:,]|^-[A-Za-z]+)[/~]")
_BRACE = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
_GLOB = re.compile(r"[*?\[]")

Verdict = tuple[Decision, str]
_OK: Verdict = (Decision.ALLOW, "")


@dataclass(frozen=True)
class _Token:
    text: str    # after quote removal: what the command receives
    raw: str     # as written, blanks around it removed
    op: bool     # an unquoted operator: ; & | < > ( ) or newline
    glued: bool  # no blank between this token and the next one


class _RecordingStream:
    """Gives shlex one character at a time and remembers how far it read."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def read(self, n: int = 1) -> str:
        chunk = self.text[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def readline(self) -> str:
        end = self.text.find("\n", self.pos)
        end = len(self.text) if end < 0 else end + 1
        chunk, self.pos = self.text[self.pos:end], end
        return chunk


def _tokenize(command: str) -> list[_Token]:
    """shlex (posix, punctuation_chars) tokens with their raw text.

    Newline is an operator, not a blank, and ``#`` is not a comment (a token
    that starts with ``#`` is ASK). Raises ``ValueError`` on bad quoting.
    """
    stream = _RecordingStream(command)
    lex = shlex.shlex(stream, posix=True, punctuation_chars=_PUNCT)  # type: ignore[arg-type]
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    lex.commenters = ""
    tokens: list[_Token] = []
    start = 0
    while True:
        text = lex.get_token()
        if text is None:  # posix end of input
            break
        end = stream.pos - len(lex._pushback_chars)  # chars shlex read ahead belong to the next token
        full = command[start:end]
        start = end
        raw = full.strip(" \t\r")
        op = bool(text) and raw == text and all(ch in _PUNCT for ch in text)
        tokens.append(_Token(text, raw, op, glued=not full[-1:].isspace()))
    return tokens


def _arg_problem(tok: _Token) -> str | None:
    """Why an argument or redirect target needs approval, or None."""
    text, raw = tok.text, tok.raw
    if any(ch in s for ch in "$`" for s in (text, raw)):
        return "an expansion ($ or `)"
    if raw.startswith("#"):
        return "a comment"
    if text.startswith("/") and text != "/dev/null":
        return "an absolute path"
    if text.startswith("~"):
        return "a home directory path"
    if _ATTACHED_PATH.search(text):
        return "an absolute or home path inside an option"
    parts = _PATH_PARTS.split(text)
    if ".." in parts:
        return "a parent directory (..)"
    if ".git" in parts:
        return "the .git directory"
    if any(p.startswith(".") and _GLOB.search(p) for p in parts):
        return "a glob that can match .."
    if _BRACE.search(text):
        return "brace expansion"
    return None


def _target_outside(tok: _Token) -> bool:
    """A write target outside the workspace. ``$``, backticks and ``..`` count as outside."""
    text = tok.text
    if any(ch in s for ch in "$`" for s in (text, tok.raw)):
        return True
    return _outside_target(text) or ".." in _PATH_PARTS.split(text)


def _positional(args: list[_Token]) -> list[_Token]:
    out: list[_Token] = []
    only_paths = False
    for a in args:
        if a.text == "--" and not only_paths:
            only_paths = True
        elif only_paths or not a.text.startswith("-") or a.text == "-":
            out.append(a)
    return out


def _option_values(args: list[_Token], short: str, long: str) -> list[_Token]:
    """Values of ``-t X``, ``-tX``, ``--long=X`` and ``--long X``."""
    out: list[_Token] = []
    for i, a in enumerate(args):
        t = a.text
        if t in (short, long) and i + 1 < len(args):
            out.append(args[i + 1])
        elif t.startswith(long + "="):
            out.append(_Token(t.split("=", 1)[1], a.raw, False, a.glued))
        elif t.startswith(short) and len(t) > len(short) and not t.startswith("--"):
            out.append(_Token(t[len(short):], a.raw, False, a.glued))
    return out


def _sed_files(args: list[_Token]) -> list[_Token]:
    """Files ``sed -i`` edits; [] without ``-i``. The script is left out."""
    in_place = any(a.text.startswith("--in-place") or (
        a.text.startswith("-") and not a.text.startswith("--") and ("i" in a.text or "I" in a.text))
        for a in args)
    if not in_place:
        return []
    has_script_option = False
    rest: list[_Token] = []
    skip = False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        t = a.text
        if t in ("-e", "--expression", "-f", "--file"):
            has_script_option, skip = True, True
        elif t.startswith(("--expression=", "--file=")):
            has_script_option = True
        elif t in ("-i", "-I") and i + 1 < len(args) and args[i + 1].text == "":
            skip = True  # BSD sed: -i '' (no backup suffix)
        else:
            rest.append(a)
    files = _positional(rest)
    return files if has_script_option else files[1:]


def _write_targets(head: str, args: list[_Token]) -> list[_Token]:
    if head in ("rm", "tee"):
        return _positional(args)
    if head == "mv":
        return _positional(args) + _option_values(args, "-t", "--target-directory")
    if head == "cp":
        return _positional(args)[-1:] + _option_values(args, "-t", "--target-directory")
    if head == "sed":
        return _sed_files(args)
    return []


def _runner_ok(head: str, args: list[str]) -> bool:
    for prefix in RUNNERS[head]:
        if len(args) >= len(prefix) and all(
                p == a if p != "*" else not a.startswith("-") for p, a in zip(prefix, args)):
            return True
    return False


def _head_problem(head: str, args: list[_Token]) -> str | None:
    """Why this head with these arguments is not on the allowlist, or None."""
    words = [a.text for a in args]
    if head in CD_COMMANDS:
        if len(args) != 1 or words[0] == "-" or _arg_problem(args[0]) or _outside_target(words[0]):
            return f"{head} outside a relative path in the workspace"
        return None
    if head == "git":
        if not words or words[0] not in GIT_SUBCOMMANDS:
            sub = words[0] if words else "(none)"
            return f"git {sub} is not on the workspace-write allowlist"
    elif head == "find":
        bad = next((w for w in words if w in FIND_ASK_ACTIONS), None)
        if bad:
            return f"find {bad} runs a command or writes"
    elif head in RUNNERS:
        if not _runner_ok(head, words):
            return f"{head} {' '.join(words[:2])} is not on the workspace-write allowlist".replace("  ", " ")
    elif head not in SAFE_COMMANDS:
        return f"{head} is not on the workspace-write allowlist"
    rx = HEAD_ARG_ASK.get(head)
    if rx:
        bad = next((w for w in words if rx.search(w)), None)
        if bad is not None:
            return f"{head} argument {bad[:40]!r} can run a command or write a file"
    return None


def _check_simple(tokens: list[_Token]) -> Verdict:
    """One simple command (no ; && || | & or newline in it)."""
    words: list[_Token] = []
    writes: list[_Token] = []
    others: list[_Token] = []  # input redirect targets, here-doc words
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok.op:
            words.append(tok)
            i += 1
            continue
        if tok.text not in _OUTPUT_REDIRECTS | _INPUT_REDIRECTS:
            return Decision.ASK, f"shell: {tok.text!r} (subshell or process substitution) needs approval"
        if i + 1 >= len(tokens) or tokens[i + 1].op:
            return Decision.ASK, f"shell: redirect {tok.text!r} without a target needs approval"
        target = tokens[i + 1]
        prev = words[-1] if words else None
        if prev is not None and prev.glued and prev.text.isdigit() and prev.raw == prev.text:
            words.pop()  # the fd number of `2>`
        if tok.text in (">&", "<&") and (target.text.isdigit() or target.text == "-"):
            pass  # fd duplication, no file
        elif tok.text in _OUTPUT_REDIRECTS:
            writes.append(target)
        else:
            others.append(target)
        i += 2

    for t in writes:
        if t.text not in SAFE_REDIRECT_TARGETS and _target_outside(t):
            return Decision.DENY, f"shell: redirect to {t.text[:60]!r} outside the workspace is never allowed"

    while words and _ASSIGNMENT.match(words[0].text) and _ASSIGNMENT.match(words[0].raw):
        name, value = words[0].text.split("=", 1)
        if any(ch in words[0].raw for ch in "$`"):
            return Decision.ASK, f"shell: {name}= with an expansion needs approval"
        if UNSAFE_ENV_NAME.match(name):
            return Decision.ASK, f"shell: setting {name} needs approval"
        problem = _arg_problem(_Token(value, value, False, False))
        if problem:
            return Decision.ASK, f"shell: {name}= has {problem}; needs approval"
        words = words[1:]

    if words:
        head_tok, args = words[0], words[1:]
        head = head_tok.text
        plain = head_tok.raw == head and not any(ch in head for ch in "/$`")
        if not plain and head_tok.raw != "./gradlew":
            return Decision.ASK, f"shell: command {head_tok.raw[:60]!r} is not a plain name; needs approval"
        for t in _write_targets(head, args):
            if _target_outside(t):
                return Decision.DENY, f"shell: {head} target {t.text[:60]!r} outside the workspace is never allowed"
        problem = _head_problem(head, args)
        if problem:
            return Decision.ASK, f"shell: {problem}; needs approval"
    else:
        args = []

    for t in [*args, *writes, *others]:
        if t.text in SAFE_REDIRECT_TARGETS and t in writes:
            continue
        problem = _arg_problem(t)
        if problem:
            return Decision.ASK, f"shell: argument {t.text[:60]!r} is {problem}; needs approval"
    return _OK


def allowlist_decision(command: str) -> Verdict:
    """Layer 2, workspace-write only: ALLOW only what the allowlist covers.

    Run it after :func:`builtin_deny`. DENY (a write target outside the
    workspace) beats ASK, which beats ALLOW, across all simple commands.
    """
    try:
        tokens = _tokenize(command)
    except ValueError as e:
        return Decision.ASK, f"shell: cannot parse the command ({e}); needs approval"
    verdicts: list[Verdict] = []
    segment: list[_Token] = []
    for tok in [*tokens, None]:
        if tok is None or (tok.op and set(tok.text) <= _SEPARATOR_CHARS):
            if segment:
                verdicts.append(_check_simple(segment))
            segment = []
        else:
            segment.append(tok)
    for decision in (Decision.DENY, Decision.ASK):
        hit = next((v for v in verdicts if v[0] is decision), None)
        if hit:
            return hit
    return _OK


def shell_decision(command: str) -> Verdict:
    """Built-in rules for workspace-write (no overrides): layer 1, then layer 2."""
    label = builtin_deny(command)
    if label:
        return Decision.DENY, f"shell: {label} is never allowed"
    decision, reason = allowlist_decision(command)
    if decision is Decision.ASK:
        label = _first_match(ASK_RULES, _command_forms(command))
        if label:
            reason = f"shell: {label} needs approval"
    return decision, reason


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


def _args_json(args: Any) -> str:
    try:
        return json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(args)


def _args_preview(args: Any) -> str:
    """Redacted, then cut to :data:`ARGS_PREVIEW_CHARS` (cutting first could split a secret)."""
    return _args_json(redact_args(args))[:ARGS_PREVIEW_CHARS]


# ── secret redaction ─────────────────────────────────────────────────────
# For what leaves the process (audit log, events), never for the asker.

_SECRET_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), rf"\1{REDACTED}@"),  # URL user:password@
    (re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), rf"\1 {REDACTED}"),
    (re.compile(r"\b([\w.-]*(?:token|password|passwd|secret|api[_-]?key))="
                r"(?:\"[^\"]*\"|'[^']*'|[^\s&;\"']+)", re.IGNORECASE), rf"\1={REDACTED}"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
]
_SECRET_KEY = re.compile(r"(?:token|password|passwd|secret|api[_-]?key|authorization)$", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    """Replace values that look like secrets with :data:`REDACTED`."""
    for rx, repl in _SECRET_RULES:
        text = rx.sub(repl, text)
    return text


def redact_args(value: Any) -> Any:
    """A copy of tool args with every string redacted and secret-named keys blanked."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) and isinstance(v, (str, int, float))
                else redact_args(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_args(v) for v in value]
    return value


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
        if self.profile == "read-only":
            return Decision.DENY, "profile read-only: shell is not allowed"
        forms = _command_forms(command)
        rx = self._override_hit("deny", forms)
        if rx:
            return Decision.DENY, f"shell: matches deny override {rx!r}"
        if self.profile == "full":
            return Decision.ALLOW, ""  # ask/allow overrides do nothing in full
        decision, reason = shell_decision(command)
        if decision is Decision.DENY:
            return decision, reason  # no override lifts a deny
        rx = self._override_hit("ask", forms)
        if rx:
            return Decision.ASK, f"shell: matches ask override {rx!r}"
        if decision is Decision.ASK and not _UNSIMPLE.search(command):
            rx = self._override_hit("allow", forms)
            if rx:
                return Decision.ALLOW, f"shell: matches allow override {rx!r}"
        return decision, reason

    def _override_hit(self, key: str, forms: list[str]) -> str | None:
        for rx in self.overrides[key]:
            if any(rx.search(f) for f in forms):
                return rx.pattern
        return None

    # final answer

    def authorize(self, call: ToolCall, tool: Tool, *, unattended: bool = False) -> AuthResult:
        """Policy decision with ASK resolved, written to the audit log.

        ``unattended=True`` treats ASK as DENY even on an interactive gate.
        The sensors use it for verify commands the Planner LLM wrote.
        """
        decision, reason = self.evaluate(call, tool)
        if decision is Decision.ALLOW:
            allowed = True
        elif decision is Decision.DENY:
            allowed = False
        elif unattended or not self.interactive:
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
            "reason": redact_secrets(result.reason),
        }
        try:
            with self._audit_lock:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("permission audit log write failed (%s): %s", self.audit_path, e)
