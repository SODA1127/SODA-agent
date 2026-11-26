#!/usr/bin/env bash
# Remove the soda-runner launchd agent, its venv and copied code.
# Keeps ~/.config/soda-console/runner.json (pass --purge-config to delete it too) and the log.
set -euo pipefail

LABEL="com.soda.runner"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HOME_DIR="$HOME/.local/share/soda-runner"
CONFIG="$HOME/.config/soda-console/runner.json"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
rm -rf "$HOME_DIR"
# Hook socket and leftover launch files of remote sessions (the audit log is kept).
rm -f "$HOME/.config/soda-console/runner.sock"
rm -rf "$HOME/.config/soda-console/remote"
if [[ "${1:-}" == "--purge-config" ]]; then
  rm -f "$CONFIG"
  echo "removed $CONFIG (also remove the Worker secret: npx wrangler secret delete RUNNER_TOKEN)"
fi
echo "soda-runner removed. Log kept at ~/Library/Logs/soda-runner.log"
