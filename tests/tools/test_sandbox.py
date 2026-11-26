"""Tests for core.tools.sandbox (macOS sandbox-exec)."""
from __future__ import annotations

import logging
import os
import secrets
import select
import shutil
import socket
import sys
from pathlib import Path

import pytest

from core.tools import sandbox as sb
from core.tools.base import ToolContext
from core.tools.shell import ShellTool

HAVE_SANDBOX = Path("/usr/bin/sandbox-exec").is_file()
needs_sandbox = pytest.mark.skipif(not HAVE_SANDBOX, reason="/usr/bin/sandbox-exec is absent")


# ── profile text (no sandbox-exec needed) ────────────────────────────────

def test_profile_shape(tmp_path: Path):
    wt = tmp_path / "wt"
    wt.mkdir()
    text = sb.build_profile(sb.SandboxRoots.resolve(wt))
    assert text.startswith("(version 1)\n(allow default)\n")
    assert "(deny network*)" in text
    assert "(deny file-write*)" in text
    real = os.path.realpath(wt)
    assert f'(subpath "{real}")' in text
    for p in ('(literal "/dev/null")', '(literal "/dev/tty")', '(subpath "/dev/fd")'):
        assert p in text
    # no shared temp roots: only the sprint's own temp dir (an extra write)
    assert "/private/tmp" not in text and "/private/var/folders" not in text.replace(real, "")
    # the allow comes after the deny, so it wins for those paths
    assert text.index("(deny file-write*)") < text.index("(allow file-write*")


def test_profile_resolves_symlinks(tmp_path: Path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    text = sb.build_profile(sb.SandboxRoots.resolve(link))
    assert f'(subpath "{os.path.realpath(real)}")' in text
    assert f'"{link}"' not in text


def test_tmp_maps_to_private_tmp():
    assert sb.sbpl_path("/tmp") == '"/private/tmp"'


@pytest.mark.parametrize("raw, quoted", [
    ('/a/b"c', '"/a/b\\"c"'),
    ("/a/b\\c", '"/a/b\\\\c"'),
    ("/a/(x) ;y", '"/a/(x) ;y"'),
])
def test_sbpl_string_escapes(raw: str, quoted: str):
    assert sb.sbpl_string(raw) == quoted


@pytest.mark.parametrize("bad", ["/a\nb", "/a\x00b", "/a\rb"])
def test_sbpl_string_refuses_control_chars(bad: str):
    with pytest.raises(ValueError):
        sb.sbpl_string(bad)


def test_extra_writes(tmp_path: Path):
    extra = tmp_path / "gradle-home"
    extra.mkdir()
    text = sb.build_profile(sb.SandboxRoots.resolve(tmp_path, [extra]))
    assert f'(subpath "{os.path.realpath(extra)}")' in text


def test_wrap_without_sandbox_exec_warns_once(monkeypatch, tmp_path: Path, caplog):
    monkeypatch.setattr(sb, "SANDBOX_EXEC", str(tmp_path / "no-such-sandbox-exec"))
    monkeypatch.setattr(sb, "_warned", False)
    argv = ["/bin/bash", "-c", "true"]
    with caplog.at_level(logging.WARNING, logger=sb.__name__):
        roots = sb.SandboxRoots.resolve(tmp_path)
        assert sb.wrap_argv(argv, roots) == argv
        assert sb.wrap_argv(argv, roots) == argv
    warnings = [r for r in caplog.records if "sandbox-exec" in r.getMessage()]
    assert len(warnings) == 1


def test_shell_without_sandbox_exec_still_runs(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sb, "SANDBOX_EXEC", str(tmp_path / "no-such-sandbox-exec"))
    monkeypatch.setattr(sb, "_warned", False)
    ctx = ToolContext(cwd=tmp_path, sandbox=True)
    r = ShellTool().run({"command": "echo hi"}, ctx)
    assert r.ok and "hi" in r.text


@needs_sandbox
def test_wrap_argv(tmp_path: Path):
    roots = sb.SandboxRoots.resolve(tmp_path)
    argv = sb.wrap_argv(["/bin/bash", "-c", "true"], roots)
    assert argv[0] == "/usr/bin/sandbox-exec" and argv[1] == "-p"
    assert argv[2] == sb.build_profile(roots)
    assert argv[3:] == ["/bin/bash", "-c", "true"]


def test_context_default_is_unsandboxed(tmp_path: Path):
    assert ToolContext(cwd=tmp_path).sandbox is False


# ── behaviour under the real sandbox ─────────────────────────────────────
# tmp_path lives under /private/var/folders, which the profile always
# allows, so a write there proves nothing. These tests put the worktree
# and the "outside" target in ~/Library/Caches instead.

@pytest.fixture
def area():
    base = Path.home() / "Library" / "Caches" / "soda-agent-tests" / secrets.token_hex(4)
    wt = base / "worktree"
    outside = base / "outside"
    tmp = base / "sprint-tmp"
    wt.mkdir(parents=True)
    outside.mkdir()
    tmp.mkdir()
    yield wt.resolve(), outside.resolve()
    shutil.rmtree(base, ignore_errors=True)


def _sh(wt: Path, command: str, timeout_s: int = 60):
    tmp = wt.parent / "sprint-tmp"
    return ShellTool().run({"command": command, "timeout_s": timeout_s},
                           ToolContext(cwd=wt, max_result_bytes=1 << 20, sandbox=True, tmp_dir=tmp))


@needs_sandbox
def test_write_outside_worktree_fails(area):
    wt, outside = area
    r = _sh(wt, f"echo x > {outside}/f.txt")
    assert not r.ok
    assert "Operation not permitted" in r.text
    assert not (outside / "f.txt").exists()
    r = _sh(wt, f"python3 -c \"open('{outside}/g.txt','w').write('x')\"")
    assert not r.ok and not (outside / "g.txt").exists()
    r = _sh(wt, "touch ../escape.txt")
    assert not r.ok and not (wt.parent / "escape.txt").exists()


@needs_sandbox
def test_write_inside_worktree_works(area):
    wt, _ = area
    r = _sh(wt, "mkdir -p a/b && echo hello > a/b/f.txt && cat a/b/f.txt && echo e >/dev/null")
    assert r.ok, r.text
    assert (wt / "a" / "b" / "f.txt").read_text() == "hello\n"


@needs_sandbox
def test_sprint_temp_dir_is_writable(area):
    wt, _ = area
    tmp = wt.parent / "sprint-tmp"
    # macOS mktemp without a template uses the Darwin user temp dir, not
    # $TMPDIR, and is refused (fail closed); with a template it works.
    r = _sh(wt, "echo $TMPDIR $TMP $TEMP; f=$(mktemp \"$TMPDIR/x.XXXXXX\") && echo x > $f && echo $f && "
                "python3 -c 'import tempfile; print(tempfile.mkstemp()[1])'")
    assert r.ok, r.text
    lines = r.text.splitlines()
    assert lines[1] == f"{tmp} {tmp} {tmp}"
    assert all(line.startswith(str(tmp)) for line in lines[2:4]), r.text


@needs_sandbox
@pytest.mark.parametrize("target", ["/private/tmp", "/tmp", "SYSTEM_TMPDIR"])
def test_shared_temp_dirs_are_not_writable(area, target):
    wt, _ = area
    if target == "SYSTEM_TMPDIR":
        import tempfile
        target = tempfile.gettempdir()  # /private/var/folders/.../T
    name = f"soda-sbx-{secrets.token_hex(4)}"
    victim = Path(target) / name
    try:
        r = _sh(wt, f"echo x > {victim}")
        assert not r.ok and "Operation not permitted" in r.text, r.text
        assert not victim.exists()
    finally:
        if victim.exists():
            victim.unlink()


def test_shell_sets_temp_env_without_sandbox(tmp_path: Path):
    tmp = tmp_path / "t"
    tmp.mkdir()
    r = ShellTool().run({"command": "echo $TMPDIR:$TMP:$TEMP"}, ToolContext(cwd=tmp_path, tmp_dir=tmp))
    assert r.text.splitlines()[1] == f"{tmp}:{tmp}:{tmp}"


@needs_sandbox
def test_network_connect_fails(area):
    wt, _ = area
    # EPERM comes from the sandbox, not from a missing network
    code = ("import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 80), timeout=5)\n"
            "except PermissionError:\n"
            "    print('EPERM')\n"
            "except OSError as e:\n"
            "    print('OTHER', e)\n"
            "else:\n"
            "    print('CONNECTED')\n")
    (wt / "probe.py").write_text(code)
    r = _sh(wt, "python3 probe.py")
    assert "EPERM" in r.text, r.text


@needs_sandbox
def test_localhost_connect_fails(area):
    wt, _ = area
    srv = socket.socket()
    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        r = _sh(wt, f"python3 -c \"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=3)\"")
        assert not r.ok
        assert "Operation not permitted" in r.text or "PermissionError" in r.text
        ready, _, _ = select.select([srv], [], [], 0)
        assert not ready  # no connection reached the listener
    finally:
        srv.close()


@needs_sandbox
def test_curl_fails(area):
    wt, _ = area
    if not shutil.which("curl"):
        pytest.skip("curl not installed")
    r = _sh(wt, "curl -sS -m 5 http://1.1.1.1/ -o /dev/null")
    assert not r.ok


@needs_sandbox
def test_pytest_passes_inside_sandbox(area):
    wt, _ = area
    (wt / "pkg").mkdir()
    (wt / "pkg" / "__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (wt / "tests").mkdir()
    (wt / "tests" / "test_add.py").write_text(
        "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    # this run's interpreter, so pytest is importable
    r = _sh(wt, f"PYTHONPATH=. {sys.executable} -m pytest -q", timeout_s=120)
    assert r.ok, r.text
    assert "1 passed" in r.text


# ── C1: write roots are resolved once and cannot be swapped ──────────────

def test_profile_uses_stored_roots_without_resolving_again(tmp_path: Path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    roots = sb.SandboxRoots.resolve(wt)

    def boom(*a, **kw):
        raise AssertionError("build_profile must not resolve paths again")

    monkeypatch.setattr(os.path, "realpath", boom)
    text = sb.build_profile(roots)
    real = roots.paths[0]
    assert f'(subpath "{real}")' in text
    # each root itself cannot be removed, renamed or replaced: the literal
    # deny comes after the allow, so it wins for the root path
    assert f'(deny file-write* (literal "{real}"))' in text
    assert text.index("(allow file-write*") < text.index(f'(deny file-write* (literal "{real}"))')


def test_roots_resolve_refuses_missing_or_non_dir(tmp_path: Path):
    with pytest.raises(ValueError):
        sb.SandboxRoots.resolve(tmp_path / "missing")
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(ValueError):
        sb.SandboxRoots.resolve(tmp_path, [f])


def test_roots_check_detects_a_swap(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    roots = sb.SandboxRoots.resolve(tmp_path / "root")
    roots.check()  # unchanged: fine
    root.rename(tmp_path / "old")
    root.symlink_to(outside)
    with pytest.raises(sb.SandboxRootChanged):
        roots.check()
    root.unlink()
    root.mkdir()  # a new directory at the same path is not the same root
    with pytest.raises(sb.SandboxRootChanged):
        roots.check()


@pytest.fixture
def swap_area():
    base = Path.home() / "Library" / "Caches" / "soda-agent-tests" / secrets.token_hex(4)
    dirs = {name: base / name for name in ("worktree", "sprint-tmp", "cache", "outside")}
    for d in dirs.values():
        d.mkdir(parents=True)
    dirs = {k: v.resolve() for k, v in dirs.items()}
    yield dirs
    shutil.rmtree(base, ignore_errors=True)


def _swap_ctx(d: dict) -> ToolContext:
    roots = sb.SandboxRoots.resolve(d["worktree"], (d["sprint-tmp"], d["cache"]))
    return ToolContext(cwd=d["worktree"], max_result_bytes=1 << 20, sandbox=True, tmp_dir=d["sprint-tmp"],
                       sandbox_extra_writes=(d["cache"],), sandbox_roots=roots)


@needs_sandbox
@pytest.mark.parametrize("which", ["sprint-tmp", "worktree", "cache"])
def test_root_cannot_be_swapped_from_inside(swap_area, which):
    d = swap_area
    ctx = _swap_ctx(d)
    root, outside = d[which], d["outside"]
    (root / "keep.txt").write_text("x")
    swap = f"cd / && rm -rf '{root}' ; mv '{root}' '{root}.old' ; ln -s '{outside}' '{root}'; ls -la '{root}'"
    r = ShellTool().run({"command": swap}, ctx)
    assert root.is_dir() and not root.is_symlink(), r.text
    # the next commands still cannot reach outside
    for target in (f"{root}/pwn", "$TMPDIR/pwn"):
        ShellTool().run({"command": f"echo x > {target}"}, ctx)
    assert not (outside / "pwn").exists()
    assert list(outside.iterdir()) == []


@needs_sandbox
def test_swap_from_outside_fails_closed(swap_area):
    d = swap_area
    ctx = _swap_ctx(d)
    r = ShellTool().run({"command": "echo one > $TMPDIR/a"}, ctx)
    assert r.ok, r.text
    tmp, outside = d["sprint-tmp"], d["outside"]
    # some other process swaps the root between two commands
    tmp.rename(tmp.parent / "sprint-tmp.old")
    tmp.symlink_to(outside)
    r = ShellTool().run({"command": "echo two > $TMPDIR/b"}, ctx)
    assert not r.ok
    assert "changed" in r.text
    assert not (outside / "b").exists()


@needs_sandbox
def test_swapped_root_profile_still_blocks_writes(swap_area):
    """Even without the identity check, the stored profile does not follow
    the new symbolic link: Seatbelt matches the real target path."""
    import subprocess

    d = swap_area
    roots = sb.SandboxRoots.resolve(d["worktree"], (d["sprint-tmp"],))
    tmp, outside = d["sprint-tmp"], d["outside"]
    tmp.rename(tmp.parent / "sprint-tmp.old")
    tmp.symlink_to(outside)
    argv = sb.wrap_argv(["/bin/bash", "-c", f"echo x > '{tmp}/pwn'"], roots)
    p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert p.returncode != 0
    assert not (outside / "pwn").exists()
