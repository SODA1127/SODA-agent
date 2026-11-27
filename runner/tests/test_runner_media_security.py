"""Regression tests for the fetch_media / fetch_file security review (C1, C2, I1, I2, M2, M3, remote.disabled).

Fake files only, under pytest's tmp dir: no real secret is ever read. The review's proof scripts
(sec/poc.py, sec/ack.py) are turned into the cases below.
"""

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path

import pytest

from sodarun import media as M
from sodarun.media import (
    CHUNK_BYTES, WINDOW, MediaIndex, MediaRefused, MediaServer, Payload, Transfer, check_path, download_dirs,
    open_download, open_media_file, preview_dirs,
)
from sodarun.mediarefs import path_ref
from sodarun.remote import AuditLog
from sodarun.transcript import media_targets

SID = "30e0516d-b86d-4f49-b045-35a9a3405911"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c63f8cfc0f01f0005000201"
                    "5d0e7e2c0000000049454e44ae426082")
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 64

# From sec/poc.py: what was downloadable with the session cwd = home.
SECRETS = [
    ".git-credentials", ".zsh_history", ".bash_history", ".pgpass", ".netrc", ".npmrc", ".docker/config.json",
    ".kube/config", ".config/gh/hosts.yml", ".claude/.credentials.json", ".ssh/id_rsa",
    ".config/gcloud/application_default_credentials.json", ".config/gcloud/legacy_credentials/a@b.com/adc.json",
    ".codex/auth.json", ".gemini/oauth_creds.json", "Library/Application Support/Google/Chrome/Default/Cookies",
    "Library/Application Support/Google/Chrome/Default/Login Data", "Library/Cookies/Cookies.binarycookies",
    "Library/Keychains/login.keychain-db", ".claude/projects/-Users-x/abc.jsonl", ".config/rclone/rclone.conf",
    ".m2/settings.xml", ".config/github-copilot/apps.json", ".SSH/id_rsa", ".Env", "proj/.env.local", ".git/config",
    "Library/Messages/chat.db", ".aws/credentials", ".config/op/config",
]


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    for f in SECRETS:
        p = h / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("FAKE\n")
    (h / "Documents" / "git" / "proj").mkdir(parents=True)
    return h


# ---- C1: allowlist, never the home or its ancestors ---------------------------------------------

def test_cwd_home_or_an_ancestor_is_never_a_root(home):
    assert download_dirs([], str(home), home=home) == []
    assert download_dirs([], str(home.parent), home=home) == []
    assert download_dirs([], "/", home=home) == []
    assert download_dirs([str(home), "/", str(home.parent)], None, home=home) == []  # bad roots in runner.json
    root = home / "Documents" / "git"
    assert download_dirs([str(root)], str(home), home=home) == [root.resolve()]
    assert download_dirs([str(root)], str(root / "proj"), home=home) == [root.resolve()]


def test_preview_places_are_roots_claude_scratch_desktop_screenshots_and_movies(home, tmp_path):
    scratch = tmp_path / "private-tmp" / "claude-501"
    scratch.mkdir(parents=True)
    dirs = preview_dirs([str(home / "Documents" / "git")], str(home), home=home, scratch=str(scratch))
    assert set(dirs) == {(home / "Documents" / "git").resolve(), scratch.resolve(), (home / "Desktop").resolve(),
                         (home / "Pictures" / "Screenshots").resolve(), (home / "Movies").resolve()}
    assert Path("/private/tmp") not in dirs and Path("/private/var/folders") not in dirs
    assert M.claude_scratch().endswith(f"/claude-{os.getuid()}")


@pytest.mark.parametrize("secret", SECRETS)
def test_every_poc_secret_is_refused_with_cwd_home(home, secret):
    with pytest.raises(MediaRefused) as e:
        open_download(str(home / secret), download_dirs([], str(home), home=home)).close()
    assert e.value.code == "outside_roots"


# ---- C2: the name denylist inside an allowed root ---------------------------------------------

@pytest.mark.parametrize("secret", SECRETS)
def test_every_poc_secret_is_refused_inside_a_root(tmp_path, secret):
    root = tmp_path / "git"
    p = root / "proj" / secret
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("FAKE\n")
    with pytest.raises(MediaRefused) as e:
        open_download(str(p), download_dirs([str(root)], None, home=tmp_path / "home")).close()
    assert e.value.code == "sensitive"


@pytest.mark.parametrize("name", ["notes.txt", "report.pdf", "build.zip", "README.md", "app.toml"])
def test_ordinary_files_inside_a_root_still_download(tmp_path, name):
    root = tmp_path / "git"
    p = root / "proj" / name
    p.parent.mkdir(parents=True)
    p.write_text("ok")
    f = open_download(str(p), download_dirs([str(root)], None, home=tmp_path / "home"))
    assert os.pread(f.fd, 10, 0) == b"ok"
    f.close()


def test_a_hardlinked_file_is_refused(tmp_path):
    root = tmp_path / "git"
    (root / "proj").mkdir(parents=True)
    secret = tmp_path / "home" / ".ssh" / "id_rsa"
    secret.parent.mkdir(parents=True)
    secret.write_text("FAKE KEY\n")
    os.link(secret, root / "proj" / "notes.txt")
    with pytest.raises(MediaRefused) as e:
        open_download(str(root / "proj" / "notes.txt"), download_dirs([str(root)], None, home=tmp_path / "home"))
    assert e.value.code == "hardlink"
    shot = root / "proj" / "a.png"
    shot.write_bytes(PNG)
    os.link(shot, root / "proj" / "b.png")
    with pytest.raises(MediaRefused):
        open_media_file(str(shot), download_dirs([str(root)], None, home=tmp_path / "home"))


def test_poisoned_refs_exist_but_cannot_be_fetched(home):
    line = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
            "content": f"see ~/.zsh_history and {home}/.config/gcloud/application_default_credentials.json"}]}, "toolUseResult": {"stdout": "x"}}
    said = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text",
            "text": f"Your file is at {home}/.codex/auth.json"}]}}
    assert media_targets(1, line) and media_targets(2, said)  # the mapper may see some…
    for _ref, (_kind, path) in media_targets(1, line) + media_targets(2, said):
        with pytest.raises(MediaRefused):  # …the fetch never serves them
            open_download(path, download_dirs([], str(home), home=home)).close()


# ---- I2: no symlink anywhere in the path, checks run again on the fd ----------------------------

def test_a_middle_dir_swapped_for_a_symlink_after_the_check_is_refused(tmp_path):
    root = tmp_path / "git"
    proj = root / "proj"
    d = proj / "d"
    d.mkdir(parents=True)
    (d / "config").write_text("benign\n")
    secret_dir = tmp_path / "home" / "keys"
    secret_dir.mkdir(parents=True)
    (secret_dir / "config").write_text("FAKE SSH CONFIG\n")
    allowed = download_dirs([str(root)], None, home=tmp_path / "home")
    real = check_path(str(d / "config"), allowed)
    shutil.rmtree(d)
    d.symlink_to(secret_dir)  # the swap
    with pytest.raises(MediaRefused) as e:
        M.open_checked(real, str(d / "config"), allowed).close()
    assert e.value.code == "symlink"


def test_the_fd_path_is_checked_again(tmp_path, monkeypatch):
    root = tmp_path / "git"
    (root / "proj").mkdir(parents=True)
    f = root / "proj" / "notes.txt"
    f.write_text("x")
    allowed = download_dirs([str(root)], None, home=tmp_path / "home")
    monkeypatch.setattr(M, "fd_path", lambda fd: str(tmp_path / "home" / ".ssh" / "id_rsa"))
    with pytest.raises(MediaRefused) as e:
        open_download(str(f), allowed)
    assert e.value.code == "outside_roots"


# ---- I1: an ack can never get ahead of what was sent -----------------------------------------

def test_a_fake_ack_does_not_open_the_window():
    """sec/ack.py: ack 10000 before anything is sent; the runner must still stop after WINDOW chunks."""
    async def main():
        sent = []

        async def send(s):
            sent.append(json.loads(s))
        srv = MediaServer(send=send, index_for=None, session_cwd=None, roots=list, disable_file=Path("/nope"),
                          audit=AuditLog(Path("/dev/null")), run=None, ack_timeout=0.2)
        t = Transfer("r1")
        srv.transfers["r1"] = t
        srv.ack("r1", 10000)
        with pytest.raises(MediaRefused) as e:
            await srv.stream(t, "p:0000000000000000", Payload("video/mp4", 200 * CHUNK_BYTES, data=b"\0" * (200 * CHUNK_BYTES)))
        return sent, e.value.code

    sent, code = asyncio.run(main())
    assert code == "timeout"
    assert len([f for f in sent if f["type"] == "media_chunk"]) == WINDOW


def test_an_ack_is_capped_at_the_last_chunk_sent():
    t = Transfer("r1")
    srv = MediaServer(send=None, index_for=None, session_cwd=None, roots=list, disable_file=Path("/nope"),
                      audit=AuditLog(Path("/dev/null")), run=None)
    srv.transfers["r1"] = t
    t.sent = 3
    srv.ack("r1", 999)
    assert t.acked == 2
    srv.ack("r1", -5)
    assert t.acked == 2


# ---- server-level: roots only for downloads, remote.disabled, M2, M3 ---------------------------

class Rig:
    def __init__(self, tmp_path, roots, cwd, lines, *, disabled=False, run=None, run_fd=None, ffmpeg=None, scratch=None):
        self.frames = []
        t = tmp_path / "t.jsonl"
        t.write_text("".join(json.dumps(ln) + "\n" for ln in lines))
        index = MediaIndex(t)
        index.build()
        disable = tmp_path / "remote.disabled"
        if disabled:
            disable.write_text("")

        async def send(text):
            m = json.loads(text)
            self.frames.append(m)
            if m["type"] == "media_chunk":
                self.server.ack(m["reqId"], m["index"])

        async def index_for(_):
            return index
        self.server = MediaServer(send=send, index_for=index_for, session_cwd=lambda s: str(cwd) if s == SID else None,
                                  roots=lambda: roots, disable_file=disable, audit=AuditLog(tmp_path / "audit.jsonl"),
                                  run=run, ffmpeg=ffmpeg, home=tmp_path / "home",
                                  preview_extra=(str(scratch),) if scratch else ())
        if run_fd:
            self.server.run_fd = run_fd

    def go(self, ref, kind="fetch_file", variant=None):
        self.frames.clear()
        msg = {"type": kind, "reqId": "q" * 12, "sessionId": SID, "ref": ref, "stepUp": True}
        if variant:
            msg["variant"] = variant
        asyncio.run(self.server.fetch(msg))
        return self.frames[-1].get("reason") if self.frames[-1]["type"] == "media_error" else "ok"


def read(path):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": "Read",
                                                          "input": {"file_path": str(path)}}]}}


def test_downloads_use_the_roots_only_not_the_cwd(tmp_path):
    home = tmp_path / "home"
    proj = home / "proj"  # cwd under home, not under a root
    proj.mkdir(parents=True)
    (proj / "notes.txt").write_text("x")
    rig = Rig(tmp_path, [], proj, [read(proj / "notes.txt")])
    assert rig.go(path_ref(str(proj / "notes.txt"))) == "outside_roots"
    root = tmp_path / "git"
    (root / "p").mkdir(parents=True)
    (root / "p" / "notes.txt").write_text("x")
    rig = Rig(tmp_path, [str(root)], root / "p", [read(root / "p" / "notes.txt")])
    assert rig.go(path_ref(str(root / "p" / "notes.txt"))) == "ok"


def test_previews_reach_claude_scratch_but_not_other_tmp(tmp_path):
    scratch = tmp_path / "claude-501"
    other = tmp_path / "other-tmp"
    for d in (scratch, other):
        d.mkdir()
        (d / "s.png").write_bytes(PNG)
    rig = Rig(tmp_path, [], tmp_path, [read(scratch / "s.png"), read(other / "s.png")], scratch=scratch)
    assert rig.go(path_ref(str(scratch / "s.png")), "fetch_media") == "ok"
    assert rig.go(path_ref(str(other / "s.png")), "fetch_media") == "outside_roots"
    assert rig.go(path_ref(str(other / "s.png"))) == "outside_roots"


def test_media_in_preview_places_also_downloads_but_nothing_else(tmp_path):
    """Saving the original of a video preview: the same bytes the preview already streams, after step-up.
    Only real videos (magic bytes); images (their preview is downscaled) and any other file there stay
    a roots-only download."""
    scratch = tmp_path / "claude-501"
    scratch.mkdir()
    (scratch / "clip one.mp4").write_bytes(MP4)
    (scratch / "s.png").write_bytes(PNG)
    (scratch / "notes.txt").write_text("x")
    (scratch / "fake.mp4").write_text("not a video")
    (scratch / ".env").mkdir()
    (scratch / ".env" / "v.mp4").write_bytes(MP4)
    lines = [read(scratch / n) for n in ("clip one.mp4", "s.png", "notes.txt", "fake.mp4", ".env/v.mp4")]
    rig = Rig(tmp_path, [], tmp_path, lines, scratch=scratch)
    assert rig.go(path_ref(str(scratch / "clip one.mp4"))) == "ok"
    begin = next(f for f in rig.frames if f["type"] == "media_begin")
    assert begin["mime"] == "video/mp4" and begin["size"] == len(MP4)
    assert rig.go(path_ref(str(scratch / "s.png"))) == "outside_roots"
    assert rig.go(path_ref(str(scratch / "notes.txt"))) == "outside_roots"
    assert rig.go(path_ref(str(scratch / "fake.mp4"))) == "outside_roots"
    assert rig.go(path_ref(str(scratch / ".env" / "v.mp4"))) == "sensitive"
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "via=preview ext=mp4" in audit
    rig.frames.clear()
    asyncio.run(rig.server.fetch({"type": "fetch_file", "reqId": "q" * 12, "sessionId": SID,
                                  "ref": path_ref(str(scratch / "clip one.mp4"))}))
    assert rig.frames[-1]["reason"] == "stepup_required"


def test_remote_disabled_blocks_every_download(tmp_path):
    root = tmp_path / "git"
    (root / "p").mkdir(parents=True)
    (root / "p" / "notes.txt").write_text("x")
    inline = {"type": "user", "message": {"content": [{"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": __import__("base64").b64encode(PNG).decode()}}]}}
    rig = Rig(tmp_path, [str(root)], root / "p", [read(root / "p" / "notes.txt"), inline], disabled=True)
    assert rig.go(path_ref(str(root / "p" / "notes.txt"))) == "remote_disabled"
    assert rig.go("2:0") == "remote_disabled"
    assert rig.go("2:0", "fetch_media") == "ok"  # viewing the transcript's own image stays


def test_tool_stderr_is_never_logged(tmp_path, caplog):
    root = tmp_path / "git"
    (root / "p").mkdir(parents=True)
    big = root / "p" / "private-name-shot.png"
    big.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (5000).to_bytes(4, "big") + (5000).to_bytes(4, "big") + b"\x00" * 64)

    async def failing(argv, timeout=0):
        return 1, "", f"error reading {argv[-3]} /Users/me/.ssh/id_rsa"
    rig = Rig(tmp_path, [str(root)], root / "p", [read(big)], run=failing)
    rig.server.sips = "/usr/bin/sips"
    with caplog.at_level(logging.DEBUG):
        assert rig.go(path_ref(str(big)), "fetch_media") == "convert_failed"
    assert ".ssh" not in caplog.text and "private-name" not in caplog.text and "exited 1" in caplog.text


def test_the_poster_reads_the_checked_fd_not_the_path(tmp_path):
    root = tmp_path / "git"
    (root / "p").mkdir(parents=True)
    clip = root / "p" / "c.mp4"
    clip.write_bytes(MP4)
    seen = {}

    async def fake_run_fd(argv, fd, timeout):
        seen["argv"], seen["fd_bytes"] = argv, os.pread(fd, 8, 0)
        Path(argv[-1]).write_bytes(b"\xff\xd8\xff\xe0poster")
        return 0
    rig = Rig(tmp_path, [str(root)], root / "p", [read(clip)], run_fd=fake_run_fd, ffmpeg="/opt/homebrew/bin/ffmpeg")
    assert rig.go(path_ref(str(clip)), "fetch_media", "poster") == "ok"
    src = seen["argv"][seen["argv"].index("-i") + 1]
    assert src.startswith("/dev/fd/") and str(clip) not in " ".join(seen["argv"])
    assert seen["fd_bytes"] == MP4[:8]


# ---- subagent chats (`<sid>.agent.<id>`) never fetch -----------------------------------------

def test_sub_session_ids_cannot_fetch_and_sidechain_lines_make_no_refs():
    from sodarun.protocol import parse_hub_message
    from sodarun.transcript import map_line
    sub = f"{SID}.agent.a1b2c3d4e5f6a7b8"
    for t in ("fetch_media", "fetch_file"):
        assert parse_hub_message(json.dumps({"type": t, "reqId": "abcdef123456", "sessionId": sub, "ref": "1:0", "stepUp": True})) is None
    line = {"type": "assistant", "isSidechain": True, "message": {"content": [
        {"type": "text", "text": "/Users/me/p/shot.png and /Users/me/p/report.pdf"},
        {"type": "tool_use", "id": "t", "name": "Read", "input": {"file_path": "/Users/me/p/a.png"}}]}}
    kinds = [e["kind"] for e in map_line(1, line, sidechain=True)]
    assert "media" not in kinds and "file" not in kinds and "message" in kinds


# ---- re-review N1: more secret files (each one, and a case variant) ---------------------------

N1_SECRETS = [
    ".dev.vars", ".envrc", "local.properties", "keystore.properties", "gradle.properties", "prod.tfvars",
    "terraform.tfstate", "terraform.tfstate.backup", "google-services.json", "GoogleService-Info.plist", ".mcp.json",
    ".claude/settings.local.json", "service-account-prod.json", ".htpasswd", ".s3cfg", ".boto", "vault.kdbx",
    "signing.asc", "secring.gpg", "dist.mobileprovision", "pip.conf", ".yarnrc.yml", "kubeconfig", "kubeconfig-prod.yaml",
    "key.p8", "cert.cer", "cert.der", "server.crt", "AuthKey_ABC123.p8",
]


@pytest.mark.parametrize("name", N1_SECRETS)
def test_n1_denylist(name):
    from sodarun.mediarefs import is_sensitive
    assert is_sensitive(f"/r/proj/{name}")
    assert is_sensitive(f"/r/proj/{name.upper()}")
    assert is_sensitive(f"/r/proj/{name}".replace("/r/proj/", "/r/proj/sub/"))


@pytest.mark.parametrize("name", N1_SECRETS)
def test_n1_files_are_refused_inside_a_root(tmp_path, name):
    root = tmp_path / "git"
    p = root / "proj" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("FAKE\n")
    with pytest.raises(MediaRefused) as e:
        open_download(str(p), download_dirs([str(root)], None, home=tmp_path / "home")).close()
    assert e.value.code == "sensitive"


@pytest.mark.parametrize("name", ["settings.json", "build.gradle", "main.tf", "Info.plist", "package.json", "pyproject.toml"])
def test_n1_ordinary_project_files_still_pass(name):
    from sodarun.mediarefs import is_sensitive
    assert not is_sensitive(f"/r/proj/{name}")


# ---- re-review N4: errors log the exception type and exit codes only ------------------------

def test_n4_unexpected_errors_log_the_type_only(tmp_path, caplog, monkeypatch):
    root = tmp_path / "git"
    (root / "p").mkdir(parents=True)
    f = root / "p" / "private-name.txt"
    f.write_text("x")

    def boom(*_a, **_k):
        raise OSError(2, "No such file", str(f))  # an error whose text carries a path
    rig = Rig(tmp_path, [str(root)], root / "p", [read(f)])
    monkeypatch.setattr(M, "open_download", boom)
    monkeypatch.setattr(M, "open_media_file", boom)
    with caplog.at_level(logging.DEBUG):
        assert rig.go(path_ref(str(f))) == "runner_error"
        rig.go(path_ref(str(f)), "fetch_media")
    assert "private-name" not in caplog.text and "failed: FileNotFoundError" in caplog.text
    assert "Traceback" not in caplog.text


def test_n4_attachment_tools_log_exit_codes_only(tmp_path, caplog):
    from sodarun.attachments import Attachments

    async def failing(argv, timeout=0):
        return 1, "", f"cannot open {argv[-1]} near /Users/me/.ssh/id_rsa"
    a = Attachments(roots=lambda: [], sessions=lambda: [], disable_file=tmp_path / "x", audit=AuditLog(tmp_path / "a.jsonl"),
                    state_file=tmp_path / "s.json", run=failing, ffmpeg="/opt/homebrew/bin/ffmpeg")
    video = tmp_path / "private-clip.mp4"
    video.write_bytes(MP4)
    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(a.frames(video)) == []
    assert ".ssh" not in caplog.text and "private-clip" not in caplog.text and "exited 1" in caplog.text


# ---- re-review N3: the hub's per-transfer window ------------------------------------------

def test_n3_the_runner_keeps_to_the_window_the_hub_gave():
    from sodarun.protocol import parse_hub_message
    base = {"type": "fetch_media", "reqId": "abcdef123456", "sessionId": SID, "ref": "1:0"}
    assert parse_hub_message(json.dumps({**base, "window": 1}))["window"] == 1
    assert parse_hub_message(json.dumps({**base, "window": 99}))["window"] == WINDOW  # never above WINDOW
    assert "window" not in parse_hub_message(json.dumps(base))
    assert parse_hub_message(json.dumps({**base, "type": "fetch_file", "stepUp": True, "window": 2}))["window"] == 2

    async def main():
        sent = []

        async def send(s):
            sent.append(json.loads(s))
        srv = MediaServer(send=send, index_for=None, session_cwd=None, roots=list, disable_file=Path("/nope"),
                          audit=AuditLog(Path("/dev/null")), run=None, ack_timeout=0.2)
        t = Transfer("r1", window=1)
        srv.transfers["r1"] = t
        with pytest.raises(MediaRefused):
            await srv.stream(t, "1:0", Payload("video/mp4", 10 * CHUNK_BYTES, data=b"\0" * (10 * CHUNK_BYTES)))
        return sent

    assert len([f for f in asyncio.run(main()) if f["type"] == "media_chunk"]) == 1
