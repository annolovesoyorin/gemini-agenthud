#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PATCH_FILE="${REPO_ROOT}/patches/agent-hud-open-gemini-ingress.patch"
HUD_REPO_DIR="${1:-}"

if [[ -z "${HUD_REPO_DIR}" || ! -d "${HUD_REPO_DIR}/.git" ]]; then
  echo "用法: ./scripts/apply_and_build_hud.sh /path/to/agent-hud-open"
  echo "说明: 先 git clone https://github.com/jazzenchen/agent-hud-open.git，再传入该目录路径。"
  exit 1
fi

echo "==> 1. 应用 Gemini Desktop 双向入站 & 中文用量面板补丁..."
git -C "${HUD_REPO_DIR}" apply --check "${PATCH_FILE}"
git -C "${HUD_REPO_DIR}" apply "${PATCH_FILE}"

echo "==> 2. 替换猫娘主题图标套件..."
"${REPO_ROOT}/scripts/apply_custom_icon.sh" --source "${HUD_REPO_DIR}"

echo "==> 3. 运行 Rust 核心单元测试校验..."
(cd "${HUD_REPO_DIR}/src" && cargo test -p agent-hud-platform -p agent-hud-messaging)

echo "==> 4. 构建 macOS Tauri 应用包..."
(cd "${HUD_REPO_DIR}" && pnpm install && pnpm --filter @agent-hud/desktop exec tauri build --bundles app)

BUILT_APP="$(find "${HUD_REPO_DIR}" -path "*/bundle/macos/Agent HUD.app" | head -n 1)"
if [[ -n "${BUILT_APP}" ]]; then
  echo "✅ 构建成功：${BUILT_APP}"
  echo "👉 可执行以下命令替换到 /Applications："
  echo "   rm -rf '/Applications/Agent HUD.app' && cp -R '${BUILT_APP}' '/Applications/Agent HUD.app'"
fi
