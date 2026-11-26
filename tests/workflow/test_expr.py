"""The workflow condition language and templates (no eval)."""
from __future__ import annotations

import logging

import pytest

from core.workflow.expr import ExprError, evaluate, parse, render, template_paths

CTX = {
    "steps": {
        "plan": {"status": "done", "summary": "3 files", "output": "ok"},
        "notify-me": {"status": "failed", "summary": "", "output": ""},
        "count": {"status": "done", "summary": 7, "output": 2.5},
    },
    "workflow": {"id": "daily"},
}


@pytest.mark.parametrize("text,expected", [
    ("steps.plan.status == 'done'", True),
    ('steps.plan.status == "done"', True),
    ("steps.plan.status != 'done'", False),
    ("steps.notify-me.status == 'failed'", True),
    ("steps.count.summary > 5", True),
    ("steps.count.summary >= 7 and steps.count.output < 3", True),
    ("steps.count.summary <= 6", False),
    ("steps.plan.status == 'done' or steps.missing.status == 'done'", True),
    ("not steps.plan.status == 'failed'", True),
    ("not (steps.plan.status == 'done' and steps.notify-me.status == 'done')", True),
    ("true", True),
    ("false or true and false", False),  # and binds tighter than or
    ("steps.missing.status == 'done'", False),  # missing path → null
    ("steps.missing.status", False),
    ("steps.plan.status", True),  # non-empty string is truthy
    ("1 == 1.0", True),
    ("'a\\'b' == \"a'b\"", True),
    ("-3 < 2", True),
    ("null == steps.missing.x", True),
])
def test_evaluate(text, expected):
    assert evaluate(text, CTX) is expected


@pytest.mark.parametrize("text", [
    "", "steps.plan.status =", "== 'done'", "steps.plan.status === 'done'", "(true", "true)",
    "__import__('os')", "steps.plan.status == 'done' ; rm", "steps.plan[0]", "a = 1", "'unterminated",
    "steps..status", "1 + 1", "true true", "f(x)", "steps.plan.status == done",
])
def test_bad_syntax(text):
    with pytest.raises(ExprError):
        parse(text)


def test_bare_word_is_a_path_not_a_string():
    # `done` alone parses as a path (it is just never set) — but a bare word
    # after == is accepted only as a path too; the parse of
    # "steps.plan.status == done" fails above because a lone identifier must
    # be a dotted path under a known root.
    with pytest.raises(ExprError):
        parse("done")


@pytest.mark.parametrize("text", ["steps.plan.status < 5", "'a' > 1", "true < false"])
def test_type_errors_raise(text):
    with pytest.raises(ExprError):
        evaluate(text, CTX)


def test_too_long_or_deep():
    with pytest.raises(ExprError):
        parse("true or " * 600 + "true")
    with pytest.raises(ExprError):
        parse("(" * 100 + "true" + ")" * 100)


def test_render_templates(caplog):
    text = "Plan: {{ steps.plan.summary }} / {{steps.count.summary}} / [{{ steps.nope.summary }}]"
    with caplog.at_level(logging.WARNING):
        out = render(text, CTX)
    assert out == "Plan: 3 files / 7 / []"
    assert "steps.nope.summary" in caplog.text


def test_render_rejects_non_path():
    with pytest.raises(ExprError):
        render("{{ steps.plan.status == 'done' }}", CTX)


def test_template_paths():
    assert template_paths("a {{ steps.x.summary }} b {{workflow.id}}") == ["steps.x.summary", "workflow.id"]
