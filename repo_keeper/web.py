"""Same-origin dashboard and backup API."""
import asyncio
import base64
import binascii
import hmac
import json
import os
import re
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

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
        self.stopping = False

    def enqueue(self):
        with self.jobs:
            if self.stopping or self.pending or self.running or active_run(self.cfg) is not None:
                return False
            self.pending = True
            self.jobs.notify()
            return True

    def configure(self, settings):
        with self.jobs:
            save_schedule(self.cfg, settings, datetime.now(timezone.utc))
            self.jobs.notify()

    def stop(self):
        with self.jobs:
            self.stopping = True
            self.jobs.notify()

    def worker(self):
        while True:
            with self.jobs:
                if self.stopping:
                    return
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
                    if not self.pending and not self.stopping:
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
        with self.jobs:
            queued = self.pending
        return dict(schedule=schedule_status(self.cfg, now), queued=queued,
                    active=active_run(self.cfg), history=self.history(1))


def credentials(cfg):
    secret_file = cfg.root / "config" / "web_password"
    password = os.getenv("RK_WEB_PASSWORD")
    if password is None and secret_file.exists():
        password = secret_file.read_text().rstrip("\r\n")
    user = os.getenv("RK_WEB_USER", "admin")
    if not user or ":" in user or not password or len(password) < 12:
        raise ValueError("请通过 RK_WEB_PASSWORD 或 config/web_password 设置至少 12 字符的管理密码，并填写有效的用户名")
    return f"{user}:{password}".encode()


def authenticated(request, expected):
    scheme, _, encoded = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "basic":
        try:
            return hmac.compare_digest(base64.b64decode(encoded, validate=True), expected)
        except (binascii.Error, ValueError):
            pass
    return False


async def dashboard_body(request: Request):
    content_type = request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if request.headers.get("X-Repo-Keeper") != "dashboard" or content_type != "application/json":
        raise HTTPException(403, "请求来源无效")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(400, "请求内容长度无效")
        body.extend(chunk)
    if not body:
        raise HTTPException(400, "请求内容长度无效")
    try:
        return json.loads(body)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "请求内容必须是有效的 JSON") from exc


def create_app(cfg):
    dashboard = Dashboard(cfg)
    expected = credentials(cfg)

    @asynccontextmanager
    async def lifespan(app):
        worker = threading.Thread(target=dashboard.worker, name="backup-scheduler", daemon=True)
        worker.start()
        try:
            yield
        finally:
            dashboard.stop()
            await asyncio.to_thread(worker.join, 1)

    app = FastAPI(title="Repo Keeper", lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def secure(request: Request, call_next):
        if authenticated(request, expected):
            try:
                response = await call_next(request)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                print(f"Dashboard request: {exc}", flush=True)
                response = JSONResponse({"error": "操作失败，请检查服务端日志和目录权限"}, 500)
        else:
            response = JSONResponse({"error": "请登录 Repo Keeper"}, 401, headers={
                "WWW-Authenticate": 'Basic realm="Repo Keeper", charset="UTF-8"',
            })
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                                       "base-uri 'none'; form-action 'none'; "
                                       "style-src 'self' 'unsafe-inline'",
        })
        return response

    @app.exception_handler(StarletteHTTPException)
    async def route_error(request, exc):
        message = "找不到请求的资源" if exc.status_code == 404 else exc.detail
        return JSONResponse({"error": message}, exc.status_code, headers=exc.headers)

    @app.get("/api/state")
    def state():
        return dashboard.state()

    @app.get("/api/history")
    def history(page: str = "1"):
        if not re.fullmatch(r"[1-9][0-9]{0,6}", page):
            raise HTTPException(400, "页码无效")
        return dashboard.history(int(page))

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        if not RUN_ID.fullmatch(run_id):
            raise HTTPException(404)
        try:
            return detail(cfg.data / "reports" / (run_id + ".json"))
        except FileNotFoundError as exc:
            raise HTTPException(404) from exc

    @app.post("/api/run", status_code=202, dependencies=[Depends(dashboard_body)])
    def run_backup():
        if not dashboard.enqueue():
            raise HTTPException(409, "已有备份任务在运行或排队")
        return {"ok": True}

    @app.post("/api/schedule")
    def update_schedule(data=Depends(dashboard_body)):
        try:
            dashboard.configure(data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return schedule_status(cfg, datetime.now(timezone.utc))

    @app.get("/")
    @app.get("/app.js")
    @app.get("/app.css")
    def asset(request: Request):
        name, kind = ASSETS[request.url.path]
        path = Path(__file__).with_name("static") / name
        return Response(path.read_bytes(), media_type=kind)

    return app


def web(cfg, host, port):
    uvicorn.run(create_app(cfg), host=host, port=port, workers=1, access_log=False,
                server_header=False, proxy_headers=False)
