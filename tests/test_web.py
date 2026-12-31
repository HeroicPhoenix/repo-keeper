import base64
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from repo_keeper.git import update
from repo_keeper.schedule import bounds, get_schedule, save_schedule
from repo_keeper.settings import Settings
from repo_keeper.web import create_app


class WebTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.cfg = Settings(Path(root.name), min_free_mb=0)
        schedule = dict(frequency="daily", time="02:00", hours=6, weekday=0, timezone="Asia/Shanghai")
        save_schedule(self.cfg, schedule, datetime.now(timezone.utc))
        self.opener = build_opener(ProxyHandler({}))
        self.authorization = "Basic " + base64.b64encode(b"admin:test-password").decode()
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with patch.dict("os.environ", {"RK_WEB_PASSWORD": "test-password", "RK_WEB_USER": "admin"}):
            app = create_app(self.cfg)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(setattr, server, "should_exit", True)
        self.wait_until(lambda: server.started)

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for the dashboard")
            time.sleep(0.02)

    def request(self, path, data=None, authenticated=True, csrf=True):
        headers = {"Authorization": self.authorization} if authenticated else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-Repo-Keeper"] = "dashboard"
            data = json.dumps(data).encode()
        with self.opener.open(Request(self.url + path, data=data, headers=headers), timeout=5) as response:
            if response.headers.get_content_type() == "application/json":
                return response.status, json.load(response)
            return response.status, response.read()

    def test_access_and_schedule_persistence(self):
        with self.assertRaises(HTTPError) as denied:
            self.request("/api/state", authenticated=False)
        self.assertEqual(denied.exception.code, 401)
        self.assertIn(b"Repo Keeper", self.request("/")[1])
        self.assertIn(b"const weekdays", self.request("/app.js")[1])
        schedule = dict(frequency="weekly", time="03:45", weekday=1, hours=6, timezone="Asia/Shanghai")
        with self.assertRaises(HTTPError) as csrf:
            self.request("/api/schedule", schedule, csrf=False)
        self.assertEqual(csrf.exception.code, 403)
        self.request("/api/schedule", schedule)
        self.assertEqual(get_schedule(self.cfg)["time"], "03:45")
        self.assertFalse(self.request("/api/state")[1]["schedule"]["due"])
        with self.assertRaises(HTTPError) as invalid:
            self.request("/api/schedule", dict(schedule, time="24:01"))
        self.assertEqual(invalid.exception.code, 400)

    def test_manual_check_creates_backup_and_history(self):
        source = self.cfg.root / "source"
        subprocess.run(["git", "init", "-b", "main", str(source)], check=True, capture_output=True)
        (source / "sample.txt").write_text("test content\n")
        subprocess.run(["git", "-C", str(source), "add", "sample.txt"], check=True)
        subprocess.run(["git", "-C", str(source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "-c", "core.hooksPath=/dev/null",
                        "commit", "-m", "Sample"], check=True, capture_output=True)
        item = dict(id=9, full_name="example/project", url=str(source), default_branch="main")
        entered, release = threading.Event(), threading.Event()

        def discover_projects(cfg):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test did not release discovery")
            return [item]

        def fetch_mirror(repo, url, branch, token_file):
            return update(repo, url, branch)

        with patch("repo_keeper.runner.discover", side_effect=discover_projects), \
             patch("repo_keeper.runner.update", side_effect=fetch_mirror):
            try:
                self.assertEqual(self.request("/api/run", {})[0], 202)
                self.assertTrue(entered.wait(5))
                active = self.request("/api/state")[1]["active"]
                self.assertEqual(active["trigger"], "manual")
                self.assertIn("discover", [event["action"] for event in active["events"]])
                with self.assertRaises(HTTPError) as conflict:
                    self.request("/api/run", {})
                self.assertEqual(conflict.exception.code, 409)
            finally:
                release.set()
            self.wait_until(lambda: self.request("/api/history")[1]["total"] == 1)
        item = self.request("/api/history")[1]["rows"][0]
        self.assertEqual((item["trigger"], item["ok"], item["counts"]["updated"]), ("manual", True, 1))
        report = self.request("/api/runs/" + item["id"])[1]
        self.assertIn("archive", [event["action"] for event in report["events"]])
        self.assertTrue(list((self.cfg.backups / "github").rglob("*.bundle")))

    def test_legacy_history_pagination_and_logs(self):
        reports = self.cfg.data / "reports"
        reports.mkdir(parents=True)
        record = dict(start="2026-01-02T00:00:00Z", end="2026-01-02T00:00:02Z",
                      ok=False, discovered=1, published_bytes=0,
                      projects=[dict(name="example/project", status="failed", error="example failure")])
        for number in range(1, 17):
            (reports / f"20260102T000000{number:06d}Z.json").write_text(json.dumps(record))
        first = self.request("/api/history")[1]
        self.assertEqual((first["total"], len(first["rows"])), (16, 15))
        second = self.request("/api/history?page=2")[1]
        self.assertEqual(len(second["rows"]), 1)
        run = self.request("/api/runs/" + second["rows"][0]["id"])[1]
        self.assertEqual(run["events"][0]["detail"], "example failure")

    def test_schedule_bounds_daily_weekly_interval(self):
        start = datetime(2026, 1, 5, 18, 29, tzinfo=timezone.utc)
        values = dict(frequency="daily", time="02:30", weekday=0, hours=6, timezone="Asia/Shanghai")
        for frequency, delta in (("daily", 60), ("interval", 60), ("weekly", 6 * 86400 + 60)):
            settings = save_schedule(self.cfg, dict(values, frequency=frequency), start)
            due, upcoming = bounds(settings, start)
            self.assertLessEqual(due, start.timestamp())
            self.assertEqual(upcoming - start.timestamp(), delta)
