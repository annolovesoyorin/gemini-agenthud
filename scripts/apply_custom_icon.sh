#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ASSETS_DIR="${REPO_ROOT}/assets"
TARGET_APP="/Applications/Agent HUD.app"
HUD_SOURCE_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --app) TARGET_APP="$2"; shift 2 ;;
    --source) HUD_SOURCE_DIR="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: ./scripts/apply_custom_icon.sh [--app '/Applications/Agent HUD.app'] [--source /path/to/agent-hud-open]"
      exit 0
      ;;
    *) shift ;;
  esac
done

if [[ -d "${TARGET_APP}" ]]; then
  echo "==> 正在为 ${TARGET_APP} 应用 Gemini 猫娘统帅主题图标..."
  if [[ -w "${TARGET_APP}/Contents/Resources" ]]; then
    cp "${ASSETS_DIR}/icon.icns" "${TARGET_APP}/Contents/Resources/icon.icns" || true
  fi
  osascript -l JavaScript -e "
    ObjC.import('AppKit');
    const img = \$.NSImage.alloc.initWithContentsOfFile('${ASSETS_DIR}/icon-1024.png');
    const ws = \$.NSWorkspace.sharedWorkspace;
    const ok = ws.setIconForFileOptions(img, '${TARGET_APP}', 0);
    ws.noteFileSystemChanged('${TARGET_APP}');
    if (!ok) { \$.exit(1); }
  "
  touch "${TARGET_APP}" || true
  echo "✅ 已更新 ${TARGET_APP} 图标！"
fi

if [[ -n "${HUD_SOURCE_DIR}" && -d "${HUD_SOURCE_DIR}" ]]; then
  echo "==> 正在同步图标至源码仓库 ${HUD_SOURCE_DIR}..."
  cp "${ASSETS_DIR}/icon.icns" "${ASSETS_DIR}/icon.ico" "${ASSETS_DIR}/icon.png" \
     "${HUD_SOURCE_DIR}/src/apps/desktop/src-tauri/icons/"
  cp "${ASSETS_DIR}/icon-16.png" "${ASSETS_DIR}/icon-48.png" "${ASSETS_DIR}/icon-128.png" \
     "${HUD_SOURCE_DIR}/src/apps/browser-extension/icons/"
  echo "✅ 源码仓库图标同步完成！"
fi
