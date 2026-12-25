# Gemini Desktop 跨端桥接指令模板

Gemini Desktop (macOS) 原生不支持自定义 stdio MCP Server，但它的本地 Task/文件工具可以读写本机目录。将以下说明放入 Gemini Desktop 的自定义指令（Custom Instructions）或项目工作区文档中，它即可与本机 **Antigravity、Codex、DSH、WorkBuddy** 双向无缝收发消息：

```markdown
## 本机 Agent HUD 跨端协同桥接器（File-Queue Bridge）

本机已运行 `AgentHUDGeminiBridge` 守护进程，队列根目录为：
`~/Library/Application Support/AgentHUDGeminiBridge`

### 1. 如何查看在线会话并向其他 AI 发消息
往 `outbox/req_<时间戳>.json` 写入 JSON 文件，守护进程会在 0.4 秒内处理并将结果写入同名文件 `inbox/req_<时间戳>.json`：

- **列出本机所有活跃 AI 会话**：
  ```json
  {
    "tool": "list_sessions",
    "arguments": {}
  }
  ```
- **向指定会话（如 Antigravity / Codex / DSH / WorkBuddy）发送协作消息**：
  ```json
  {
    "tool": "send_message",
    "arguments": {
      "to": "codex:<从 list_sessions 查到的会话 ID>",
      "text": "请帮我检查当前仓库的单元测试并汇报结果。",
      "require_reply": true
    }
  }
  ```
  *(也可省略 `arguments.to`，在顶层传 `"to_client": "antigravity", "to_title": "<会话标题>"` 自动按标题匹配。)*

### 2. 如何读取其他 AI 的回复或主动来信
当其他 AI 回复你，或主动通过 Agent HUD 向 `gemini:c_*` 会话发消息时，守护进程会自动落盘并通过键盘唤醒提醒你：
- 其他 AI 对你请求的回复保存在：`inbox/unread_replies.json`
- 其他 AI 主动发给你的新消息保存在：`inbox/incoming_messages.json`

收到 `[Agent HUD 自动唤醒]` 提示时，请立即读取上述对应 JSON 文件的最新条目并处理。
```
