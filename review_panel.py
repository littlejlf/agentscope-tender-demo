"""本机合同审查面板，复用现有命令入口及报告。"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4
import webbrowser

ROOT = Path(__file__).resolve().parent
PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
JOBS = {}
LOCK = Lock()


def event(message, name, trace, start, **fields):
    details = " ".join(f"{key}={value}" for key, value in fields.items())
    print(f"{message} | event={name} trace={trace} elapsed_ms={int((monotonic()-start)*1000)} {details}", flush=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Panel(BaseHTTPRequestHandler):
    """仅提供项目报告读取和本机审查启动。"""

    def log_message(self, *_):
        pass

    def send_content(self, data, status=200, mime="application/json; charset=utf-8"):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def trusted_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{PORT}"

    def do_GET(self):
        if not self.trusted_host():
            return self.send_content({"error": "请使用本机面板地址"}, 403)
        path = urlsplit(self.path).path
        if path == "/":
            return self.send_content((ROOT / "review_panel.html").read_bytes(), mime="text/html; charset=utf-8")
        if path == "/api/history":
            reports = sorted((p for p in ROOT.glob("*/comparison.json") if p.is_file()),
                             key=lambda p: p.stat().st_mtime, reverse=True)
            return self.send_content([p.parent.name for p in reports])
        if not re.fullmatch(r"/api/(report|job)/[^/]+", path):
            return self.send_content({"error": "页面不存在"}, 404)
        from urllib.parse import unquote
        name = unquote(path.rsplit("/", 1)[-1])
        if path.startswith("/api/job/"):
            with LOCK:
                job = JOBS.get(name)
            if not job:
                return self.send_content({"error": "任务不存在"}, 404)
            process, directory = job
            code = process.poll()
            log_path = ROOT / f"{directory}.console.log"
            with log_path.open("rb") as stream:
                stream.seek(max(0, log_path.stat().st_size - 8192))
                events = re.findall(r"event=([a-z_.]+)", stream.read().decode("utf-8", errors="replace"))
            return self.send_content({"code": code, "directory": directory, "event": events[-1] if events else None})
        folder = (ROOT / name).resolve()
        if folder.parent != ROOT or folder.name != name:
            return self.send_content({"error": "报告路径无效"}, 400)
        try:
            self.send_content(read_json(folder / "comparison.json"))
        except (OSError, ValueError):
            self.send_content({"error": "报告尚未生成或无法读取"}, 404)

    def do_POST(self):
        if not self.trusted_host() or self.headers.get("Origin") != ORIGIN or self.path != "/api/job":
            return self.send_content({"error": "请求来源无效"}, 403)
        trace, start = uuid4().hex[:12], monotonic()
        event("[步骤 1/2] 已收到比对请求，校验本地文件", "panel.received", trace, start)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError
            inputs = json.loads(self.rfile.read(length))
            sources = [Path(inputs[key]).expanduser().resolve() for key in ("template", "contract")]
            if any(p.suffix.lower() not in {".pdf", ".doc", ".docx"} or not p.is_file() for p in sources):
                raise ValueError
        except (ValueError, OSError, TypeError, KeyError):
            event("[步骤 1/2] 文件校验失败，请检查路径和格式", "panel.rejected", trace, start)
            return self.send_content({"error": "请填写存在的 PDF、DOC 或 DOCX 文件路径"}, 400)
        name = f"panel-review-{datetime.now():%Y%m%d-%H%M%S}-{trace}"
        try:
            with (ROOT / f"{name}.console.log").open("xb") as log:
                command = [sys.executable, "-X", "utf8", str(ROOT / "autonomous_compare.py"),
                           "--structured-review", "--template", str(sources[0]), "--contract", str(sources[1]),
                           "--out", str(ROOT / name), "--http-transport", "sync-thread", "--timeout", "3600"]
                process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            event("[步骤 2/2] 审查进程启动失败，请检查 Python 和目录权限", "panel.failed",
                  trace, start, errno=error.errno)
            return self.send_content({"error": "审查进程启动失败"}, 500)
        with LOCK:
            JOBS[trace] = process, name

        def completed():
            code = process.wait()
            event("[步骤 2/2] 审查进程已结束，请查看报告或子进程日志", "panel.completed",
                  trace, start, exit_code=code)

        from threading import Thread
        Thread(target=completed, daemon=True).start()
        event("[步骤 2/2] 已启动审查进程，等待报告", "panel.started", trace, start)
        self.send_content({"id": trace}, 202)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", PORT), Panel) as server:
        print(f"合同对比面板已启动 {ORIGIN}", flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(ORIGIN)
        server.serve_forever()
