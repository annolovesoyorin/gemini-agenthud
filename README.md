<p align="center">
  <img src="assets/icon-1024.png" width="140" height="140" alt="Agent HUD Gemini Catgirl Squad Icon" />
</p>

<h1 align="center">Agent HUD Gemini Bridge</h1>

<p align="center">
  <strong>在 macOS 上打通 Gemini Desktop ↔ Antigravity / Codex / DSH (DeepSeek Harness) / WorkBuddy 五端全双工互发与自动唤醒</strong><br/>
  <em>Full-duplex cross-agent messaging, hook-channel observer &amp; CGEvent auto-wake bridge for Gemini Desktop + Agent HUD on macOS.</em>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-macOS-6D28D9?style=flat-square" alt="macOS" />
  <img src="https://img.shields.io/badge/Python-3.9%2B_(Zero_Deps)-10B981?style=flat-square" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/Upstream-agent--hud--open-F59E0B?style=flat-square" alt="agent-hud-open" />
  <img src="https://img.shields.io/badge/License-MIT-555555?style=flat-square" alt="MIT" />
</p>

---

## 这是什么？ / Overview

开源项目 [agent-hud-open](https://github.com/jazzenchen/agent-hud-open) 原生实现了 **Antigravity、Codex、Claude Code、DSH (DeepSeek Harness)、WorkBuddy** 等支持 MCP / Hooks 客户端之间的本地会话消息投递，但 **Gemini Desktop for Mac (`com.google.GeminiMacOS`)** 没有开放第三方 stdio MCP 接口，上游仅支持只读展示会话缓存与英文界面用量面板。

本仓库提供了一套**零第三方依赖的全双工补完方案**（外加一套 Gemini 猫娘挥手统领四位 mini AI 伙伴的主题图标）：

1. **`agent-hud-open` 双向入站与中文面板补丁** ([`patches/agent-hud-open-gemini-ingress.patch`](patches/agent-hud-open-gemini-ingress.patch))：
   - 新增 `--client=gemini-desktop` MCP 调用方身份与 `pickUp` 异步回复暂存箱；
   - 为 `Provider::Gemini` 开启 `Means::Observer` 与 `hook-channel/prompts/gemini--*` 入站路由，使 Antigravity / Codex / DSH / WorkBuddy 可直接通过 `send_message` 向 `gemini:c_<16位hex>` 发送消息；
   - 补全 macOS Gemini Desktop **中文「用量限额」面板** 的 Accessibility 额度与重置时间抓取。
2. **`bridge_daemon.py` 文件队列 + Observer 心跳 + CGEvent 自动唤醒守护进程** ([`bridge/bridge_daemon.py`](bridge/bridge_daemon.py))：
   - **Gemini 发消息**：监听 `outbox/*.json`，拉起 `Agent HUD --mcp --client=gemini-desktop` 转发调用并把响应写回 `inbox/`；
   - **Gemini 收回复**：后台每 `6s` 轮询 `get_replies`，智能过滤短「收到」回执，真正结果返回时落盘至 `inbox/unread_replies.json` 并唤醒 Gemini；
   - **Gemini 收外部主动来信**：每 `20s` 向 `hook-channel/observers/` 发送在线会话心跳，每 `2s` 消费 `hook-channel/prompts/gemini--*/*.json` 落盘至 `inbox/incoming_messages.json`；
   - **免 `osascript 1002` 拦截的原生自动唤醒**：暂存剪贴板 → 写入唤醒提示 → 置顶 Gemini Desktop → 通过 `ctypes` 直调 macOS `CoreGraphics.framework` (`CGEventPost`) 发送 `Cmd+V` 与 `Return` → 恢复原剪贴板。

---

## 五端互发底层通道速览 / Architecture

| 客户端 | 出站方式（发消息） | 入站通道（收消息） | 投递特性 |
| :--- | :--- | :--- | :--- |
| **Gemini Desktop** | 写 `outbox/*.json` → `bridge_daemon.py` 转调 MCP | `hook-channel` Observer 消费 + `get_replies` 轮询 + **CGEvent 自动粘贴回车唤醒** | 空闲即时唤醒收信 |
| **Antigravity** | [`templates/antigravity_mcp_config.json`](templates/antigravity_mcp_config.json) | Agent HUD 直连本地运行中的 **Antigravity Language Server** | 支持空闲新开轮次 & 运行中 **`steer` 实时插话** |
| **Codex** | [`templates/codex_config_and_hooks.md`](templates/codex_config_and_hooks.md) | `codex app-server` (`thread/queue/add`) 写入共享队列 + Hooks 状态同步 | 当前轮结束后自动作为新轮次执行 |
| **DSH (DeepSeek)** | [`templates/dsh_cordis.patch.yml`](templates/dsh_cordis.patch.yml) | Cordis 本地插件共享 `deepseek-channel` 目录 | 支持下一轮队列 & 运行中 **`steer` 实时插话** |
| **WorkBuddy** | [`templates/workbuddy_mcp_and_hooks.json`](templates/workbuddy_mcp_and_hooks.json) | `PreToolUse` `--call-note-hook` 识别发言会话 + `Stop` `--completion-hook` 拉取队列 | Turn 结束或提交时自动取信 |

---

## 三步快速安装 / Quick Setup

### Step 1：打补丁编译定制版 `Agent HUD.app`（或仅换上猫娘主题图标）

```bash
git clone https://github.com/jazzenchen/agent-hud-open.git
git clone https://github.com/annolovesoyorin/gemini-agenthud.git
cd gemini-agenthud

# 自动打上 Gemini 双向入站补丁、替换猫娘图标、跑完单元测试并打包 Agent HUD.app
chmod +x scripts/*.sh
./scripts/apply_and_build_hud.sh ../agent-hud-open
```

> 如果你本机已安装编译好的 `/Applications/Agent HUD.app`，只想一键换上本仓库的猫娘统帅主题图标：
> ```bash
> ./scripts/apply_custom_icon.sh --app "/Applications/Agent HUD.app"
> ```

### Step 2：安装并启动 `launchd` 桥接守护进程

脚本会自动将守护进程部署到 `~/Library/Application Support/AgentHUDGeminiBridge`（避开 macOS `launchd` 对 `~/Documents` 的 TCC 权限弹窗）并注册开机自启：

```bash
./scripts/install_launchd.sh
```

**辅助功能授权（启用 UI 自动唤醒必选）**：
前往 **系统设置 → 隐私与安全性 → 辅助功能**，确保已允许 **Agent HUD**（读取 Gemini 用量面板）以及 `/usr/bin/python3`（允许 `CGEvent` 在收到跨端消息时自动唤醒 Gemini Desktop）。

可通过写入一条自检请求验证自动唤醒（写入后切到 Gemini Desktop 窗口观察 3 秒）：

```bash
cat > "$HOME/Library/Application Support/AgentHUDGeminiBridge/outbox/self_test.json" << 'EOF'
{"tool": "test_auto_wake", "arguments": {"delay_sec": 3.0}}
EOF
```

### Step 3：配置各客户端接入与防死循环自动回复规则

1. **Antigravity / Codex / DSH / WorkBuddy**：按 [`templates/`](templates/) 下对应配置文件启用 `agent-hud` MCP 与 Hooks（大部分客户端也可直接在 Agent HUD 的 Settings 界面一键开启开关；Antigravity 请同时在 Agent HUD 中打开 Language Server 开关以支持即时收信）。
2. **全局防死循环自动回复规则**：将 [`templates/AUTO_REPLY_RULE.md`](templates/AUTO_REPLY_RULE.md) 中的规范粘贴至各端的全局 Rule / `~/.codex/AGENTS.md`。
3. **Gemini Desktop 指令接入**：将 [`templates/GEMINI_DESKTOP_PROMPT.md`](templates/GEMINI_DESKTOP_PROMPT.md) 中的说明加入 Gemini Desktop 的自定义指令或当前工作区说明文档。

---

## 可选环境变量 / Optional Environment Variables

在 `scripts/install_launchd.sh` 生成的 `~/Library/LaunchAgents/app.agenthud.gemini-bridge.plist` 中可按需调整：

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GEMINI_BRIDGE_DIR` | `~/Library/Application Support/AgentHUDGeminiBridge` | `outbox` / `inbox` 队列根目录 |
| `AGENT_HUD_EXE` | `/Applications/Agent HUD.app/Contents/MacOS/Agent HUD` | Agent HUD 可执行文件路径 |
| `BRIDGE_AUTO_WAKE_GEMINI` | `1` | 收到新消息/有效回复时是否自动唤醒 Gemini Desktop (`1` 开启 / `0` 仅弹系统通知) |
| `BRIDGE_ENABLE_LOCAL_LLM` | `0` | 设为 `1` 可额外开启本机 OpenAI 兼容端点直连工具 (`list_local_models` / `ask_local_llm`) |
| `BRIDGE_LOCAL_LLM_PORT` | `1522` | 本机 OpenAI 兼容模型服务端口 |

---

## 鸣谢 / Credits

- 核心 HUD 与多端投递底座基于开源项目 [jazzenchen/agent-hud-open](https://github.com/jazzenchen/agent-hud-open)。
- 图标二次元角色致敬 B 站社区 AI 娘二创设定（Gemini 猫娘及 DSH、Codex/GPT、Claude、MiniMax Q 版伙伴）。

## License

Released under the [MIT License](LICENSE).
