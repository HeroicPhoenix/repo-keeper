import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from repo_keeper.archive import generations, restore, snapshot, verify
from repo_keeper.git import git, refs, update


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        self.cache = self.root / "mirror.git"
        self.out = self.root / "backups"
        self.stage = self.root / "staging"
        self.project = dict(id=7, full_name="demo/app", url=str(self.source), default_branch="main")
        git(None, "init", "-b", "main", self.source)
        self.local("config", "user.email", "test@example.invalid")
        self.local("config", "user.name", "Test")

    def local(self, *args):
        subprocess.run(["git", *args], cwd=self.source, check=True, stdout=subprocess.PIPE,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))

    def commit(self, text, name="file"):
        (self.source / name).write_text(text)
        self.local("add", ".")
        self.local("commit", "-m", "test")

    def backup(self, **kwargs):
        current = update(self.cache, self.project["url"], self.project["default_branch"])
        return snapshot(self.cache, self.project, current, self.out, self.stage, **kwargs)

    def test_history_and_offline_restore(self):
        self.assertFalse(update(self.cache, str(self.source), "main"))
        self.commit("first")
        self.local("branch", "dev")
        self.local("tag", "-a", "v1", "-m", "tag")
        self.commit("second")
        original = refs(self.source)
        self.backup()
        first = generations(self.out)[0]
        times = {p: p.stat().st_mtime_ns for p in self.out.iterdir()}
        self.assertEqual(self.backup(audit=True)[:2], ("unchanged", 0))
        self.assertEqual(times, {p: p.stat().st_mtime_ns for p in self.out.iterdir()})
        self.local("tag", "v2")
        self.assertEqual(self.backup()[0], "updated")
        self.assertEqual(len(list(self.out.glob("*.zip"))), 1)
        self.local("branch", "-D", "dev")
        self.local("reset", "--hard", "HEAD~")
        self.backup()
        shutil.rmtree(self.cache)
        shutil.rmtree(self.source)
        restored = self.root / "restored"
        restore(first, restored)
        self.assertEqual(refs(restored), original)
        self.assertEqual((restored / "file").read_text(), "second")
        with self.assertRaises(FileExistsError):
            restore(first, restored)

    def test_rotation_corruption_and_failure(self):
        for i in range(4):
            self.commit(str(i))
            self.backup()
        self.assertEqual(len(generations(self.out)), 3)
        self.assertEqual(len(list(self.out.glob("*.zip"))), 1)
        latest = generations(self.out)[0]
        self.commit("change")
        with self.assertRaises(OSError):
            self.backup(minimum=10**20)
        with patch.object(Path, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.backup()
        self.assertEqual(generations(self.out)[0], latest)
        verify(latest)
        self.backup()
        latest = generations(self.out)[0]
        latest.with_suffix(".bundle").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            verify(latest)
        self.assertEqual(self.backup()[0], "updated")
        verify(generations(self.out)[0], require_zip=True)

    def test_lfs_history(self):
        self.local("lfs", "install", "--local")
        self.local("lfs", "track", "*.bin")
        self.commit("old", "test.bin")
        self.commit("new", "test.bin")
        info = self.backup()[2]
        self.assertEqual(len(info["lfs_objects"]), 2)
        self.commit("update")
        self.backup(keep=1)
        self.assertEqual(len(list(self.out.glob("*.tar"))), 1)
        shutil.rmtree(self.source)
        shutil.rmtree(self.cache)
        restored = self.root / "restored"
        restore(generations(self.out)[0], restored)
        self.assertEqual((restored / "test.bin").read_text(), "new")
        git(restored, "checkout", "HEAD~2")
        git(restored, "lfs", "checkout")
        self.assertEqual((restored / "test.bin").read_text(), "old")

    def test_branch_change_zip_and_submodule(self):
        self.commit("start")
        self.local("branch", "dev")
        self.backup()
        self.project["default_branch"] = "dev"
        self.assertEqual(self.backup()[0], "updated")
        self.local("switch", "dev")
        commit = git(self.source, "rev-parse", "HEAD")
        self.local("update-index", "--add", "--cacheinfo", f"160000,{commit},dependency")
        (self.source / ".gitmodules").write_text(
            '[submodule "dependency"]\npath = dependency\nurl = https://github.com/demo/app.git\n')
        self.local("add", ".gitmodules")
        self.local("commit", "-m", "pin dependency")
        info = self.backup(include_zip=False)[2]
        self.assertEqual(info["submodules"], [dict(path="dependency", repository="demo/app", commit=commit)])
        self.assertFalse(list(self.out.glob("*.zip")))
        dest = self.root / "offline"
        restore(generations(self.out)[0], dest, mirror=True)
        self.assertEqual(git(dest, "symbolic-ref", "HEAD"), "refs/heads/dev")
