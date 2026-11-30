"""
本地 Agent 的桌面壳：起一个只有本机能访问的 HTTP 服务，把 chat.html 当界面，
浏览器自动打开；关闭窗口或 Ctrl+C 即退出。

用法：
    py web\\app_server.py          （开发/直接跑）
    本地Agent.exe                  （打包后双击，行为一样）
"""
from __future__ import annotations

import json
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

# ---- 路径处理：源码运行 vs 打包运行 ----
FROZEN = getattr(sys, "frozen", False)
PROJECT_ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
# 打包后 chat.html 在 _MEIPASS/web 里
RES_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)) / "web"
sys.path.insert(0, str(PROJECT_ROOT))          # 保证能 import config / graph / skills

HOST = "127.0.0.1"
PORT = 8765
PAGE = RES_DIR / "chat.html"

from config import MAX_ITERATIONS, MODEL_NAME, OLLAMA_BASE_URL  # noqa: E402
from graph import agent, apply_led_fix, guard_demo, rescue_action_name                             # noqa: E402
from skill_base import log                                       # noqa: E402


def _ollama_ready() -> tuple[bool, str]:
    """探测 Ollama 服务是否可用，避免用户在界面上看到莫名其妙失败"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE_URL}/api/tags", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
        names = [m.get("name", "") for m in data.get("models", [])]
        if any(n == MODEL_NAME or n.startswith(MODEL_NAME.split(":")[0]) for n in names):
            return True, ""
        return False, f"模型未拉取（ollama pull {MODEL_NAME}）"
    except Exception:
        return False, "Ollama 未启动（ollama serve）"


def _fmt_args(args: dict) -> str:
    """把工具参数压成一行短文本，前端只显示这个"""
    if not args:
        return ""
    parts = []
    for k, v in args.items():
        s = str(v).replace("\n", " ")
        if len(s) > 60:
            s = s[:57] + "…"
        parts.append(f"{k}={s}")
    return " · ".join(parts)


def run_chat(session_id: str, message: str) -> dict:
    """跑一轮 Agent，返回回答 + 本次这一轮的工具调用轨迹"""
    t0 = time.time()

    # 先拿本轮之前的消息条数，用来只截取"这一轮"新增的消息
    prev = 0
    try:
        st = agent.get_state({"configurable": {"thread_id": session_id}})
        prev = len((st.values or {}).get("messages", []))
    except Exception:
        prev = 0

    result = agent.invoke(
        {"messages": [("user", message)]},
        config={
            "configurable": {"thread_id": session_id},
            "recursion_limit": MAX_ITERATIONS * 4,
        },
    )

    tools: list[dict] = []
    for m in result["messages"][prev:]:
        if getattr(m, "tool_calls", None):
            for tc in m.tool_calls:
                tools.append({"name": tc["name"], "args": _fmt_args(tc.get("args") or {})})
        elif m.__class__.__name__ == "ToolMessage" and tools:
            snippet = str(m.content).replace("\n", " ")
            tools[-1]["result"] = snippet[:100]

    answer = guard_demo(result["messages"][-1].content or "", result["messages"])
    answer, rescued = rescue_action_name(answer, result["messages"])
    if rescued:
        tools.append(rescued)          # 兜底执行也进轨迹，界面上看得见
    answer = apply_led_fix(answer, message, result["messages"])
    return {"answer": answer, "tools": tools, "ms": int((time.time() - t0) * 1000)}


class Handler(BaseHTTPRequestHandler):
    server_version = "PCBA-Test/1.0"

    def log_message(self, fmt, *a):          # 静音默认访问日志
        return

    # ---- 工具方法 ----
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    # ---- 路由 ----
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            except Exception as e:
                self._send(500, f"页面缺失：{e}".encode("utf-8"), "text/plain; charset=utf-8")
        elif path == "/api/status":
            ready, reason = _ollama_ready()
            self._json({"model": MODEL_NAME, "ready": ready, "reason": reason})
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != "/api/chat":
            self._json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            sid = str(payload.get("session_id") or "web-default")[:64]
            msg = str(payload.get("message") or "").strip()
            if not msg:
                self._json({"answer": "", "tools": [], "ms": 0, "error": "空消息"})
                return
            log.info(f"[Web] session={sid} 提问={msg[:60]}")
            out = run_chat(sid, msg)
            log.info(f"[Web] 回答 {out['ms']}ms，工具 {len(out['tools'])} 次")
            self._json(out)
        except Exception as e:
            log.error(f"[Web] 处理失败：{e}")
            self._json({"answer": "", "tools": [], "ms": 0, "error": f"{type(e).__name__}: {e}"}, 200)


def main():
    if not PAGE.exists():
        print(f"[错误] 找不到界面文件：{PAGE}")
        sys.exit(1)

    ready, reason = _ollama_ready()
    print("=" * 58)
    print(f"  电路板智能测试系统   {MODEL_NAME}")
    print(f"  Ollama：{'已连接' if ready else '未就绪 - ' + reason}")
    print(f"  界面：http://{HOST}:{PORT}/")
    print("  关闭本窗口即退出")
    print("=" * 58)

    # 端口已被占用（多半是已经开着一个实例）：不再抢端口，直接把界面指向已有服务
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        webbrowser.open(f"http://{HOST}:{PORT}/")
        return

    threading.Timer(0.8, lambda: webbrowser.open(f"http://{HOST}:{PORT}/")).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
