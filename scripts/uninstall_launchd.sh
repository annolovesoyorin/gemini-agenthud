#!/usr/bin/env bash
set -euo pipefail

LABEL="${BRIDGE_LABEL:-app.agenthud.gemini-bridge}"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
rm -f "${PLIST_PATH}"

echo "✅ 已卸载 LaunchAgent 守护进程：${LABEL}"
