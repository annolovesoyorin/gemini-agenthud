#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="${BRIDGE_LABEL:-app.agenthud.gemini-bridge}"
BRIDGE_DIR="${GEMINI_BRIDGE_DIR:-${HOME}/Library/Application Support/AgentHUDGeminiBridge}"
DAEMON_SRC="${REPO_ROOT}/bridge/bridge_daemon.py"
DAEMON_DST="${BRIDGE_DIR}/bridge_daemon.py"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"

mkdir -p "${HOME}/Library/LaunchAgents" "${BRIDGE_DIR}/outbox" "${BRIDGE_DIR}/inbox" "${BRIDGE_DIR}/archive"
cp "${DAEMON_SRC}" "${DAEMON_DST}"
chmod +x "${DAEMON_DST}"

cat > "${PLIST_PATH}" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${DAEMON_DST}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${BRIDGE_DIR}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${BRIDGE_DIR}/launchd_stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${BRIDGE_DIR}/launchd_stderr.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>GEMINI_BRIDGE_DIR</key>
    <string>${BRIDGE_DIR}</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${PLIST_PATH}"
launchctl kickstart -k "gui/$(id -u)/${LABEL}"

echo "✅ Agent HUD Gemini Bridge 已部署并启动：${LABEL}"
echo "📂 发件箱 (Gemini 写入)：${BRIDGE_DIR}/outbox"
echo "📥 收件箱 (回复与来信)：${BRIDGE_DIR}/inbox"
echo "📜 运行日志：${BRIDGE_DIR}/bridge.log"
echo "💡 提示：如需自动唤醒 Gemini Desktop 输入框，请在「系统设置 → 隐私与安全性 → 辅助功能」中勾选 Python3 / osascript。"
