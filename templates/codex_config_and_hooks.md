# Codex 接入 Agent HUD 配置模板

## 1. `~/.codex/config.toml` 追加 MCP Server

```toml
[mcp_servers.agent-hud]
command = "/Applications/Agent HUD.app/Contents/MacOS/Agent HUD"
args = ["--mcp", "--client=codex"]
```

## 2. `~/.codex/hooks.json` 配置会话发现与队列唤醒钩子

（也可直接在 Agent HUD 设置面板中一键打开 Codex 开关自动写入）

```json
{
  "hooks": {
    "PermissionRequest": [
      {
        "hooks": [
          {
            "command": "'/Applications/Agent HUD.app/Contents/MacOS/Agent HUD' --permission-hook codex",
            "timeout": 86400,
            "type": "command"
          }
        ],
        "matcher": ""
      }
    ],
    "SessionStart": [
      {
        "hooks": [
          {
            "async": true,
            "command": "'/Applications/Agent HUD.app/Contents/MacOS/Agent HUD' --session-origin-hook codex",
            "timeout": 5,
            "type": "command"
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "async": true,
            "command": "'/Applications/Agent HUD.app/Contents/MacOS/Agent HUD' --session-origin-hook codex",
            "timeout": 5,
            "type": "command"
          }
        ]
      },
      {
        "hooks": [
          {
            "async": true,
            "command": "'/Applications/Agent HUD.app/Contents/MacOS/Agent HUD' --remote-hook codex",
            "type": "command"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "async": true,
            "command": "'/Applications/Agent HUD.app/Contents/MacOS/Agent HUD' --remote-hook codex",
            "type": "command"
          }
        ]
      }
    ]
  }
}
```
