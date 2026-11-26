"""Workflow file schema (``workflows/<id>.yaml``).

Example::

    id: daily-economy-briefing
    name: 경제 트렌드 브리핑
    trigger: schedule            # manual | schedule (informational: openclaw cron runs it)
    schedule: "0 9 * * *"
    tz: Asia/Seoul
    steps:
      - id: brief
        shell: { command: "bash jobs/briefing/daily_brief.sh", timeout_s: 3600, env_file: jobs/.env }
      - id: tell
        if: "steps.brief.status == 'failed'"
        notify: { channel: telegram, text: "briefing failed: {{ steps.brief.summary }}" }

Every step has an ``id`` and exactly one of ``shell``, ``notify``,
``sprint``. ``if:`` uses :mod:`core.workflow.expr`; it and ``{{ }}``
templates may refer only to earlier steps. Shell commands are never
templated (step output must not become shell code).
"""
from __future__ import annotations

import posixpath
from pathlib import Path
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from core.config import PROFILES
from core.workflow.expr import ExprError, parse, template_paths

STEP_KINDS = ("shell", "notify", "sprint")
WORKFLOW_ID = r"^[a-z0-9][a-z0-9_-]{0,63}$"
STEP_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
DEFAULT_SHELL_TIMEOUT_S = 600
WORKFLOW_MAX_TIMEOUT_S = 4 * 3600  # human-written jobs (a job may wait for a Telegram reply)
MAX_STEPS = 50


def _step_refs(paths: list[str]) -> set[str]:
    return {p.split(".")[1] for p in paths if p.startswith("steps.") and p.count(".") >= 1}


class ShellStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(min_length=1)
    timeout_s: float = Field(default=DEFAULT_SHELL_TIMEOUT_S, ge=1, le=WORKFLOW_MAX_TIMEOUT_S)
    # KEY=VALUE file (relative to the repo root) added to the command's environment.
    env_file: Optional[str] = None

    @field_validator("env_file")
    @classmethod
    def _relative(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        norm = posixpath.normpath(v)
        if posixpath.isabs(v) or norm == ".." or norm.startswith("../") or v.startswith("~"):
            raise ValueError(f"env_file {v!r} must be a path inside the repo root")
        return norm


class NotifyStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["telegram"] = "telegram"
    text: str = Field(min_length=1)


class SprintStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    repo: str = "."  # relative to the SODA repo root, or absolute / ~
    profile: Optional[Literal[PROFILES]] = None  # type: ignore[valid-type]  # None: the skill's
    backend: Optional[Literal["lm_studio", "claude", "gemini"]] = None
    model: Optional[str] = None
    max_rounds: int = Field(default=30, ge=1, le=200)
    max_retries: int = Field(default=3, ge=0, le=10)


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(pattern=STEP_ID)
    if_: Optional[str] = Field(default=None, alias="if")
    shell: Optional[ShellStep] = None
    notify: Optional[NotifyStep] = None
    sprint: Optional[SprintStep] = None

    @field_validator("if_")
    @classmethod
    def _parse_if(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            try:
                parse(v)
            except ExprError as e:
                raise ValueError(f"if: {e}") from None
        return v

    @model_validator(mode="after")
    def _one_kind(self) -> "Step":
        kinds = [k for k in STEP_KINDS if getattr(self, k) is not None]
        if len(kinds) != 1:
            raise ValueError(f"step {self.id!r} needs exactly one of {list(STEP_KINDS)}, got {kinds or 'none'}")
        return self

    @property
    def kind(self) -> str:
        return next(k for k in STEP_KINDS if getattr(self, k) is not None)

    @property
    def spec(self) -> Union[ShellStep, NotifyStep, SprintStep]:
        return getattr(self, self.kind)

    def templates(self) -> list[str]:
        """Template paths used by this step (notify text, sprint goal)."""
        try:
            if self.notify is not None:
                return template_paths(self.notify.text)
            if self.sprint is not None:
                return template_paths(self.sprint.goal)
        except ExprError as e:
            raise ValueError(str(e)) from None
        return []


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=WORKFLOW_ID)
    name: str = ""
    description: str = ""
    trigger: Literal["manual", "schedule"] = "manual"
    schedule: Optional[str] = None  # informational: the scheduler (openclaw cron) owns it
    tz: Optional[str] = None
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)

    @model_validator(mode="after")
    def _step_ids_and_refs(self) -> "Workflow":
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise ValueError(f"duplicate step id {step.id!r}")
            refs = _step_refs(step.templates())
            if step.if_ is not None:
                refs |= _if_refs(step.if_)
            unknown = sorted(r for r in refs if r not in seen)
            if unknown:
                raise ValueError(f"step {step.id!r} refers to {unknown}, which is not an earlier step")
            seen.add(step.id)
        return self


def _if_refs(text: str) -> set[str]:
    refs: set[str] = set()

    def walk(node: tuple) -> None:
        if node[0] == "path" and node[1].startswith("steps."):
            refs.add(node[1].split(".")[1])
        for child in node[1:]:
            if isinstance(child, tuple):
                walk(child)

    walk(parse(text))
    return refs


def load_workflow(path: Path) -> Workflow:
    """Read and check one workflow file. Its ``id`` must equal the file name."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: top level must be a mapping")
    wf = Workflow(**data)
    if wf.id != path.stem:
        raise ValueError(f"{path.name}: id {wf.id!r} does not match the file name {path.stem!r}")
    return wf


def list_workflows(directory: Path) -> list[tuple[str, Union[Workflow, str]]]:
    """(file stem, Workflow or error text) for each ``*.yaml``, sorted."""
    out: list[tuple[str, Union[Workflow, str]]] = []
    directory = Path(directory)
    if not directory.is_dir():
        return out
    for path in sorted(directory.glob("*.yaml")):
        try:
            out.append((path.stem, load_workflow(path)))
        except ValidationError as e:
            msgs = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
            out.append((path.stem, msgs))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError, TypeError) as e:
            out.append((path.stem, f"{type(e).__name__}: {e}"))
    return out
