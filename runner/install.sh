#!/usr/bin/env bash
# Install soda-runner as a launchd agent (com.soda.runner) for the current user.
#   - venv:    ~/.local/share/soda-runner/venv   (requirements.txt)
#   - code:    ~/.local/share/soda-runner/app    (copied, so the git checkout can move), incl. soda-hook
#   - config:  ~/.config/soda-console/runner.json {url, token, roots}, mode 600 (created if missing;
#              an existing file is kept, and one without roots uses ["~/Documents/git"])
#   - remote control: hook socket ~/.config/soda-console/runner.sock (600), audit log
#              ~/Library/Logs/soda-runner-audit.jsonl; touch ~/.config/soda-console/remote.disabled to turn it off
#   - plist:   ~/Library/LaunchAgents/com.soda.runner.plist (RunAtLoad, KeepAlive)
#   - log:     ~/Library/Logs/soda-runner.log
# Usage: runner/install.sh [--url wss://<host>/runner/connect]
set -euo pipefail

LABEL="com.soda.runner"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="$HOME/.local/share/soda-runner"
VENV="$HOME_DIR/venv"
APP="$HOME_DIR/app"
CONFIG_DIR="$HOME/.config/soda-console"
CONFIG="$CONFIG_DIR/runner.json"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/soda-runner.log"
URL="wss://soda-console.dlrlwjd1127.workers.dev/runner/connect"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) URL="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

PYTHON="${PYTHON:-$(command -v python3 || true)}"
[[ -n "$PYTHON" ]] || { echo "python3 not found" >&2; exit 1; }
"$PYTHON" - <<'PY' || { echo "Python 3.11+ is required" >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY

echo "==> venv $VENV"
mkdir -p "$HOME_DIR"
[[ -x "$VENV/bin/python" ]] || "$PYTHON" -m venv "$VENV"
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -r "$SRC/requirements.txt"

echo "==> code $APP"
rm -rf "$APP"
mkdir -p "$APP/sodarun"
cp "$SRC/soda_runner.py" "$APP/"
cp "$SRC"/sodarun/*.py "$APP/sodarun/"
# PermissionRequest hook of console-created sessions (stdlib only; run by the venv python).
cp "$SRC/soda-hook" "$APP/soda-hook"
chmod 755 "$APP/soda-hook"

umask 077
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"
if [[ ! -f "$CONFIG" ]]; then
  echo "==> config $CONFIG (new token)"
  "$VENV/bin/python" - "$CONFIG" "$URL" <<'PY'
import json, os, secrets, sys
path, url = sys.argv[1], sys.argv[2]
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({"url": url, "token": secrets.token_urlsafe(48), "roots": ["~/Documents/git"]}, f)
    f.write("\n")
PY
  NEW_TOKEN=1
else
  echo "==> config $CONFIG (kept)"
  NEW_TOKEN=0
fi
chmod 600 "$CONFIG"

echo "==> launchd $PLIST"
mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VENV/bin/python</string>
    <string>-u</string>
    <string>$APP/soda_runner.py</string>
    <string>--config</string>
    <string>$CONFIG</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>CMUX_BIN</key><string>/Applications/cmux.app/Contents/Resources/bin/cmux</string>
    <key>PATH</key><string>/Applications/cmux.app/Contents/Resources/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
chmod 644 "$PLIST"
plutil -lint "$PLIST" >/dev/null

DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
# bootout returns before the old process is gone; bootstrapping too early fails with
# "Bootstrap failed: 5: Input/output error" and leaves the runner unloaded.
for _ in $(seq 1 50); do
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 0.2
done
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl enable "$DOMAIN/$LABEL"

echo
echo "soda-runner installed. Log: tail -f $LOG"
if [[ "$NEW_TOKEN" == 1 ]]; then
  echo
  echo "A new runner token was written to $CONFIG. Give the same token to the Worker:"
  echo "  cd web && \"$VENV/bin/python\" -c 'import json,sys;print(json.load(open(sys.argv[1]))[\"token\"])' $CONFIG | npx wrangler secret put RUNNER_TOKEN"
fi
