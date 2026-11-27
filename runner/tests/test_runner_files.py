"""Downloads: file refs in the mapper, the denylist, step-up, caps, the hourly budget, framing.

Synthetic transcripts and files only.
"""

import asyncio
import base64
import hashlib
import json
import os

import pytest

from sodarun import media as media_mod
from sodarun.media import CHUNK_BYTES, MediaIndex, MediaServer
from sodarun.mediarefs import find_file_paths, is_sensitive, path_ref
from sodarun.protocol import parse_hub_message
from sodarun.remote import AuditLog
from sodarun.transcript import map_line

TS = "2026-11-26T09:00:00.000Z"
SID = "30e0516d-b86d-4f49-b045-35a9a3405911"


def user(content, **extra):
    return {"type": "user", "timestamp": TS, "message": {"role": "user", "content": content}, **extra}


def assistant(*blocks):
    return {"type": "assistant", "timestamp": TS, "message": {"role": "assistant", "content": list(blocks)}}


def files(events):
    return [e for e in events if e["kind"] == "file"]


# ---- mapper --------------------------------------------------------------------------------

def test_file_refs_from_every_source():
    read = assistant({"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/Users/me/p/Makefile"}})
    (f,) = files(map_line(1, read))
    assert f == {"kind": "file", "ref": path_ref("/Users/me/p/Makefile"), "name": "Makefile", "ext": "", "toolId": "t1",
                 "seq": 1, "sub": 1, "ts": TS}
    write = assistant({"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "/Users/me/p/report.pdf", "content": "x"}})
    assert [(e["name"], e["ext"]) for e in files(map_line(2, write))] == [("report.pdf", "pdf")]
    bash = assistant({"type": "tool_use", "id": "t3", "name": "Bash",
                      "input": {"command": "zip -r /tmp/out/build.zip dist && cp a.txt ~/Desktop/notes.md"}})
    assert [e["name"] for e in files(map_line(3, bash))] == ["build.zip", "notes.md"]
    out = user([{"type": "tool_result", "tool_use_id": "t3", "content": "wrote /tmp/out/build.zip (2 MB)."}],
               toolUseResult={"stdout": "wrote /tmp/out/build.zip (2 MB).", "stderr": ""})
    assert [e["name"] for e in files(map_line(4, out))] == ["build.zip"]
    text = assistant({"type": "text", "text": "보고서: '/Users/me/My Docs/q3 report.xlsx' 그리고 /Users/me/p/a.tar.gz."})
    assert [(e["name"], e["ext"]) for e in files(map_line(5, text))] == [("q3 report.xlsx", "xlsx"), ("a.tar.gz", "gz")]
    # Images and videos stay media, not file chips.
    mixed = assistant({"type": "text", "text": "/x/a.png /x/b.csv"})
    assert [e["kind"] for e in map_line(6, mixed)] == ["message", "media", "file"]


def test_directories_and_non_files_are_skipped_and_dedup():
    assert find_file_paths("cd /Users/me/project/ && ls /usr/local/bin /opt/homebrew/bin/python3.11 /dev/null") == []
    assert find_file_paths("https://example.com/x.pdf file:///tmp/y.txt") == []
    assert find_file_paths("보고서: `/a/my docs/r 1.pdf`") == ["/a/my docs/r 1.pdf"]
    line = assistant({"type": "text", "text": "/a/r.pdf and /a/r.pdf again"},
                     {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "open /a/r.pdf"}})
    assert len(files(map_line(1, line))) == 1
    dir_read = assistant({"type": "tool_use", "id": "t", "name": "Read", "input": {"file_path": "/Users/me/p/"}})
    assert files(map_line(1, dir_read)) == []


# ---- denylist ------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "/r/p/.env", "/r/p/.ENV", "/r/p/.env.local", "/r/p/.Env.Production", "/r/p/server.pem", "/r/p/TLS.KEY",
    "/r/p/a.p12", "/r/p/a.pfx", "/r/p/release.keystore", "/r/p/debug.JKS", "/r/p/id_rsa", "/r/p/Id_Rsa.pub",
    "/r/p/id_ed25519", "/r/p/id_ecdsa_sk", "/r/p/putty.ppk", "/r/p/.netrc", "/r/p/.npmrc", "/r/p/.pypirc",
    "/r/p/credentials", "/r/p/Credentials.json", "/r/p/client_secret.json", "/r/p/MY_SECRETS.txt",
    "/r/p/token.txt", "/r/p/github-TOKEN.md", "/r/p/.git/config", "/r/p/.GIT/HEAD", "/r/p/.ssh/known_hosts",
    "/r/p/.aws/config", "/r/p/.gnupg/pubring.kbx", "/r/p/.config/gh/hosts.yml", "/Users/me/Library/Keychains/x.db",
    "/Users/me/.claude.json", "/Users/me/.claude/x/.credentials.json", "/Users/me/.config/soda-console/runner.json",
    "/Users/me/.config/cmux/cmux.json", "/r/secrets/readme.md",
])
def test_denylist(path):
    assert is_sensitive(path)


@pytest.mark.parametrize("path", ["/r/p/report.pdf", "/r/p/env.md", "/r/p/keys.md", "/r/p/app.toml", "/r/p/gitignore.txt"])
def test_denylist_lets_ordinary_files_through(path):
    assert not is_sensitive(path)


# ---- fetch_file ----------------------------------------------------------------------------

class Rig:
    def __init__(self, tmp_path, roots, cwd, paths, clock=None):
        self.frames = []
        t = tmp_path / "t.jsonl"
        # Claude read each file (a Read file_path is a file even without an extension).
        t.write_text("".join(json.dumps(assistant({"type": "tool_use", "id": f"t{i}", "name": "Read",
                                                    "input": {"file_path": str(p)}})) + "\n" for i, p in enumerate(paths)))
        index = MediaIndex(t)
        index.build()
        self.audit = tmp_path / "audit.jsonl"

        async def send(text):
            m = json.loads(text)
            self.frames.append(m)
            if m["type"] == "media_chunk":
                self.server.ack(m["reqId"], m["index"])

        async def index_for(_):
            return index

        self.server = MediaServer(send=send, index_for=index_for, session_cwd=lambda s: str(cwd) if s == SID else None,
                                  roots=lambda: roots, disable_file=tmp_path / "remote.disabled", audit=AuditLog(self.audit),
                                  run=None, preview_extra=())
        if clock:
            self.server.clock = clock

    def get(self, path, step_up=True):
        self.frames.clear()
        msg = {"type": "fetch_file", "reqId": "dl-" + "x" * 9, "sessionId": SID, "ref": path_ref(str(path))}
        if step_up:
            msg["stepUp"] = True
        asyncio.run(self.server.fetch(msg))
        last = self.frames[-1]
        if last["type"] == "media_error":
            return last["reason"]
        begin, *chunks, end = self.frames
        data = b"".join(base64.b64decode(c["data"]) for c in chunks)
        assert len(data) == begin["size"] and hashlib.sha256(data).hexdigest() == end["sha256"]
        assert all(len(base64.b64decode(c["data"])) <= CHUNK_BYTES for c in chunks)
        return data


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "git" / "proj"
    p.mkdir(parents=True)
    return p


def test_download_framing_sha_and_audit(tmp_path, proj):
    pdf = proj / "report.pdf"
    pdf.write_bytes(b"%PDF-1.7\n" + os.urandom(CHUNK_BYTES * 2 + 77))
    rig = Rig(tmp_path, [str(proj.parent)], proj, [pdf])
    assert rig.get(pdf) == pdf.read_bytes()
    assert rig.frames[0]["mime"] == "application/octet-stream" and len(rig.frames) == 5
    a = json.loads(rig.audit.read_text().splitlines()[-1])
    assert a["command"] == "fetch_file" and a["target"] == path_ref(str(pdf)) and a["result"] == "ok"
    assert f"ext=pdf size={pdf.stat().st_size} sha256={hashlib.sha256(pdf.read_bytes()).hexdigest()[:12]}" in a["detail"]
    assert "report" not in rig.audit.read_text()  # no file name or path


def test_download_refusals(tmp_path, proj):
    ok = proj / "notes.txt"
    ok.write_text("hello")
    env, upper, rsa = proj / ".env", proj / ".ENV", proj / "Id_Rsa"
    for f in (env, upper, rsa):
        f.write_text("SECRET=1")
    link = proj / "link.txt"
    link.symlink_to(ok)
    outside = tmp_path / "other" / "x.txt"
    outside.parent.mkdir()
    outside.write_text("x")
    big = proj / "big.bin"
    with open(big, "wb") as f:
        f.truncate(101 * 1024 * 1024)  # sparse
    unreferenced = proj / "unreferenced.txt"
    unreferenced.write_text("x")
    rig = Rig(tmp_path, [str(proj.parent)], proj, [ok, env, upper, rsa, link, outside, big])
    assert rig.get(ok, step_up=False) == "stepup_required"
    assert rig.get(unreferenced) == "unknown_ref"
    assert rig.get(env) == "sensitive"
    assert rig.get(upper) == "sensitive"
    assert rig.get(rsa) == "sensitive"
    assert rig.get(link) == "symlink"
    assert rig.get(outside) == "outside_roots"
    assert rig.get(big) == "too_large"
    assert rig.get(ok) == b"hello"
    assert "SECRET" not in rig.audit.read_text()


def test_hourly_budget(tmp_path, proj, monkeypatch):
    monkeypatch.setattr(media_mod, "DOWNLOAD_BUDGET_BYTES", 2500)
    now = {"t": 1000.0}
    f = proj / "a.bin"
    f.write_bytes(b"x" * 1000)
    rig = Rig(tmp_path, [str(proj.parent)], proj, [f], clock=lambda: now["t"])
    assert rig.get(f) == b"x" * 1000
    assert rig.get(f) == b"x" * 1000
    assert rig.get(f) == "quota_exceeded"
    now["t"] += 3601
    assert rig.get(f) == b"x" * 1000


def test_protocol_fetch_file():
    msg = {"type": "fetch_file", "reqId": "abcdef123456", "sessionId": SID, "ref": "p:0123456789abcdef", "stepUp": True}
    assert parse_hub_message(json.dumps(msg))["stepUp"] is True
    assert parse_hub_message(json.dumps({**msg, "stepUp": "yes"}))["stepUp"] is False
    assert parse_hub_message(json.dumps({**msg, "ref": "/etc/hosts"})) is None
