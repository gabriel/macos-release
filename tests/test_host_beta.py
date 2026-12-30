import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import host_beta as beta


class HostBeta(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "app"
        self.root.mkdir()
        self.app = dict(repo="owner/app", actor="owner", checkout=str(self.root),
                        workflows=[".github/workflows/check.yml"],
                        build_dirs=[str(self.folder / "build")])
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.git("remote", "add", "origin", "https://github.com/owner/app.git")
        (self.root / "Makefile").write_text("beta:\n\t@echo beta >> ../calls\n\t@test ! -e ../fail\n")
        self.git("add", "Makefile")
        self.previous = self.commit("existing")
        self.state = self.folder / "state.json"
        beta.save(self.state, {"sha": self.previous, "result": "baseline"})
        self.sha = self.commit("change")
        self.run_data = dict(event="push", head_sha=self.sha, head_branch="main",
                             actor={"login": "owner"}, triggering_actor={"login": "owner"},
                             status="completed", conclusion="success",
                             repository={"full_name": "owner/app"}, head_repository={"full_name": "owner/app"},
                             path=self.app["workflows"][0])
        self.data = dict(total_count=1, workflow_runs=[self.run_data])
        self.calls = self.folder / "calls"
        self.head = self.start(patch.object(beta, "head", return_value=self.sha))
        self.start(patch.object(beta, "api", return_value=self.data))
        original = beta.output

        def local(*cmd, **kwargs):
            if cmd[:2] == ("git", "fetch"):
                self.git("update-ref", "refs/remotes/origin/main", self.sha)
                return ""
            return original(*cmd, **kwargs)
        self.start(patch.object(beta, "output", side_effect=local))

    def start(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self, message):
        self.git("commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def poll(self):
        return beta.poll(self.app, self.folder)

    def test_gate_requires_trusted_successful_main_push(self):
        self.assertEqual(beta.gate(self.app, self.sha), "passed")
        for key, value in (("event", "pull_request"), ("head_sha", self.previous),
                           ("head_branch", "feature"), ("actor", {"login": "other"}),
                           ("triggering_actor", {"login": "other"}), ("head_repository", None),
                           ("repository", {"full_name": "other/app"}), ("path", "elsewhere.yml"),
                           ("status", "queued"), ("conclusion", "cancelled")):
            with self.subTest(key=key), patch.dict(self.run_data, {key: value}):
                self.assertNotEqual(beta.gate(self.app, self.sha), "passed")
        self.data["total_count"] = 2
        self.assertNotEqual(beta.gate(self.app, self.sha), "passed")
        self.data["workflow_runs"].append(dict(self.run_data, conclusion="failure"))
        self.assertNotEqual(beta.gate(self.app, self.sha), "passed")
        self.data.update(total_count=0, workflow_runs=[])
        self.assertNotEqual(beta.gate(self.app, self.sha), "passed")

    def test_future_changes_only_and_exactly_once(self):
        self.head.return_value = self.previous
        self.assertIn("baseline", self.poll())
        self.head.return_value = self.sha
        self.git("reset", "--hard", self.previous)
        self.assertIn("passed", beta.poll(self.app, self.folder, check=True))
        self.assertIn("awaiting", self.poll())
        self.assertFalse(self.calls.exists())
        self.assertIn("success", self.poll())
        self.assertEqual(self.git("rev-parse", "HEAD"), self.sha)
        self.assertTrue((self.folder / "build/.active").exists())
        self.poll()
        self.assertEqual(self.calls.read_text(), "beta\n")

    def test_stale_tip_or_late_failure(self):
        self.poll()
        self.head.side_effect = [self.sha, "b" * 40]
        self.assertIn("changed", self.poll())
        self.head.side_effect = None
        with patch.object(beta, "gate", side_effect=["passed", "failure"]):
            self.assertIn("changed", self.poll())
        self.assertFalse(self.calls.exists())

    def test_dirty_or_wrong_remote_blocks_checkout(self):
        self.poll()
        dirty = self.root / "untracked"
        dirty.touch()
        with self.assertRaisesRegex(ValueError, "clean"):
            self.poll()
        dirty.unlink()
        self.git("remote", "set-url", "--push", "origin", "https://github.com/other/app.git")
        with self.assertRaisesRegex(ValueError, "remote"):
            self.poll()
        self.assertFalse(self.calls.exists())

    def test_only_release_commits_are_skipped(self):
        self.app["release_subject"] = "change"
        self.poll()
        self.assertIn("release metadata", self.poll())
        self.assertFalse(self.calls.exists())
        self.assertEqual(json.loads(self.state.read_text())["sha"], self.sha)
        self.commit("new feature")
        self.sha = self.commit("change")
        self.run_data["head_sha"] = self.head.return_value = self.sha
        self.poll()
        self.assertIn("success", self.poll())

    def test_partial_publication_pauses_only_this_app(self):
        self.poll()
        (self.folder / "fail").touch()
        self.assertIn("failed", self.poll())
        self.assertEqual(self.calls.read_text(), "beta\n")
        self.head.return_value = "c" * 40
        self.assertIn("paused", self.poll())
        beta.save(self.state, {"sha": self.sha, "result": "started"})
        self.assertIn("paused", self.poll())
