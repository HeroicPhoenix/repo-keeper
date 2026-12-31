import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from repo_keeper.git import update as update_mirror
from repo_keeper.github import discover, project, request
from repo_keeper.runner import check_dependencies, directory_for, locked, run, slot
from repo_keeper.settings import load


def sample(i):
    return dict(id=i, full_name=f"demo/repo-{i}", default_branch="main")


class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config").mkdir()
        self.cfg = load(self.root)
        self.cfg.token.write_text("test_only")

    def reports(self):
        return sorted((self.cfg.data / "reports").glob("*.json"))

    @patch("repo_keeper.github.request")
    def test_pagination(self, api):
        api.side_effect = [([sample(n) for n in range(1, 101)], '<https://invalid/>; rel="next"'),
                           ([sample(101)], "")]
        self.assertEqual(len(discover(self.cfg)), 101)
        self.assertIn("&page=2", api.call_args.args[0])
        with self.assertRaises(ValueError):
            project(dict(sample(1), full_name="demo/.."))

    @patch("repo_keeper.github.time.sleep")
    @patch("repo_keeper.github.urllib.request.build_opener")
    def test_rate_limit(self, opener, sleep):
        error = HTTPError("url", 429, "limited", {"Retry-After": "12"}, io.BytesIO())
        opener.return_value.open.side_effect = [error, OSError("unavailable")]
        with self.assertRaises(OSError):
            request("/", "test", 1)
        sleep.assert_called_once_with(12)

    @patch("repo_keeper.runner.update")
    @patch("repo_keeper.runner.discover")
    def test_inventory_and_failures(self, inventory, update):
        inventory.return_value = [project(sample(1)), project(sample(2))]
        update.side_effect = [OSError("offline"), {}]
        self.assertFalse(run(self.cfg))
        report = json.loads(self.reports()[-1].read_text())
        self.assertEqual({r["status"] for r in report["projects"]}, {"failed", "empty"})
        inventory.side_effect = OSError("page 2 failed")
        self.assertFalse(run(self.cfg))
        self.assertNotIn("missing", json.loads(self.reports()[-1].read_text()))
        inventory.side_effect = None
        inventory.return_value = []
        self.assertFalse(run(self.cfg))
        self.assertEqual(len(json.loads(self.reports()[-1].read_text())["missing"]), 2)

    @patch("repo_keeper.runner.discover", return_value=[])
    def test_schedule_lock_and_rename(self, inventory):
        now = datetime(2026, 1, 1, 17, 59, tzinfo=timezone.utc)
        self.assertEqual(slot(self.cfg, now), now.timestamp() - 86340)
        self.assertTrue(run(self.cfg, scheduled=True))
        self.assertTrue(run(self.cfg, scheduled=True))
        self.assertEqual(inventory.call_count, 1)
        with locked(self.cfg), self.assertRaises(BlockingIOError):
            run(self.cfg)
        item = project(sample(3))
        folder = directory_for(self.cfg, item)
        folder.mkdir(parents=True)
        item["full_name"] = "new-owner/rename"
        self.assertEqual(directory_for(self.cfg, item), folder)
        item.update(status="empty", submodules=[dict(repository=None, path="sub")])
        check_dependencies(self.cfg, [item])
        self.assertTrue(item["warnings"])

    def test_credential_host_restriction(self):
        helper = Path(__file__).resolve().parents[1] / "repo_keeper" / "credential.py"
        for host in ["github.com", "github.com.example.org"]:
            reply = subprocess.check_output([sys.executable, helper, "get"],
                                            input=f"protocol=https\nhost={host}\n\n",
                                            text=True, env=dict(os.environ, RK_TOKEN_PATH=str(self.cfg.token)))
            self.assertEqual("password=test_only" in reply, host == "github.com")

    def test_settings(self):
        path = self.root / "config" / "config.yaml"
        path.write_text("keep: 4\nzip: false\n")
        with patch.dict(os.environ, RK_WORKERS="1"):
            cfg = load(self.root)
            self.assertEqual((cfg.keep, cfg.zip, cfg.workers), (4, False, 1))
        path.write_text("keep: -1")
        with self.assertRaises(ValueError):
            load(self.root)

    def test_backup_stages_on_archive_volume(self):
        source = self.root / "source"
        subprocess.run(["git", "init", "-b", "main", str(source)], check=True, capture_output=True)
        (source / "sample.txt").write_text("sample\n")
        subprocess.run(["git", "-C", str(source), "add", "sample.txt"], check=True)
        subprocess.run(["git", "-C", str(source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "-c", "core.hooksPath=/dev/null",
                        "commit", "-m", "Sample"], check=True, capture_output=True)
        item = project(sample(1))
        item["url"] = str(source)
        with patch("repo_keeper.runner.discover", return_value=[item]), \
             patch("repo_keeper.runner.update", side_effect=lambda repo, url, branch, _: update_mirror(repo, url, branch)):
            self.assertTrue(run(self.cfg))
        backups = self.root / "backups"
        self.assertTrue(list((backups / "github").rglob("*.bundle")))
        self.assertTrue((backups / ".staging").is_dir())
        self.assertFalse((self.root / "storage" / "backups").exists())
