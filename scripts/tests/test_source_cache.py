"""Offline Git fixtures for the source/dependency cache invariants."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]

class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env.update(GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                        GIT_CONFIG_GLOBAL=str(self.root / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                        DEPENDENCY_GIT_CACHE=str(self.root / "cache"),
                        GITHUB_STEP_SUMMARY=str(self.root / "summary.md"))
        self.remote = self.root / "remote"
        self.remote.mkdir()
        self.git(self.remote, "init", "-b", "main")
        self.commit(self.remote, "one")
        self.url = "https://example.invalid/fixture.git"
        self.git(self.remote, "config", "--global", f"url.file://{self.remote}.insteadOf", self.url)

    def run_cmd(self, *args, cwd=None, env=None):
        return subprocess.check_output(args, cwd=cwd, env=env or self.env, text=True, stderr=subprocess.STDOUT).strip()
    def git(self, cwd, *args):
        return self.run_cmd("git", "-C", str(cwd), *args)
    def commit(self, cwd, data):
        (cwd / "file").write_text(data)
        self.git(cwd, "add", "file")
        self.git(cwd, "commit", "-m", data)
        return self.git(cwd, "rev-parse", "HEAD")
    def checkout(self, name, mode, ref="main", depth="full"):
        dest = self.root / name
        env = dict(self.env, SOURCE_SYNC_MODE=mode)
        out = self.run_cmd("bash", str(SCRIPTS / "source_cache_git.sh"),
                           "fixture", self.url, ref, str(dest), depth, "no", env=env)
        return dest, out

    def test_cache_and_resync(self):
        d, out = self.checkout("first", "resync")
        self.assertEqual((d / "file").read_text(), "one")
        old = self.git(d, "rev-parse", "HEAD")
        self.assertIn("network fetch: true", out)
        self.assertIn(old, (self.root / "summary.md").read_text())
        (d / "file").write_text("patched, never cache")
        new = self.commit(self.remote, "two")
        d, out = self.checkout("second", "cached")
        self.assertEqual((d / "file").read_text(), "one")
        self.assertEqual(self.git(d, "rev-parse", "HEAD"), old)
        self.assertIn("network fetch: false", out)
        d, out = self.checkout("third", "resync")
        self.assertEqual(self.git(d, "rev-parse", "HEAD"), new)
        self.assertEqual((d / "file").read_text(), "two")
        self.assertIn("network fetch: true", out)
        d, out = self.checkout("fourth", "cached", ref=old)
        self.assertEqual(self.git(d, "rev-parse", "HEAD"), old)
        self.assertIn("network fetch: false", out)

    def test_shallow_fresh_and_cached(self):
        d, _ = self.checkout("first", "resync", ref="@default", depth="shallow")
        self.assertEqual((d / "file").read_text(), "one")
        self.commit(self.remote, "two")
        d, out = self.checkout("second", "cached", ref="@default", depth="shallow")
        self.assertEqual((d / "file").read_text(), "one")
        self.assertIn("network fetch: false", out)
        d, out = self.checkout("third", "fresh", ref="@default", depth="shallow")
        self.assertEqual((d / "file").read_text(), "two")
        self.assertIn("network fetch: true", out)

    def test_cached_submodule(self):
        sub = self.root / "subremote"
        sub.mkdir()
        self.git(sub, "init", "-b", "main")
        self.commit(sub, "sub-one")
        self.env["GIT_ALLOW_PROTOCOL"] = "file:https"
        self.git(self.remote, "submodule", "add", str(sub), "child")
        self.git(self.remote, "commit", "-am", "add submodule")
        def run(name, mode):
            d = self.root / name
            out = self.run_cmd("bash", str(SCRIPTS / "source_cache_git.sh"),
                "fixture", self.url, "main", str(d), "full", "yes",
                env=dict(self.env, SOURCE_SYNC_MODE=mode))
            self.assertEqual((d / "child/file").read_text(), "sub-one")
            return out
        run("first", "resync")
        # No remote exists for either repo: a genuine cache-only reconstruction.
        self.remote.rename(self.root / "remote-offline")
        sub.rename(self.root / "sub-offline")
        self.assertIn("network fetch: false", run("second", "cached"))

    def test_source_lock_replay(self):
        root = self.root / "source"
        root.mkdir()
        project = root / "common"
        self.run_cmd("git", "clone", str(self.remote), str(project))
        repo = self.root / "repo"
        repo.write_text("#!/bin/sh\nprintf 'common\\n'\n")
        repo.chmod(0o700)
        lock = root / "source.json"
        args = ["--root", str(root), "--repo", str(repo), "--lock", str(lock)]
        self.run_cmd("python3", str(SCRIPTS / "source_cache_lock.py"), "capture", *args)
        locked = json.loads(lock.read_text())
        self.commit(project, "modified")
        self.run_cmd("python3", str(SCRIPTS / "source_cache_lock.py"), "replay", *args)
        self.assertEqual(self.git(project, "rev-parse", "HEAD"), locked["common"])
        self.assertEqual((project / "file").read_text(), "one")
        lock.write_text(json.dumps({"../bad": locked["common"]}))
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_cmd("python3", str(SCRIPTS / "source_cache_lock.py"), "replay", *args)

if __name__ == "__main__":
    unittest.main()
