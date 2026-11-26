from __future__ import annotations

from pathlib import Path

from core.tools.base import MAX_RESULT_BYTES, Tool, ToolContext, ToolResult, truncate_middle


def test_truncate_under_limit_unchanged():
    assert truncate_middle("hello", 10) == "hello"
    assert truncate_middle("a" * 10, 10) == "a" * 10


def test_truncate_keeps_head_and_tail_with_marker():
    text = "H" * 100 + "M" * 1000 + "T" * 100
    out = truncate_middle(text, 300)
    assert out.startswith("H" * 100)
    assert out.endswith("T" * 100)
    assert "bytes elided...]" in out
    assert len(out.encode("utf-8")) <= 300
    # marker reports how many bytes were dropped
    import re

    m = re.search(r"\[\.\.\.(\d+) bytes elided\.\.\.\]", out)
    assert m is not None
    elided = int(m.group(1))
    kept = len(out.encode("utf-8")) - len(m.group(0).encode()) - 2  # two newlines
    assert kept + elided == len(text.encode("utf-8"))


def test_truncate_multibyte_boundary_safe():
    text = "가나다라마바사" * 500
    for limit in range(100, 140):
        out = truncate_middle(text, limit)
        out.encode("utf-8")  # no surrogate / broken char
        assert "�" not in out
        assert len(out.encode("utf-8")) <= limit


def test_default_limit_is_16k():
    assert MAX_RESULT_BYTES == 16 * 1024
    ctx = ToolContext(cwd=Path("/"))
    assert ctx.max_result_bytes == MAX_RESULT_BYTES
    assert ctx.state == {}


class _Boom(Tool):
    name = "boom"
    description = "raises"
    input_schema = {"type": "object"}

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("kaboom")


class _Big(Tool):
    name = "big"
    description = "big output"
    input_schema = {"type": "object"}
    read_only = True

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(True, "x" * 5000)


def test_run_never_raises(tmp_path: Path):
    r = _Boom().run({}, ToolContext(cwd=tmp_path))
    assert r.ok is False
    assert "boom error: RuntimeError: kaboom" in r.text


def test_run_accepts_none_args(tmp_path: Path):
    r = _Big().run(None, ToolContext(cwd=tmp_path))  # type: ignore[arg-type]
    assert r.ok is True


def test_run_truncates_to_ctx_limit(tmp_path: Path):
    r = _Big().run({}, ToolContext(cwd=tmp_path, max_result_bytes=1000))
    assert r.ok is True
    assert len(r.text.encode()) <= 1000
    assert "elided" in r.text


def test_truncate_lone_surrogate_does_not_raise():
    out = truncate_middle("x\udc80y", 100)
    out.encode("utf-8")
    out = truncate_middle("a" * 500 + "\udc80" + "b" * 500, 100)
    out.encode("utf-8")


class _Surrogate(Tool):
    name = "surr"
    description = "returns a lone surrogate"
    input_schema = {"type": "object"}

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(True, "x\udc80y")


def test_run_sanitizes_surrogates(tmp_path: Path):
    r = _Surrogate().run({}, ToolContext(cwd=tmp_path))
    assert r.ok
    r.text.encode("utf-8")
    assert r.text.startswith("x") and r.text.endswith("y")
