"""Same-origin dashboard and backup API."""
import base64
import binascii
import hmac
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .runner import active_run, run, schedule_status
from .schedule import save_schedule

RUN_ID = re.compile(r"[0-9]{8}T[0-9]{12}Z")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/app.css": ("app.css", "text/css")}
PAGE_SIZE = 15


def counts(report):
    status = dict.fromkeys(("updated", "unchanged", "failed", "empty"), 0)
    for item in report.get("projects", []):
        status[item["status"]] += 1
    return status


def summary(path, report):
    return {**{k: report.get(k) for k in ("start", "end", "ok", "trigger", "discovered",
                                          "published_bytes")}, "id": path.stem,
            "counts": counts(report), "missing": len(report.get("missing", []))}


def detail(path):
    report = json.loads(path.read_text())
    if "events" not in report:
        report["events"] = [dict(at=report["end"], level="error" if item["status"] == "failed" else "info",
                                 action=item["status"], repo=item["name"], detail=item.get("error", ""))
                            for item in report.get("projects", [])]
        if report.get("error"):
            report["events"].append(dict(at=report["end"], level="error", action="error",
                                         repo=None, detail=report["error"]))
    return {**report, "id": path.stem}


class Dashboard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.jobs = threading.Condition()
        self.pending = False
        self.running = False

    def enqueue(self):
        with self.jobs:
            if self.pending or self.running or active_run(self.cfg) is not None:
                return False
            self.pending = True
            self.jobs.notify()
            return True

    def configure(self, settings):
        with self.jobs:
            save_schedule(self.cfg, settings, datetime.now(timezone.utc))
            self.jobs.notify()

    def worker(self):
        while True:
            with self.jobs:
                manual = self.pending
                self.pending = False
                self.running = True
            try:
                run(self.cfg, scheduled=not manual)
            except BlockingIOError:
                if manual:
                    print("Manual backup skipped because another process holds the backup lock", flush=True)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                print(f"Backup scheduler: {exc}", flush=True)
            finally:
                with self.jobs:
                    self.running = False
                    if not self.pending:
                        self.jobs.wait(timeout=15)

    def history(self, page):
        paths = sorted((p for p in (self.cfg.data / "reports").glob("*.json")
                        if RUN_ID.fullmatch(p.stem)), reverse=True)
        total = len(paths)
        offset = (page - 1) * PAGE_SIZE
        rows = []
        for path in paths[offset:offset + PAGE_SIZE]:
            try:
                rows.append(summary(path, json.loads(path.read_text())))
            except (FileNotFoundError, json.JSONDecodeError):
                continue
        return dict(rows=rows, page=page, page_size=PAGE_SIZE, total=total)

    def state(self):
        now = datetime.now(timezone.utc)
        return dict(schedule=schedule_status(self.cfg, now),
                    active=active_run(self.cfg), history=self.history(1))


def credentials(cfg):
    secret_file = cfg.root / "config" / "web_password"
    password = os.getenv("RK_WEB_PASSWORD")
    if password is None and secret_file.exists():
        password = secret_file.read_text().rstrip("\r\n")
    user = os.getenv("RK_WEB_USER", "admin")
    if not user or ":" in user or not password or len(password) < 12:
        raise ValueError("请在 config/web_password 设置至少 12 字符的管理密码，并使用有效的管理用户名")
    return f"{user}:{password}".encode()


def handler(dashboard, expected):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RepoKeeper"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def respond(self, status, value, kind="application/json", headers=()):
            if isinstance(value, bytes):
                body = value
            else:
                body = json.dumps(value, ensure_ascii=True).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                             "form-action 'none'; style-src 'self' 'unsafe-inline'")
            for name, val in headers:
                self.send_header(name, val)
            self.end_headers()
            self.wfile.write(body)

        def authenticated(self):
            scheme, _, value = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() == "basic":
                try:
                    if hmac.compare_digest(base64.b64decode(value, validate=True), expected):
                        return True
                except (binascii.Error, ValueError):
                    pass
            self.respond(HTTPStatus.UNAUTHORIZED, {"error": "请登录 Repo Keeper"},
                         headers=(("WWW-Authenticate", 'Basic realm="Repo Keeper", charset="UTF-8"'),))
            return False

        def do_GET(self):
            if not self.authenticated():
                return
            target = urlsplit(self.path)
            try:
                if target.path in ASSETS:
                    name, kind = ASSETS[target.path]
                    return self.respond(200, Path(__file__).with_name("static").joinpath(name).read_bytes(), kind)
                if target.path == "/api/state":
                    return self.respond(200, dashboard.state())
                if target.path == "/api/history":
                    raw = parse_qs(target.query).get("page", ["1"])[0]
                    if not re.fullmatch(r"[1-9][0-9]{0,6}", raw):
                        return self.respond(400, {"error": "页码无效"})
                    return self.respond(200, dashboard.history(int(raw)))
                run_id = target.path.removeprefix("/api/runs/")
                if RUN_ID.fullmatch(run_id) and target.path.startswith("/api/runs/"):
                    return self.respond(200, detail(dashboard.cfg.data / "reports" / (run_id + ".json")))
            except FileNotFoundError:
                pass
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                print(f"Dashboard request: {exc}", flush=True)
                return self.respond(500, {"error": "读取备份状态失败，请检查服务端日志"})
            self.respond(404, {"error": "找不到请求的资源"})

        def do_POST(self):
            if not self.authenticated():
                return
            if self.headers.get("X-Repo-Keeper") != "dashboard" or self.headers.get_content_type() != "application/json":
                return self.respond(403, {"error": "请求来源无效"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 4096:
                    raise ValueError("请求内容长度无效")
                data = json.loads(self.rfile.read(size))
                if self.path == "/api/run":
                    if dashboard.enqueue():
                        return self.respond(202, {"ok": True})
                    return self.respond(409, {"error": "已有备份任务在运行或排队"})
                if self.path == "/api/schedule":
                    dashboard.configure(data)
                    return self.respond(200, schedule_status(dashboard.cfg, datetime.now(timezone.utc)))
            except ValueError as exc:
                return self.respond(400, {"error": str(exc)})
            except OSError as exc:
                print(f"Dashboard update: {exc}", flush=True)
                return self.respond(500, {"error": "无法写入运行数据，请检查目录权限"})
            self.respond(404, {"error": "找不到请求的资源"})

    return Handler


def web(cfg, host, port):
    dashboard = Dashboard(cfg)
    with ThreadingHTTPServer((host, port), handler(dashboard, credentials(cfg))) as server:
        threading.Thread(target=dashboard.worker, name="backup-scheduler", daemon=True).start()
        print(f"Repo Keeper dashboard listening on {host}:{port}", flush=True)
        server.serve_forever()
