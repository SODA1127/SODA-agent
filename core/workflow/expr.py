"""Workflow ``if:`` conditions and ``{{ path }}`` templates, without ``eval``.

Grammar (lowest precedence first)::

    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | compare
    compare := atom (('==' | '!=' | '<' | '>' | '<=' | '>=') atom)?
    atom    := STRING | NUMBER | 'true' | 'false' | 'null' | PATH | '(' expr ')'

- STRING: single or double quotes; ``\\`` escapes the next character.
- NUMBER: ``-?digits[.digits]``.
- PATH: dotted names under a known root (:data:`ROOTS`), e.g.
  ``steps.plan.status``. Names may contain ``-`` and ``_``. A missing path
  is ``null``. A bare word (``done``) is an error: quote strings.
- ``==``/``!=`` compare any values (a bool never equals a number);
  ``< > <= >=`` need two numbers or two strings, else :class:`ExprError`.
- The result is truthy/falsy (``null``, ``''``, ``0`` and ``false`` are false).

Anything else (``+``, calls, indexing, ``;``) is an :class:`ExprError`.
"""
from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

ROOTS = ("steps", "workflow", "run")
MAX_EXPR_CHARS = 2000
MAX_DEPTH = 32

_NAME = r"[A-Za-z_][A-Za-z0-9_-]*"
PATH_RE = re.compile(rf"^{_NAME}(?:\.{_NAME})+$")
_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<op>==|!=|<=|>=|<|>)
  | (?P<lparen>\()
  | (?P<rparen>\))
  | (?P<number>-?\d+(?:\.\d+)?(?![A-Za-z0-9_.]))
  | (?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<word>[A-Za-z_][A-Za-z0-9_.-]*)
""", re.VERBOSE)
KEYWORDS = {"and", "or", "not", "true", "false", "null"}
_TEMPLATE_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_MISSING = object()


class ExprError(ValueError):
    """Bad syntax or a type error in a workflow condition or template."""


def _unescape(body: str) -> str:
    return re.sub(r"\\(.)", r"\1", body, flags=re.DOTALL)


def tokenize(text: str) -> list[tuple[str, Any]]:
    if len(text) > MAX_EXPR_CHARS:
        raise ExprError(f"expression longer than {MAX_EXPR_CHARS} chars")
    tokens: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            raise ExprError(f"unexpected character {text[pos]!r} at {pos} in {text!r}")
        pos = m.end()
        kind = m.lastgroup
        value = m.group()
        if kind == "ws":
            continue
        if kind == "number":
            tokens.append(("lit", float(value) if "." in value else int(value)))
        elif kind == "string":
            tokens.append(("lit", _unescape(value[1:-1])))
        elif kind == "word":
            if value in ("true", "false"):
                tokens.append(("lit", value == "true"))
            elif value == "null":
                tokens.append(("lit", None))
            elif value in KEYWORDS:
                tokens.append(("kw", value))
            elif PATH_RE.match(value) and value.split(".", 1)[0] in ROOTS:
                tokens.append(("path", value))
            else:
                raise ExprError(f"{value!r} is not a path under {'/'.join(ROOTS)} "
                                f"(quote strings: '{value}')")
        else:
            tokens.append((kind, value))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any]], text: str) -> None:
        self.tokens = tokens
        self.i = 0
        self.text = text
        self.depth = 0

    def peek(self) -> tuple[str, Any] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self) -> tuple[str, Any]:
        tok = self.peek()
        if tok is None:
            raise ExprError(f"unexpected end of {self.text!r}")
        self.i += 1
        return tok

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError(f"expression nested deeper than {MAX_DEPTH}")

    def parse(self) -> tuple:
        if not self.tokens:
            raise ExprError("empty expression")
        node = self.or_()
        if self.peek() is not None:
            raise ExprError(f"unexpected {self.peek()[1]!r} in {self.text!r}")
        return node

    def or_(self) -> tuple:
        node = self.and_()
        while self.peek() == ("kw", "or"):
            self.take()
            node = ("or", node, self.and_())
        return node

    def and_(self) -> tuple:
        node = self.not_()
        while self.peek() == ("kw", "and"):
            self.take()
            node = ("and", node, self.not_())
        return node

    def not_(self) -> tuple:
        if self.peek() == ("kw", "not"):
            self.take()
            self._enter()
            node = ("not", self.not_())
            self.depth -= 1
            return node
        return self.compare()

    def compare(self) -> tuple:
        left = self.atom()
        tok = self.peek()
        if tok is not None and tok[0] == "op":
            self.take()
            return ("cmp", tok[1], left, self.atom())
        return left

    def atom(self) -> tuple:
        kind, value = self.take()
        if kind == "lit":
            return ("lit", value)
        if kind == "path":
            return ("path", value)
        if kind == "lparen":
            self._enter()
            node = self.or_()
            if self.take()[0] != "rparen":
                raise ExprError(f"missing ')' in {self.text!r}")
            self.depth -= 1
            return node
        raise ExprError(f"unexpected {value!r} in {self.text!r}")


def parse(text: str) -> tuple:
    """The AST of ``text`` or :class:`ExprError`. Use it to check a
    condition when a workflow is loaded."""
    if not isinstance(text, str):
        raise ExprError(f"expression must be a string, got {type(text).__name__}")
    return _Parser(tokenize(text), text).parse()


def lookup(path: str, ctx: dict) -> Any:
    """Value at a dotted path, or ``_MISSING``."""
    cur: Any = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _compare(op: str, a: Any, b: Any) -> bool:
    if op in ("==", "!="):
        same = (type(a) is bool) == (type(b) is bool) and a == b
        return same if op == "==" else not same
    if not ((_is_num(a) and _is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
        raise ExprError(f"cannot compare {a!r} {op} {b!r}: need two numbers or two strings")
    return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def _eval(node: tuple, ctx: dict) -> Any:
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "path":
        v = lookup(node[1], ctx)
        return None if v is _MISSING else v
    if kind == "not":
        return not _eval(node[1], ctx)
    if kind == "and":
        return bool(_eval(node[1], ctx)) and bool(_eval(node[2], ctx))
    if kind == "or":
        return bool(_eval(node[1], ctx)) or bool(_eval(node[2], ctx))
    if kind == "cmp":
        return _compare(node[1], _eval(node[2], ctx), _eval(node[3], ctx))
    raise ExprError(f"bad node {kind!r}")


def evaluate(text: str, ctx: dict) -> bool:
    """``text`` evaluated against ``ctx`` as a bool."""
    return bool(_eval(parse(text), ctx))


def template_paths(text: str) -> list[str]:
    """Every ``{{ path }}`` in ``text``; :class:`ExprError` if one is not a path."""
    out = []
    for m in _TEMPLATE_RE.finditer(text):
        path = m.group(1).strip()
        if not PATH_RE.match(path) or path.split(".", 1)[0] not in ROOTS:
            raise ExprError(f"template {{{{{m.group(1)}}}}} is not a path under {'/'.join(ROOTS)}")
        out.append(path)
    return out


def _as_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def render(text: str, ctx: dict) -> str:
    """``text`` with each ``{{ path }}`` replaced. A missing path becomes
    ``''`` and logs a warning."""
    template_paths(text)

    def sub(m: re.Match) -> str:
        path = m.group(1).strip()
        v = lookup(path, ctx)
        if v is _MISSING:
            logger.warning("workflow template: %s is not set; using ''", path)
            return ""
        return _as_text(v)

    return _TEMPLATE_RE.sub(sub, text)
