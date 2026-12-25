#!/usr/bin/python3
"""
Agent HUD <-> Gemini Desktop 双向文件队列与自动唤醒桥接守护进程 (File-Queue & Observer Bridge)。

推荐部署在 ~/Library/Application Support/AgentHUDGeminiBridge（由 install_launchd.sh 自动完成），
避开 macOS launchd 对 ~/Documents / ~/Desktop 的 TCC 权限弹窗限制，零第三方依赖，兼容系统 Python 3.9+。

核心能力：
1. 出站 (Gemini Desktop -> 其他 AI 客户端)：监听 outbox/*.json，拉起 Agent HUD --mcp --client=gemini-desktop
   调用 list_sessions / send_message / get_replies 等 MCP 工具，结果写入 inbox/<req>.json。
2. 回复轮询 (其他 AI 客户端 -> Gemini Desktop)：当存在待回复消息时，每 6 秒自动调用 get_replies，
   过滤短“收到”自动确认，真正完成报告落盘到 inbox/unread_replies.json、弹出 macOS 通知并自动唤醒 Gemini Desktop。
3. 主动入站 (其他 AI 客户端主动发给 Gemini Desktop)：定期向 Agent HUD 的 hook-channel/observers/
   发送活跃 gemini:c_* 会话心跳，消费 hook-channel/prompts/gemini--*/*.json 落盘至
   inbox/incoming_messages.json，并通过 CoreGraphics CGEvent (Cmd+V + Return) 自动唤醒 Gemini Desktop。
4. 可选本地 OpenAI 兼容 LLM 直连：设置环境变量 BRIDGE_ENABLE_LOCAL_LLM=1 可启用 list_local_models / ask_local_llm。
5. 脚本热重载：检测到 bridge_daemon.py 更新且语法合法时自动 os.execv 无缝重载。
"""
from __future__ import annotations

import ctypes
import datetime
import http.client
import json
import os
import pathlib
import select
import shutil
import subprocess
import sys
import threading
import time

HOME_DIR = pathlib.Path.home()
SCRIPT_PATH = pathlib.Path(__file__).resolve()
BASE_DIR = pathlib.Path(os.environ.get("GEMINI_BRIDGE_DIR", str(SCRIPT_PATH.parent))).expanduser().resolve()
OUTBOX_DIR = BASE_DIR / "outbox"
INBOX_DIR = BASE_DIR / "inbox"
ARCHIVE_DIR = BASE_DIR / "archive"
LOG_FILE = BASE_DIR / "bridge.log"
STATE_FILE = BASE_DIR / "poller_state.json"
UNREAD_FILE = INBOX_DIR / "unread_replies.json"
INCOMING_FILE = INBOX_DIR / "incoming_messages.json"


def _detect_agent_hud_dirs() -> tuple[pathlib.Path, list[pathlib.Path]]:
    """
    自动探测 Agent HUD 的主数据目录与所有可能的 hook-channel 目录。
    兼容官方包 (app.agenthud.mac) 与开源自编译包 (AgentHUDPrivate)。
    """
    app_support = HOME_DIR / "Library" / "Application Support"
    env_data_dir = os.environ.get("AGENT_HUD_DATA_DIR")
    candidates: list[pathlib.Path] = []
    if env_data_dir:
        candidates.append(pathlib.Path(env_data_dir).expanduser())
    candidates.extend([
        app_support / "app.agenthud.mac",
        app_support / "AgentHUDPrivate",
    ])
    existing = [p for p in candidates if p.exists()]
    primary = existing[0] if existing else candidates[0]
    hook_dirs: list[pathlib.Path] = []
    for base in (existing or candidates):
        hc = base / "hook-channel"
        if hc not in hook_dirs:
            hook_dirs.append(hc)
    return primary, hook_dirs


PRIMARY_HUD_DATA_DIR, HOOK_CHANNEL_DIRS = _detect_agent_hud_dirs()

AGENT_HUD_EXE = os.environ.get(
    "AGENT_HUD_EXE",
    "/Applications/Agent HUD.app/Contents/MacOS/Agent HUD",
)
DEFAULT_CALLER_CLIENT = os.environ.get("GEMINI_BRIDGE_CLIENT_ID", "gemini-desktop")
DEFAULT_CALLER_SESSION_ID = os.environ.get("GEMINI_DESKTOP_SESSION_ID", "gemini-desktop")

ENABLE_LOCAL_LLM = os.environ.get("BRIDGE_ENABLE_LOCAL_LLM", "0").strip().lower() in ("1", "true", "yes")
LOCAL_LLM_HOST = os.environ.get("BRIDGE_LOCAL_LLM_HOST", "127.0.0.1")
LOCAL_LLM_PORT = int(os.environ.get("BRIDGE_LOCAL_LLM_PORT", "1522"))
ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
LOCAL_LLM_DEFAULT_TIMEOUT = 180.0
LOCAL_LLM_DEFAULT_MAX_TOKENS = 4096

POLL_INTERVAL_SECONDS = float(os.environ.get("BRIDGE_POLL_INTERVAL_SEC", "6.0"))
HOOK_POLL_INTERVAL_SECONDS = 2.0
OBSERVER_HEARTBEAT_SECONDS = 20.0
OBSERVER_SESSION_REFRESH_SECONDS = 45.0
PENDING_TTL_SECONDS = 65 * 60
MAX_SEEN_REPLY_IDS = 200
MAX_UNREAD_ITEMS = 50
MAX_INCOMING_ITEMS = 100
COPY_TO_CLIPBOARD = os.environ.get("BRIDGE_COPY_TO_CLIPBOARD", "0").strip().lower() in ("1", "true", "yes")

GEMINI_BUNDLE_ID = os.environ.get("GEMINI_BUNDLE_ID", "com.google.GeminiMacOS")
AUTO_WAKE_GEMINI = os.environ.get("BRIDGE_AUTO_WAKE_GEMINI", "1").strip().lower() not in ("0", "false", "no")
AUTO_WAKE_ON_REPLIES = True
AUTO_WAKE_COOLDOWN_SECONDS = 8.0
AUTO_WAKE_PAUSED_FILE = BASE_DIR / "auto_wake.paused"
_last_auto_wake_ts = 0.0

AGENT_HUD_TOOLS = frozenset({
    "list_sessions",
    "send_message",
    "get_replies",
    "list_sent_messages",
    "start_session",
    "hud_sessions",
})

LOCAL_LLM_TOOLS = frozenset({
    "list_local_models",
    "ask_local_llm",
    "ask_qwen4",
}) if ENABLE_LOCAL_LLM else frozenset()

BRIDGE_TOOLS = frozenset({
    "test_auto_wake",
})

ALLOWED_TOOLS = AGENT_HUD_TOOLS | LOCAL_LLM_TOOLS | BRIDGE_TOOLS


def log(msg: str) -> None:
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    print(line, end="", flush=True)


def atomic_write_json(target: pathlib.Path, payload: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def notify_macos(title: str, subtitle: str, body: str) -> None:
    preview = " ".join((body or "").split())
    if len(preview) > 140:
        preview = preview[:137] + "..."
    script = (
        "on run argv\n"
        '  display notification (item 1 of argv) with title (item 2 of argv) '
        'subtitle (item 3 of argv) sound name "Glass"\n'
        "end run"
    )
    try:
        subprocess.run(
            ["/usr/bin/osascript", "-e", script, preview or "收到新消息", title, subtitle],
            timeout=5,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        log(f"macOS notification failed: {e}")


def copy_to_clipboard(text: str) -> None:
    if not COPY_TO_CLIPBOARD or not text:
        return
    try:
        subprocess.run(
            ["/usr/bin/pbcopy"],
            input=text.encode("utf-8"),
            timeout=3,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        log(f"pbcopy failed: {e}")


def is_ax_trusted() -> bool:
    try:
        app_services = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        app_services.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(app_services.AXIsProcessTrusted())
    except Exception:
        return False


def is_auto_ack_reply(text: str) -> bool:
    clean = " ".join((text or "").split())
    if not clean:
        return True
    if clean.startswith("【自动回复】收到，正在处理") and len(clean) < 160:
        return True
    if "收到，正在处理" in clean and "无需再回复" in clean and len(clean) < 160:
        return True
    return False


def _read_clipboard_text() -> str | None:
    try:
        res = subprocess.run(
            ["/usr/bin/pbpaste"],
            timeout=2,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if res.returncode == 0:
            return res.stdout.decode("utf-8", errors="replace")
    except Exception:
        pass
    return None


def _write_clipboard_text(text: str) -> bool:
    try:
        res = subprocess.run(
            ["/usr/bin/pbcopy"],
            input=text.encode("utf-8"),
            timeout=2,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return res.returncode == 0
    except Exception:
        return False


def _post_cg_key(keycode: int, flags: int = 0) -> None:
    cg = ctypes.CDLL(
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
    )
    cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    cg.CGEventSetFlags.restype = None
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGEventPost.restype = None
    cf = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None

    kCGHIDEventTap = 0
    for is_down in (True, False):
        ev = cg.CGEventCreateKeyboardEvent(None, keycode, is_down)
        if not ev:
            raise RuntimeError(f"CGEventCreateKeyboardEvent failed for keycode={keycode}")
        try:
            if flags:
                cg.CGEventSetFlags(ev, flags)
            cg.CGEventPost(kCGHIDEventTap, ev)
        finally:
            cf.CFRelease(ev)
        time.sleep(0.03)


def _is_bundle_running(bundle_id: str) -> bool:
    script = (
        "on run argv\n"
        '  tell application "System Events"\n'
        "    return (count of (every application process whose bundle identifier is (item 1 of argv))) > 0\n"
        "  end tell\n"
        "end run"
    )
    try:
        res = subprocess.run(
            ["/usr/bin/osascript", "-e", script, bundle_id],
            timeout=4,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return (res.stdout or "").strip().lower() == "true"
    except Exception:
        return True


def auto_wake_gemini_desktop(
    prompt: str, source_label: str = "", force: bool = False
) -> dict:
    """激活 Gemini Desktop、粘贴唤醒提示并回车发送（优先原生 CoreGraphics，绕开 osascript 1002 拦截）。"""
    global _last_auto_wake_ts
    if not prompt:
        return {"ok": False, "status": "empty_prompt"}
    if not force:
        if not AUTO_WAKE_GEMINI:
            return {"ok": False, "status": "disabled"}
        if AUTO_WAKE_PAUSED_FILE.exists():
            return {"ok": False, "status": "paused"}
        now = time.time()
        if (now - _last_auto_wake_ts) < AUTO_WAKE_COOLDOWN_SECONDS:
            log(f"Auto-wake skipped (cooldown): {source_label}")
            return {"ok": False, "status": "cooldown"}
        _last_auto_wake_ts = now

    if not _is_bundle_running(GEMINI_BUNDLE_ID):
        log(f"Auto-wake skipped: Gemini Desktop not running ({source_label})")
        return {"ok": False, "status": "not_running"}

    prev_clip = _read_clipboard_text()
    if not _write_clipboard_text(prompt):
        log(f"Auto-wake failed: pbcopy error ({source_label})")
        return {"ok": False, "status": "pbcopy_failed"}

    try:
        if is_ax_trusted():
            subprocess.run(
                ["/usr/bin/open", "-b", GEMINI_BUNDLE_ID],
                timeout=5,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.45)
            kCGEventFlagMaskCommand = 0x100000
            _post_cg_key(9, kCGEventFlagMaskCommand)  # Cmd+V
            time.sleep(0.25)
            _post_cg_key(36, 0)  # Return
            log(f"Auto-wake succeeded via CGEvent ({source_label})")
            return {"ok": True, "status": "ok", "method": "cgevent"}

        script = (
            "on run argv\n"
            "  set targetBundle to item 1 of argv\n"
            "  tell application id targetBundle to activate\n"
            "  delay 0.35\n"
            '  tell application "System Events"\n'
            '    keystroke "v" using {command down}\n'
            "    delay 0.25\n"
            "    key code 36\n"
            "  end tell\n"
            '  return "ok"\n'
            "end run"
        )
        res = subprocess.run(
            ["/usr/bin/osascript", "-e", script, GEMINI_BUNDLE_ID],
            timeout=10,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode == 0 and out == "ok":
            log(f"Auto-wake succeeded via osascript ({source_label})")
            return {"ok": True, "status": "ok", "method": "osascript"}
        if "1002" in err or "assistive" in err.lower() or "不允许发送按键" in err:
            log(f"Auto-wake blocked by Accessibility permission: {err}")
            notify_macos(
                "Gemini 自动唤醒缺少辅助功能权限",
                "请在系统设置 → 隐私与安全性 → 辅助功能中允许 Python / osascript",
                err,
            )
            return {"ok": False, "status": "ax_denied", "error": err}
        log(f"Auto-wake failed (rc={res.returncode}): out={out!r} err={err!r}")
        return {"ok": False, "status": "error", "error": err or out}
    except Exception as e:
        log(f"Auto-wake exception: {e}")
        return {"ok": False, "status": "exception", "error": str(e)}
    finally:
        if prev_clip is not None:
            time.sleep(0.35)
            _write_clipboard_text(prev_clip)


def _validate_local_endpoint(host: str | None, port: int | None) -> tuple[str, int]:
    h = (host or LOCAL_LLM_HOST).strip()
    if h not in ALLOWED_LOCAL_HOSTS:
        raise ValueError(f"refused non-local host: {h}")
    p = int(port if port is not None else LOCAL_LLM_PORT)
    if not (1 <= p <= 65535):
        raise ValueError(f"invalid port: {p}")
    return h, p


def fetch_local_models(
    host: str | None = None, port: int | None = None, timeout: float = 10.0
) -> dict:
    h, p = _validate_local_endpoint(host, port)
    conn = http.client.HTTPConnection(h, p, timeout=timeout)
    try:
        conn.request("GET", "/v1/models")
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {raw[:500]}")
        return json.loads(raw)
    finally:
        conn.close()


def resolve_local_model(host: str, port: int, requested_model: str | None) -> str:
    if requested_model:
        return requested_model
    models_data = fetch_local_models(host, port, timeout=10.0)
    entries = models_data.get("data") or []
    ids = [str(item.get("id")) for item in entries if isinstance(item, dict) and item.get("id")]
    if not ids:
        raise RuntimeError(f"no models returned by {host}:{port}/v1/models")
    return ids[0]


def call_local_llm(arguments: dict) -> dict:
    host, port = _validate_local_endpoint(arguments.get("host"), arguments.get("port"))
    timeout = float(arguments.get("timeout", LOCAL_LLM_DEFAULT_TIMEOUT))
    model = resolve_local_model(host, port, arguments.get("model"))

    messages = arguments.get("messages")
    if not messages:
        messages = []
        system_prompt = arguments.get("system")
        if system_prompt:
            messages.append({"role": "system", "content": str(system_prompt)})
        prompt = arguments.get("prompt") or arguments.get("text")
        if not prompt:
            raise ValueError("ask_local_llm requires 'prompt' or 'messages'")
        messages.append({"role": "user", "content": str(prompt)})

    payload: dict = {
        "model": model,
        "messages": messages,
        "max_tokens": int(arguments.get("max_tokens", LOCAL_LLM_DEFAULT_MAX_TOKENS)),
        "stream": False,
    }
    if "temperature" in arguments and arguments["temperature"] is not None:
        payload["temperature"] = float(arguments["temperature"])

    t0 = time.time()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {raw[:500]}")
        data = json.loads(raw)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        return {
            "endpoint": f"{host}:{port}",
            "model": data.get("model") or model,
            "content": msg.get("content") or "",
            "reasoning_content": msg.get("reasoning_content") or "",
            "finish_reason": choice.get("finish_reason"),
            "usage": data.get("usage"),
            "elapsed_sec": round(time.time() - t0, 2),
        }
    finally:
        conn.close()


class PollerState:
    def __init__(self) -> None:
        self.pending: dict[str, dict] = {}
        self.seen_reply_ids: list[str] = []
        self.initialized: bool = False
        self.load()

    def load(self) -> None:
        if not STATE_FILE.exists():
            return
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.pending = data.get("pending") or {}
            self.seen_reply_ids = list(data.get("seen_reply_ids") or [])
            self.initialized = True
        except Exception as e:
            log(f"Failed to load poller_state.json: {e}")

    def save(self) -> None:
        if len(self.seen_reply_ids) > MAX_SEEN_REPLY_IDS:
            self.seen_reply_ids = self.seen_reply_ids[-MAX_SEEN_REPLY_IDS:]
        atomic_write_json(
            STATE_FILE,
            {
                "updated_at": datetime.datetime.now().isoformat(),
                "pending": self.pending,
                "seen_reply_ids": self.seen_reply_ids,
            },
        )
        self.initialized = True

    def add_pending(self, msg_id: str, to_client: str = "", to_title: str = "") -> None:
        if not msg_id:
            return
        self.pending[msg_id] = {
            "to_client": to_client,
            "to_title": to_title,
            "added_at": time.time(),
        }
        self.save()

    def prune_expired(self) -> bool:
        now = time.time()
        expired = [
            mid
            for mid, meta in self.pending.items()
            if now - float(meta.get("added_at", 0)) > PENDING_TTL_SECONDS
        ]
        for mid in expired:
            log(f"Poller: pruning expired pending message {mid}")
            self.pending.pop(mid, None)
        if expired:
            self.save()
            return True
        return False


def append_unread_reply(entry: dict) -> None:
    items: list[dict] = []
    if UNREAD_FILE.exists():
        try:
            existing = json.loads(UNREAD_FILE.read_text(encoding="utf-8"))
            items = list(existing.get("replies") or [])
        except Exception:
            items = []
    items.append(entry)
    if len(items) > MAX_UNREAD_ITEMS:
        items = items[-MAX_UNREAD_ITEMS:]
    atomic_write_json(
        UNREAD_FILE,
        {
            "updated_at": datetime.datetime.now().isoformat(),
            "count": len(items),
            "replies": items,
        },
    )


class AgentHUDMCP:
    def __init__(
        self,
        client_name: str = DEFAULT_CALLER_CLIENT,
        caller_session_id: str | None = DEFAULT_CALLER_SESSION_ID,
        cwd: str | None = None,
    ):
        self.client_name = client_name
        self.req_id = 0
        env = os.environ.copy()
        env.setdefault("HOME", str(HOME_DIR))

        # Auto-discover active remote.sock if present in private data dir
        private_dir = HOME_DIR / "Library" / "Application Support" / "AgentHUDPrivate"
        if private_dir.exists():
            env.setdefault("AGENT_HUD_PRIVATE_DATA_DIR", str(private_dir))
            sock = private_dir / "remote.sock"
            if sock.exists():
                env.setdefault("AGENT_HUD_REMOTE_SOCKET", str(sock))

        if client_name == "claude" and caller_session_id:
            env["CLAUDECODE"] = "1"
            env["CLAUDE_CODE_SESSION_ID"] = caller_session_id
        elif client_name == "gemini-desktop" and caller_session_id:
            env["GEMINI_DESKTOP_SESSION_ID"] = caller_session_id

        self.proc = subprocess.Popen(
            [AGENT_HUD_EXE, "--mcp", f"--client={client_name}"],
            cwd=cwd or str(BASE_DIR),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def _send(self, payload: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 15.0) -> dict:
        self.req_id += 1
        rid = self.req_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.proc.stdout], [], [], 0.2)
            if not r:
                continue
            line = self.proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("id") == rid:
                return msg
        return {"error": f"timeout waiting for {method}"}

    def initialize(self) -> dict:
        res = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": "1.0"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def call_tool(self, name: str, arguments: dict, timeout: float = 15.0) -> dict:
        return self.request(
            "tools/call", {"name": name, "arguments": arguments}, timeout=timeout
        )

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def extract_tool_json(resp: dict):
    try:
        content = resp.get("result", {}).get("content", [])
        if content and isinstance(content[0], dict) and "text" in content[0]:
            return json.loads(content[0]["text"])
    except Exception:
        pass
    return resp


def process_replies_payload(
    parsed: dict, state: PollerState, notify: bool = True
) -> int:
    if not isinstance(parsed, dict):
        return 0
    messages = parsed.get("messages") or []
    seen_set = set(state.seen_reply_ids)
    changed = False
    new_count = 0
    wake_replies: list[dict] = []
    now_ms = time.time() * 1000.0

    for m in messages:
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        mstate = m.get("state")
        if mstate == "replied":
            for r in m.get("replies") or []:
                rid = r.get("id") or f"{mid}:{r.get('sentAtMs', '')}"
                if rid in seen_set:
                    continue
                seen_set.add(rid)
                state.seen_reply_ids.append(rid)
                changed = True
                if notify:
                    sender = r.get("from") or {}
                    from_client = sender.get("client") or "Agent"
                    from_title = sender.get("title") or ""
                    text = r.get("text") or ""
                    entry = {
                        "received_at": datetime.datetime.now().isoformat(),
                        "message_id": mid,
                        "reply_id": rid,
                        "from_client": from_client,
                        "from_title": from_title,
                        "from_session_id": sender.get("sessionId"),
                        "text": text,
                    }
                    append_unread_reply(entry)
                    subtitle = f"来自 {from_client}" + (f"（{from_title}）" if from_title else "")
                    notify_macos("Agent HUD 收到新回复", subtitle, text)
                    copy_to_clipboard(text)
                    log(f"Poller: saved & notified reply {rid} from {from_client} ({from_title})")
                    new_count += 1
                    if AUTO_WAKE_ON_REPLIES and not is_auto_ack_reply(text):
                        wake_replies.append(entry)
            sent_ms = float(m.get("sentAtMs") or 0)
            if mid and mid not in state.pending and sent_ms:
                if (now_ms - sent_ms) <= PENDING_TTL_SECONDS * 1000.0:
                    to_info = m.get("to") or {}
                    state.pending[mid] = {
                        "to_client": to_info.get("client") or "",
                        "to_title": to_info.get("title") or "",
                        "added_at": sent_ms / 1000.0,
                    }
                    changed = True
        elif mstate == "read":
            sent_ms = float(m.get("sentAtMs") or 0)
            if mid and mid not in state.pending and sent_ms:
                if (now_ms - sent_ms) <= PENDING_TTL_SECONDS * 1000.0:
                    to_info = m.get("to") or {}
                    state.pending[mid] = {
                        "to_client": to_info.get("client") or "",
                        "to_title": to_info.get("title") or "",
                        "added_at": sent_ms / 1000.0,
                    }
                    changed = True
        elif mstate in ("refused", "expired", "failed", "cancelled"):
            if mid and mid in state.pending:
                log(f"Poller: message {mid} ended with state={mstate}")
                state.pending.pop(mid, None)
                changed = True
        elif mstate == "waiting" and not notify:
            sent_ms = float(m.get("sentAtMs") or 0)
            if mid and (now_ms - sent_ms) <= PENDING_TTL_SECONDS * 1000.0:
                to_info = m.get("to") or {}
                state.pending[mid] = {
                    "to_client": to_info.get("client") or "",
                    "to_title": to_info.get("title") or "",
                    "added_at": sent_ms / 1000.0 if sent_ms else time.time(),
                }
                changed = True

    if changed or not state.initialized:
        state.save()
    if wake_replies:
        last = wake_replies[-1]
        sender_desc = last.get("from_client") or "Agent"
        if last.get("from_title"):
            sender_desc += f"（{last['from_title']}）"
        preview = " ".join((last.get("text") or "").split())[:100]
        wake_prompt = (
            f"[Agent HUD 自动唤醒] 收到 {len(wake_replies)} 条来自 {sender_desc} 的新回复"
            f"（已写入 {UNREAD_FILE}），请立即查看并向用户汇报或继续处理。"
            f"摘要：{preview}"
        )
        auto_wake_gemini_desktop(wake_prompt, source_label=f"reply:{sender_desc}")
    return new_count


def poll_replies_once(state: PollerState, notify: bool = True) -> None:
    cli = AgentHUDMCP(
        client_name=DEFAULT_CALLER_CLIENT,
        caller_session_id=DEFAULT_CALLER_SESSION_ID,
    )
    try:
        cli.initialize()
        resp = cli.call_tool("get_replies", {"wait": 0}, timeout=8.0)
        if "error" not in resp:
            parsed = extract_tool_json(resp)
            process_replies_payload(parsed, state, notify=notify)
    except Exception as e:
        log(f"Poller error: {e}")
    finally:
        cli.close()


def write_inbox(filename: str, payload: dict) -> None:
    atomic_write_json(INBOX_DIR / filename, payload)


def archive_file(req_path: pathlib.Path) -> None:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = ARCHIVE_DIR / f"{ts}_{req_path.name}"
    try:
        shutil.move(str(req_path), str(dst))
    except Exception:
        pass


def handle_request(req_path: pathlib.Path, state: PollerState) -> None:
    req_name = req_path.name
    try:
        raw = json.loads(req_path.read_text(encoding="utf-8"))
    except Exception as e:
        write_inbox(req_name, {"ok": False, "error": f"invalid json: {e}"})
        archive_file(req_path)
        return

    tool = raw.get("tool")
    arguments = raw.get("arguments") or {}
    caller_client = raw.get("caller_client", DEFAULT_CALLER_CLIENT)
    caller_session_id = raw.get("caller_session_id", DEFAULT_CALLER_SESSION_ID)
    cwd = raw.get("cwd")

    if tool not in ALLOWED_TOOLS:
        write_inbox(
            req_name,
            {
                "ok": False,
                "error": f"tool '{tool}' not in whitelist {sorted(ALLOWED_TOOLS)}",
            },
        )
        archive_file(req_path)
        return

    if tool == "test_auto_wake":
        log(f"Processing {req_name}: tool={tool}")
        delay_sec = max(0.0, min(30.0, float(arguments.get("delay_sec", 0.0))))
        prompt = str(
            arguments.get("prompt")
            or "[Agent HUD 自动唤醒自测] 辅助功能权限生效，请简短回复确认自动唤醒成功。"
        )
        if delay_sec > 0:
            def _delayed():
                auto_wake_gemini_desktop(prompt, source_label="self_test", force=True)
            t = threading.Timer(delay_sec, _delayed)
            t.daemon = True
            t.start()
            data = {"scheduled_in_sec": delay_sec, "ax_trusted": is_ax_trusted()}
        else:
            data = auto_wake_gemini_desktop(prompt, source_label="self_test", force=True)
            data["ax_trusted"] = is_ax_trusted()
        write_inbox(
            req_name,
            {
                "ok": True,
                "processed_at": datetime.datetime.now().isoformat(),
                "tool": tool,
                "data": data,
            },
        )
        archive_file(req_path)
        return

    if tool in LOCAL_LLM_TOOLS:
        log(f"Processing {req_name}: tool={tool}")
        try:
            if tool == "list_local_models":
                data = fetch_local_models(
                    host=arguments.get("host"),
                    port=arguments.get("port"),
                    timeout=float(arguments.get("timeout", 10.0)),
                )
            else:
                data = call_local_llm(arguments)
            write_inbox(
                req_name,
                {
                    "ok": True,
                    "processed_at": datetime.datetime.now().isoformat(),
                    "tool": tool,
                    "data": data,
                },
            )
        except Exception as e:
            log(f"Error processing {req_name}: {e}")
            write_inbox(
                req_name,
                {
                    "ok": False,
                    "processed_at": datetime.datetime.now().isoformat(),
                    "tool": tool,
                    "error": str(e),
                },
            )
        finally:
            archive_file(req_path)
        return

    if caller_client == "antigravity":
        write_inbox(
            req_name,
            {"ok": False, "error": "refused: caller_client must stay separate from antigravity"},
        )
        archive_file(req_path)
        return

    log(f"Processing {req_name}: tool={tool}")
    cli = AgentHUDMCP(
        client_name=caller_client,
        caller_session_id=caller_session_id,
        cwd=cwd,
    )
    try:
        cli.initialize()

        if tool == "send_message" and "to" not in arguments and raw.get("to_title"):
            ls_raw = cli.call_tool("list_sessions", {})
            ls_data = extract_tool_json(ls_raw)
            sessions = ls_data.get("sessions", []) if isinstance(ls_data, dict) else []
            target_client = raw.get("to_client", "codex")
            target_title = raw["to_title"]
            matched = [
                s
                for s in sessions
                if (not target_client or s.get("client") == target_client)
                and s.get("title") == target_title
            ]
            if not matched:
                write_inbox(
                    req_name,
                    {
                        "ok": False,
                        "error": f"no session matched client={target_client} title={target_title}",
                    },
                )
                return
            arguments = dict(arguments)
            arguments["to"] = matched[0]["id"]

        resp = cli.call_tool(tool, arguments)
        parsed = extract_tool_json(resp)
        ok = "error" not in resp
        write_inbox(
            req_name,
            {
                "ok": ok,
                "processed_at": datetime.datetime.now().isoformat(),
                "tool": tool,
                "data": parsed,
            },
        )
        log(f"Completed {req_name}: ok={ok}")

        if ok and caller_client == DEFAULT_CALLER_CLIENT and isinstance(parsed, dict):
            if tool == "send_message":
                mid = parsed.get("id")
                wants_reply = bool(arguments.get("require_reply")) or parsed.get("replies") == "pickUp"
                if mid and wants_reply:
                    state.add_pending(
                        mid,
                        to_client=str(raw.get("to_client") or ""),
                        to_title=str(raw.get("to_title") or ""),
                    )
                    log(f"Poller: watching message {mid} for reply")
            elif tool == "get_replies":
                process_replies_payload(parsed, state, notify=False)
    except Exception as e:
        log(f"Error processing {req_name}: {e}")
        write_inbox(req_name, {"ok": False, "error": str(e)})
    finally:
        cli.close()
        archive_file(req_path)


def maybe_hot_reload(initial_mtime: float) -> None:
    try:
        cur_mtime = SCRIPT_PATH.stat().st_mtime
        if cur_mtime == initial_mtime:
            return
        src = SCRIPT_PATH.read_text(encoding="utf-8")
        compile(src, str(SCRIPT_PATH), "exec")
        log("bridge_daemon.py updated & syntax verified, hot-reloading...")
        os.execv(sys.executable, [sys.executable, str(SCRIPT_PATH)])
    except Exception as e:
        log(f"Hot-reload skipped due to error: {e}")


def append_incoming_message(entry: dict) -> bool:
    items: list[dict] = []
    if INCOMING_FILE.exists():
        try:
            existing = json.loads(INCOMING_FILE.read_text(encoding="utf-8"))
            items = list(existing.get("messages") or [])
        except Exception:
            items = []
    req_id = entry.get("request_id")
    if req_id and any(item.get("request_id") == req_id for item in items):
        return False
    items.append(entry)
    if len(items) > MAX_INCOMING_ITEMS:
        items = items[-MAX_INCOMING_ITEMS:]
    atomic_write_json(
        INCOMING_FILE,
        {
            "updated_at": datetime.datetime.now().isoformat(),
            "count": len(items),
            "messages": items,
        },
    )
    return True


def poll_incoming_hook_messages() -> int:
    """消费所有探测到的 hook-channel/prompts/gemini--* 中的外部主动投递消息。"""
    now_ms = int(time.time() * 1000)
    consumed = 0
    new_entries: list[dict] = []

    for hc_dir in HOOK_CHANNEL_DIRS:
        prompts_dir = hc_dir / "prompts"
        if not prompts_dir.exists():
            continue
        try:
            session_dirs = sorted(
                d for d in prompts_dir.iterdir()
                if d.is_dir() and d.name.startswith("gemini--")
            )
        except Exception:
            continue

        for sdir in session_dirs:
            raw_sid = sdir.name[len("gemini--"):]
            full_sid = f"gemini:{raw_sid}"
            try:
                prompt_files = sorted(
                    p for p in sdir.glob("*.json")
                    if not p.name.startswith(".") and p.is_file()
                )
            except Exception:
                continue
            for pf in prompt_files:
                if pf.with_suffix(".cancel").exists():
                    continue
                try:
                    data = json.loads(pf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                if any(
                    data.get(k) is not None
                    for k in ("takenAt", "startedAt", "cancelledAt", "expiredAt", "refused")
                ):
                    continue
                expires_at = data.get("expiresAt")
                if isinstance(expires_at, (int, float)) and expires_at <= now_ms:
                    continue

                req_id = str(data.get("id") or pf.stem)
                text = str(data.get("text") or "")
                entry = {
                    "received_at": datetime.datetime.now().isoformat(),
                    "session_id": full_sid,
                    "request_id": req_id,
                    "at_ms": data.get("at"),
                    "by": data.get("by"),
                    "as_user": bool(data.get("asUser")),
                    "text": text,
                }
                is_new = append_incoming_message(entry)
                data["takenAt"] = now_ms
                data["startedAt"] = now_ms
                data["channel"] = "observer"
                try:
                    atomic_write_json(pf, data)
                except Exception as e:
                    log(f"Hook consumer failed to ack {pf.name}: {e}")
                if is_new:
                    consumed += 1
                    new_entries.append(entry)
                    notify_macos(
                        "Agent HUD 收到发给 Gemini 的消息",
                        f"目标会话 {full_sid}",
                        text,
                    )
                    copy_to_clipboard(text)
                    log(f"Hook consumer: received message {req_id} for {full_sid}")

    if new_entries:
        last = new_entries[-1]
        preview = " ".join((last.get("text") or "").split())[:100]
        wake_prompt = (
            f"[Agent HUD 自动唤醒] 收到 {len(new_entries)} 条发给 Gemini Desktop 的新消息"
            f"（已写入 {INCOMING_FILE}），请立即读取并按要求处理或回复。"
            f"摘要：{preview}"
        )
        auto_wake_gemini_desktop(wake_prompt, source_label=f"incoming:{last.get('request_id', '')}")
    return consumed


def fetch_active_gemini_sessions() -> list[str]:
    cli = AgentHUDMCP(
        client_name=DEFAULT_CALLER_CLIENT,
        caller_session_id=DEFAULT_CALLER_SESSION_ID,
    )
    try:
        cli.initialize()
        resp = cli.call_tool("list_sessions", {}, timeout=8.0)
        if "error" in resp:
            return []
        parsed = extract_tool_json(resp)
        sessions = parsed.get("sessions") or [] if isinstance(parsed, dict) else []
        raw_ids: list[str] = []
        for s in sessions:
            if not isinstance(s, dict):
                continue
            if s.get("client") not in ("gemini", "gemini-desktop"):
                continue
            sid = str(s.get("id") or "")
            if sid.startswith("gemini:"):
                raw_ids.append(sid[len("gemini:"):])
            elif sid:
                raw_ids.append(sid)
        return raw_ids
    except Exception as e:
        log(f"Observer session refresh error: {e}")
        return []
    finally:
        cli.close()


def write_gemini_observer_heartbeat(raw_sessions: list[str]) -> None:
    if not raw_sessions:
        return
    payload = {
        "pid": os.getpid(),
        "at": int(time.time() * 1000),
        "client": "gemini",
        "sessions": raw_sessions,
    }
    for hc_dir in HOOK_CHANNEL_DIRS:
        if not hc_dir.parent.exists():
            continue
        try:
            obs_dir = hc_dir / "observers"
            obs_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(obs_dir / f"gemini@{os.getpid()}.json", payload)
        except Exception as e:
            log(f"Observer heartbeat write failed ({hc_dir}): {e}")


def main() -> None:
    for d in (OUTBOX_DIR, INBOX_DIR, ARCHIVE_DIR):
        d.mkdir(parents=True, exist_ok=True)

    initial_mtime = SCRIPT_PATH.stat().st_mtime
    state = PollerState()
    if not state.initialized:
        log("Poller: syncing initial reply state (silent)...")
        poll_replies_once(state, notify=False)

    log(
        f"Agent HUD Gemini Bridge started. Watching: {OUTBOX_DIR} "
        f"(poller={POLL_INTERVAL_SECONDS}s, hook_dirs={[str(p) for p in HOOK_CHANNEL_DIRS]}, "
        f"local_llm={'on' if ENABLE_LOCAL_LLM else 'off'}, "
        f"auto_wake={'on' if AUTO_WAKE_GEMINI else 'off'}, ax_trusted={is_ax_trusted()})"
    )
    last_poll = 0.0
    last_hook_poll = 0.0
    last_observer_beat = 0.0
    last_session_refresh = 0.0
    cached_gemini_sessions: list[str] = []
    while True:
        try:
            maybe_hot_reload(initial_mtime)

            files = sorted(
                p
                for p in OUTBOX_DIR.glob("*.json")
                if not p.name.startswith(".") and p.is_file()
            )
            for p in files:
                handle_request(p, state)

            now = time.time()
            if (now - last_hook_poll) >= HOOK_POLL_INTERVAL_SECONDS:
                last_hook_poll = now
                poll_incoming_hook_messages()

            if (now - last_session_refresh) >= OBSERVER_SESSION_REFRESH_SECONDS:
                last_session_refresh = now
                refreshed = fetch_active_gemini_sessions()
                if refreshed:
                    cached_gemini_sessions = refreshed
                    last_observer_beat = now
                    write_gemini_observer_heartbeat(cached_gemini_sessions)
            elif cached_gemini_sessions and (now - last_observer_beat) >= OBSERVER_HEARTBEAT_SECONDS:
                last_observer_beat = now
                write_gemini_observer_heartbeat(cached_gemini_sessions)

            if state.pending and (now - last_poll) >= POLL_INTERVAL_SECONDS:
                last_poll = now
                state.prune_expired()
                if state.pending:
                    poll_replies_once(state, notify=True)
        except KeyboardInterrupt:
            log("Bridge daemon stopped by user.")
            break
        except Exception as e:
            log(f"Loop error: {e}")
        time.sleep(0.4)


if __name__ == "__main__":
    main()
