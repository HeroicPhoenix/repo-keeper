import base64
import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from repo_keeper.schedule import bounds, get_schedule, save_schedule
from repo_keeper.settings import Settings
from repo_keeper.web import Dashboard, handler


class WebTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.cfg = Settings(Path(root.name))
        self.dashboard = Dashboard(self.cfg)
        self.opener = build_opener(ProxyHandler({}))
        self.authorization = "Basic " + base64.b64encode(b"admin:test-password").decode()
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.dashboard, b"admin:test-password"))
        self.url = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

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
        self.assertEqual(self.request("/api/run", {})[0], 202)
        with self.assertRaises(HTTPError) as conflict:
            self.request("/api/run", {})
        self.assertEqual(conflict.exception.code, 409)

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
