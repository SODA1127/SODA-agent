import json
import os

import pytest

from sodarun.backoff import CAP_SECONDS, HEALTHY_SECONDS, backoff_delay, next_attempt
from sodarun.config import ConfigError, RunnerConfig, load_config

TOKEN = "t" * 40


def write(tmp_path, data, mode=0o600):
    p = tmp_path / "runner.json"
    p.write_text(json.dumps(data))
    os.chmod(p, mode)
    return p


def test_loads_a_600_config(tmp_path):
    cfg = load_config(write(tmp_path, {"url": "wss://console.example/runner/connect", "token": TOKEN}))
    assert cfg == RunnerConfig("wss://console.example/runner/connect", TOKEN)
    assert TOKEN not in repr(cfg)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o602])
def test_refuses_group_or_world_access(tmp_path, mode):
    p = write(tmp_path, {"url": "wss://x/runner/connect", "token": TOKEN}, mode)
    with pytest.raises(ConfigError, match="chmod 600"):
        load_config(p)


def test_cmux_password_is_optional_and_hidden(tmp_path):
    base = {"url": "wss://x/runner/connect", "token": TOKEN}
    assert load_config(write(tmp_path, base)).cmux_password is None
    pw = "p" * 32
    cfg = load_config(write(tmp_path, {**base, "cmuxPassword": pw}))
    assert cfg.cmux_password == pw
    assert pw not in repr(cfg)


@pytest.mark.parametrize("bad", ["", "short", 123, "x" * 300, "has\nnewline" + "x" * 20])
def test_cmux_password_must_be_a_sane_string(tmp_path, bad):
    with pytest.raises(ConfigError, match="cmuxPassword") as e:
        load_config(write(tmp_path, {"url": "wss://x/runner/connect", "token": TOKEN, "cmuxPassword": bad}))
    assert not (isinstance(bad, str) and len(bad) > 3 and bad in str(e.value))


def test_model_defaults_to_opus(tmp_path):
    base = {"url": "wss://x/runner/connect", "token": TOKEN}
    assert load_config(write(tmp_path, base)).model == "opus"
    assert load_config(write(tmp_path, {**base, "model": "claude-opus-5-5"})).model == "claude-opus-5-5"
    assert load_config(write(tmp_path, {**base, "model": None})).model is None  # Claude Code's own default
    for bad in ("", "opus; id", 5, "x" * 80):
        with pytest.raises(ConfigError, match="model"):
            load_config(write(tmp_path, {**base, "model": bad}))


def test_cmux_password_reaches_the_environment(tmp_path, monkeypatch):
    from sodarun.config import apply_cmux_password
    monkeypatch.delenv("CMUX_SOCKET_PASSWORD", raising=False)
    apply_cmux_password(RunnerConfig("wss://x/r", TOKEN))
    assert "CMUX_SOCKET_PASSWORD" not in os.environ
    apply_cmux_password(RunnerConfig("wss://x/r", TOKEN, cmux_password="q" * 32))
    assert os.environ["CMUX_SOCKET_PASSWORD"] == "q" * 32


def test_400_is_fine(tmp_path):
    load_config(write(tmp_path, {"url": "wss://x/runner/connect", "token": TOKEN}, 0o400))


@pytest.mark.parametrize("data, msg", [
    ({"url": "wss://x/r"}, "token"),
    ({"url": "wss://x/r", "token": "short"}, "token"),
    ({"token": TOKEN}, "url"),
    ({"url": "ws://remote.example/r", "token": TOKEN}, "wss"),
    ({"url": "https://x/r", "token": TOKEN}, "wss"),
    ({"url": "wss://u:p@x/r", "token": TOKEN}, "user info"),
])
def test_rejects_bad_values(tmp_path, data, msg):
    with pytest.raises(ConfigError, match=msg) as e:
        load_config(write(tmp_path, data))
    assert TOKEN not in str(e.value)


def test_ws_allowed_for_localhost(tmp_path):
    load_config(write(tmp_path, {"url": "ws://localhost:8787/runner/connect", "token": TOKEN}))


def test_missing_and_broken_files(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.json")
    p = tmp_path / "runner.json"
    p.write_text("{not json")
    os.chmod(p, 0o600)
    with pytest.raises(ConfigError, match="JSON"):
        load_config(p)


def test_backoff_grows_from_1s_and_caps_at_60s():
    mid = lambda: 0.5  # noqa: E731  no jitter
    assert [backoff_delay(n, mid) for n in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    assert backoff_delay(1000, mid) == CAP_SECONDS


def test_backoff_jitter_stays_within_bounds():
    for n in range(10):
        lo, hi = backoff_delay(n, lambda: 0.0), backoff_delay(n, lambda: 0.999)
        assert 1 <= lo <= hi <= 60
    assert backoff_delay(3, lambda: 0.0) == pytest.approx(6.4)
    assert backoff_delay(3, lambda: 1.0) == pytest.approx(9.6)
    assert backoff_delay(0, lambda: 0.0) == 1  # never below 1 s


def test_attempt_resets_only_after_a_healthy_connection():
    assert next_attempt(0, None) == 1
    assert next_attempt(4, None) == 5
    assert next_attempt(4, 3.0) == 5  # opened then dropped quickly
    assert next_attempt(4, HEALTHY_SECONDS) == 0
