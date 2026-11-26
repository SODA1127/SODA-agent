"""Skill manifest (config.yaml) schema, extends resolution and validation."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

import cli
from core.skill_manager import SkillManager
from core.skill_manifest import (
    ManifestError,
    SkillManifest,
    build_index,
    check_sandbox_write,
    resolve,
    sandbox_write_paths,
    validate_all,
)

PROJECT_SKILLS = Path(__file__).resolve().parents[1] / "skills"


def base(**kw) -> dict:
    data = {"id": "general", "name": "General", "category": "general"}
    data.update(kw)
    return data


def write_skill(root: Path, sid: str, config: dict | None, md: str | None = "# skill\n") -> Path:
    d = root / sid
    d.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (d / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    if md is not None:
        (d / "SKILL.md").write_text(md, encoding="utf-8")
    return d


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


# ── schema ───────────────────────────────────────────────────────────────

def test_minimal_manifest_defaults():
    m = SkillManifest(**base())
    assert (m.version, m.profile, m.tools, m.verify, m.backend, m.mcp_servers, m.sandbox_writes) == (
        "1.0.0", "workspace-write", None, [], "lm_studio", [], [])
    assert m.extends is None and m.output is None
    assert m.output_mode == "diff"


def test_read_only_defaults_to_report():
    m = SkillManifest(**base(profile="read-only", tools=["read_file", "rg"]))
    assert m.output_mode == "report"


def test_author_tags_allowed_unknown_key_rejected():
    SkillManifest(**base(author="me", tags=["x"]))
    with pytest.raises(ValidationError, match="max_token"):
        SkillManifest(**base(max_token=5))


@pytest.mark.parametrize("field,value", [
    ("profile", "root"), ("category", "mobile"), ("backend", "openai"), ("output", "patch"),
    ("tools", ["read_file", "nuke"]), ("tools", ["rg", "rg"]), ("id", "Bad Id"), ("id", "a//b"),
    ("verify", [""]), ("verify", "make test && "), ("name", ""),
])
def test_bad_values_rejected(field, value):
    if value == "make test && ":
        value = 5  # not a string or list
    with pytest.raises(ValidationError):
        SkillManifest(**base(**{field: value}))


def test_verify_string_becomes_list():
    assert SkillManifest(**base(verify="pytest -q")).verify == ["pytest -q"]


def test_read_only_rejects_writing_tools_and_diff_output():
    with pytest.raises(ValidationError, match="str_replace"):
        SkillManifest(**base(profile="read-only", tools=["read_file", "str_replace"]))
    with pytest.raises(ValidationError, match="shell"):
        SkillManifest(**base(profile="read-only", tools=["shell"]))
    with pytest.raises(ValidationError, match="report"):
        SkillManifest(**base(profile="read-only", output="diff"))


def test_mcp_server_entries_checked():
    m = SkillManifest(**base(mcp_servers=[{"name": "docs", "command": "soda-mcp", "args": ["-v"]}]))
    assert m.mcp_servers[0].name == "docs"
    with pytest.raises(ValidationError):
        SkillManifest(**base(mcp_servers=[{"name": "docs"}]))
    with pytest.raises(ValidationError):
        SkillManifest(**base(mcp_servers=[{"name": "docs", "command": "x", "shell": True}]))


# ── sandbox_writes ───────────────────────────────────────────────────────

ALLOWED_CACHES = ["~/.gradle/caches", "~/.gradle/wrapper/dists", "~/.m2/repository", "~/.cargo/registry",
                  "~/.cargo/git", "~/.npm/_cacache", "~/.cache/pip", "~/.konan/cache", "~/.pnpm-store"]


@pytest.mark.parametrize("raw", [*ALLOWED_CACHES, "~/.gradle/caches/modules-2", "~/.cache/pip/http"])
def test_sandbox_writes_allowed(home: Path, raw: str):
    p = check_sandbox_write(raw)
    assert p == home / raw[2:]


def test_sandbox_writes_absolute_under_home_allowed(home: Path):
    assert check_sandbox_write(str(home / ".npm" / "_cacache")) == home / ".npm" / "_cacache"


@pytest.mark.parametrize("raw", [
    "~", "~/", str(Path("/")), "/etc", "/tmp/x", ".gradle", "gradle", "~other/.gradle",
    "~/.ssh", "~/.ssh/keys", "~/.config", "~/.config/gh", "~/Library", "~/Library/Caches",
    "~/.claude", "~/.zshrc", "~/.bashrc", "~/.gitconfig", "~/.aws", "~/.cache/../.ssh", "~/./.ssh",
    "~/.gradle/../../etc", "",
    # cache roots that also hold code run later outside the sandbox (I2)
    "~/.gradle", "~/.gradle/init.d", "~/.gradle/native", "~/.cargo", "~/.cargo/bin", "~/.npm", "~/.npm/_npx",
    "~/.cache", "~/.cache/pre-commit", "~/.m2", "~/.konan", "~/.konan/dependencies", "~/work/build-cache",
    "~/bin", "~/.gradle/caches/../init.d",
    # case and unicode tricks: APFS and Seatbelt ignore case (C2)
    "~/library/LaunchAgents", "~/LIBRARY/LaunchAgents", "~/.SSH", "~/.Gradle/init.d", "~/.CARGO/bin",
    "~/.Cache/Pre-Commit", "~/.cargo/regi\u017ftry",  # long s casefolds to "s"
])
def test_sandbox_writes_rejected(home: Path, raw: str):
    with pytest.raises(ValueError):
        check_sandbox_write(raw)


def test_sandbox_writes_symlink_out_of_home_rejected(home: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / ".gradle").mkdir()
    (home / ".gradle" / "caches").symlink_to(outside)
    with pytest.raises(ValueError, match="resolves"):
        check_sandbox_write("~/.gradle/caches")


def test_sandbox_writes_symlink_to_secret_rejected(home: Path):
    (home / ".ssh").mkdir()
    (home / ".npm").mkdir()
    (home / ".npm" / "_cacache").symlink_to(home / ".ssh")
    with pytest.raises(ValueError):
        check_sandbox_write("~/.npm/_cacache")
    (home / ".cache").mkdir()
    (home / ".cache" / "pip").symlink_to(home / ".cargo" / "bin")
    with pytest.raises(ValueError):
        check_sandbox_write("~/.cache/pip")


def test_sandbox_writes_mixed_case_of_a_cache_is_allowed(home: Path):
    # the same directory on a case-insensitive volume
    assert check_sandbox_write("~/.Gradle/Caches") == home / ".Gradle" / "Caches"


def test_sandbox_writes_decomposed_unicode_home(tmp_path: Path, monkeypatch):
    import unicodedata

    composed = tmp_path / "jos\u00e9"
    composed.mkdir()
    monkeypatch.setenv("HOME", str(composed))
    decomposed = str(tmp_path / unicodedata.normalize("NFD", "jos\u00e9"))
    assert decomposed != str(composed)
    # the same home, spelled decomposed: still inside home, still checked
    assert check_sandbox_write(decomposed + "/.gradle/caches")
    for bad in ("/Library/LaunchAgents", "/library/launchagents", "/.ssh", "/.cargo/bin"):
        with pytest.raises(ValueError):
            check_sandbox_write(decomposed + bad)


def test_sandbox_writes_in_manifest(home: Path):
    m = SkillManifest(**base(sandbox_writes=["~/.gradle/caches"]))
    assert sandbox_write_paths(m.sandbox_writes) == (home / ".gradle" / "caches",)
    with pytest.raises(ValidationError, match="init.d"):
        SkillManifest(**base(sandbox_writes=["~/.gradle/init.d"]))
    with pytest.raises(ValidationError, match="ssh"):
        SkillManifest(**base(sandbox_writes=["~/.ssh"]))


# ── index / resolve ──────────────────────────────────────────────────────

def test_resolve_extends_merges(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "android", base(id="android", name="Android", category="android",
                                      verify=["./gradlew test"], tools=["read_file", "rg", "tree", "shell"],
                                      backend="claude", sandbox_writes=[]), "# parent\nparent rules\n")
    write_skill(root, "android/code-review",
                base(id="android/code-review", name="Review", category="android", extends="android",
                     profile="read-only", tools=["read_file", "rg", "todo"]),
                "# child\nchild rules\n")
    index = build_index(root)
    r = resolve("android/code-review", index)
    assert r.manifest.id == "android/code-review" and r.manifest.name == "Review"
    assert r.manifest.verify == ["./gradlew test"]  # inherited (child did not set it)
    assert r.manifest.backend == "claude"
    assert r.manifest.tools == ["read_file", "rg"]  # intersection; todo not in the parent
    assert r.manifest.profile == "read-only" and r.manifest.output_mode == "report"
    assert r.skill_md.index("parent rules") < r.skill_md.index("child rules")
    assert r.chain == ("android", "android/code-review")


def test_child_tools_null_inherits_parent_tools(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "p", base(id="p", name="P", tools=["read_file", "rg"]))
    write_skill(root, "p/null", base(id="p/null", name="N", extends="p", tools=None))
    write_skill(root, "p/omit", base(id="p/omit", name="O", extends="p"))
    write_skill(root, "p/wider", base(id="p/wider", name="W", extends="p", tools=["read_file", "shell"]))
    write_skill(root, "open", base(id="open", name="Open"))
    write_skill(root, "open/narrow", base(id="open/narrow", name="N", extends="open", tools=["rg"]))
    index = build_index(root)
    assert resolve("p/null", index).manifest.tools == ["read_file", "rg"]  # not every tool
    assert resolve("p/omit", index).manifest.tools == ["read_file", "rg"]
    assert resolve("p/wider", index).manifest.tools == ["read_file"]
    assert resolve("open/narrow", index).manifest.tools == ["rg"]


def test_child_overrides_scalar(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "web", base(id="web", name="Web", category="web", verify=["npm test"]))
    write_skill(root, "web/frontend", base(id="web/frontend", name="FE", category="web", extends="web",
                                           verify=["npm run lint"], backend="gemini"))
    r = resolve("web/frontend", build_index(root))
    assert r.manifest.verify == ["npm run lint"] and r.manifest.backend == "gemini"


def test_child_cannot_widen_profile(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "ro", base(id="ro", name="RO", profile="read-only", tools=["read_file"]))
    write_skill(root, "ro/w", base(id="ro/w", name="W", extends="ro", profile="full"))
    with pytest.raises(ManifestError, match="wider"):
        resolve("ro/w", build_index(root))


def test_extends_cycle_and_missing_parent(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "a", base(id="a", name="A", extends="b"))
    write_skill(root, "b", base(id="b", name="B", extends="a"))
    write_skill(root, "c", base(id="c", name="C", extends="nope"))
    index = build_index(root)
    with pytest.raises(ManifestError, match="cycle"):
        resolve("a", index)
    with pytest.raises(ManifestError, match="nope"):
        resolve("c", index)


def test_validate_all_reports_every_problem(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "ok", base(id="ok", name="OK"))
    write_skill(root, "nomd", base(id="nomd", name="No MD"), md=None)
    write_skill(root, "emptymd", base(id="emptymd", name="Empty"), md="  \n")
    write_skill(root, "noconfig", None)
    write_skill(root, "wrongid", base(id="other", name="Wrong"))
    write_skill(root, "badtool", base(id="badtool", name="Bad", tools=["laser"]))
    write_skill(root, "badprofile", base(id="badprofile", name="Bad", profile="root"))
    write_skill(root, "loop1", base(id="loop1", name="L1", extends="loop2"))
    write_skill(root, "loop2", base(id="loop2", name="L2", extends="loop1"))
    errors = validate_all(root)
    assert "ok" not in errors
    assert any("SKILL.md" in e for e in errors["nomd"])
    assert any("SKILL.md" in e for e in errors["emptymd"])
    assert any("config.yaml" in e for e in errors["noconfig"])
    assert any("path" in e for e in errors["wrongid"])
    assert any("laser" in e for e in errors["badtool"])
    assert any("profile" in e for e in errors["badprofile"])
    assert any("cycle" in e for e in errors["loop1"])


def test_broken_yaml_is_an_error_not_a_crash(tmp_path: Path):
    root = tmp_path / "skills"
    d = write_skill(root, "broken", None)
    (d / "config.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    d2 = write_skill(root, "listtop", None)
    (d2 / "config.yaml").write_text("- a\n- b\n", encoding="utf-8")
    errors = validate_all(root)
    assert errors["broken"] and errors["listtop"]


# ── the real skills/ directory ───────────────────────────────────────────

EXPECTED = {
    "android/code-review": ("read-only", "report"),
    "android/migration": ("workspace-write", "diff"),
    "web/frontend": ("workspace-write", "diff"),
    "web/backend": ("workspace-write", "diff"),
    "ios": ("workspace-write", "diff"),
    "devops": ("workspace-write", "diff"),
    "general": ("workspace-write", "diff"),
    "tools": ("workspace-write", "diff"),
}


def test_real_skills_validate():
    assert validate_all(PROJECT_SKILLS) == {}


def test_real_skills_migrated():
    index = build_index(PROJECT_SKILLS)
    assert set(index) == set(EXPECTED)
    for sid, (profile, output) in EXPECTED.items():
        m = resolve(sid, index).manifest
        assert (m.profile, m.output_mode) == (profile, output), sid
    review = resolve("android/code-review", index).manifest
    assert set(review.tools) == {"read_file", "rg", "tree", "todo"}
    for sid in ("android/code-review", "android/migration"):
        assert resolve(sid, index).manifest.sandbox_writes == ["~/.gradle/caches", "~/.gradle/wrapper/dists",
                                                                    "~/.konan/cache"]
        assert resolve(sid, index).manifest.verify
    for sid in ("web/frontend", "web/backend"):
        assert resolve(sid, index).manifest.sandbox_writes == ["~/.npm/_cacache", "~/.pnpm-store"]


# ── SkillManager ─────────────────────────────────────────────────────────

def test_skill_manager_by_id_and_short_name():
    sm = SkillManager()
    sm.discover_skills()
    assert set(sm.list_skills()) == set(EXPECTED)  # ios and devops are valid now
    by_id = sm.get_skill("android/code-review")
    assert by_id is not None and by_id is sm.get_skill("code-review")
    assert by_id.name == "code-review" and by_id.id == "android/code-review"
    assert by_id.config["profile"] == "read-only" and by_id.config["output"] == "report"
    assert by_id.manifest.tools and "str_replace" not in by_id.manifest.tools


def test_skill_manager_merges_extends(tmp_path: Path, monkeypatch):
    root = tmp_path / "skills"
    write_skill(root, "web", base(id="web", name="Web", category="web", verify=["npm test"]), "# web base\n")
    write_skill(root, "web/frontend", base(id="web/frontend", name="FE", category="web", extends="web"),
                "# frontend\n")
    write_skill(root, "bad", base(id="bad", name="Bad", profile="root"))
    sm = SkillManager(skills_dir=str(root))
    sm.discover_skills()
    assert sm.list_skills() == ["web", "web/frontend"]
    fe = sm.get_skill("frontend")
    assert "# web base" in fe.skill_md and "# frontend" in fe.skill_md
    assert fe.config["verify"] == ["npm test"]


def test_ambiguous_short_name_returns_none(tmp_path: Path):
    root = tmp_path / "skills"
    write_skill(root, "a/review", base(id="a/review", name="A"))
    write_skill(root, "b/review", base(id="b/review", name="B"))
    sm = SkillManager(skills_dir=str(root))
    sm.discover_skills()
    assert sm.get_skill("review") is None
    assert sm.get_skill("a/review") is not None


# ── cli skills validate ──────────────────────────────────────────────────

def test_cli_skills_validate_real_dir(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cli.py", "skills", "validate"])
    cli.main()
    out = capsys.readouterr().out
    assert "8 skill(s) valid" in out


def test_cli_skills_validate_fails(tmp_path: Path, monkeypatch, capsys):
    root = tmp_path / "skills"
    write_skill(root, "bad", base(id="bad", name="Bad", tools=["laser"]))
    monkeypatch.setattr(sys, "argv", ["cli.py", "skills", "validate", "--dir", str(root)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    assert "laser" in capsys.readouterr().out
