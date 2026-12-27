"""Exercise the installed hook and launch agent using temporary fixtures."""

import json
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from runner_setup import configure, guard


class RunnerSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "runner"
        self.root.mkdir()
        self.hook = guard("team/notes", "maintainer", "mac.yml", "trunk")
        self.plist = self.home / "Library/LaunchAgents/example.plist"
        self.plist.parent.mkdir(parents=True)
        self.agent = {"UserName": "runner-ci", "WorkingDirectory": str(self.root), "SessionCreate": True,
                      "EnvironmentVariables": {"ACTIONS_RUNNER_SVC": "1"}, "Label": "example"}
        self.plist.write_bytes(plistlib.dumps(self.agent))
        (self.root / ".service").write_text(str(self.plist))
        (self.root / ".runner").write_text(json.dumps({"gitHubUrl": "https://github.com/team/notes"}), encoding="utf-8-sig")

    def install(self):
        configure(self.root, self.home, "team/notes", self.hook)

    @patch("runner_setup.subprocess.run")
    def test_agent_inherits_the_login_and_uses_its_own_caches(self, launch):
        launch.return_value.returncode = 1
        self.install()
        agent = plistlib.loads(self.plist.read_bytes())
        env = agent["EnvironmentVariables"]
        self.assertIs(agent["SessionCreate"], False)
        self.assertEqual(env["ACTIONS_RUNNER_SVC"], "1")
        for key in ("BUILDS_ROOT", "MISE_DATA_DIR", "MISE_CACHE_DIR"):
            path = Path(env[key])
            self.assertTrue(path.is_dir())
            self.assertTrue(path.is_relative_to(self.home / "Library/Caches/notes-ci"))
        hook = Path(env["ACTIONS_RUNNER_HOOK_JOB_STARTED"])
        self.assertEqual(hook.parent, self.root)
        self.assertEqual(hook.stat().st_mode & 0o777, 0o700)
        self.assertEqual(hook.read_bytes(), self.hook)
        self.assertEqual(launch.call_args.args[0][1], "bootstrap")
        launch.reset_mock()
        launch.return_value.returncode = 0
        self.install()
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0][1], "print")

    @patch("runner_setup.subprocess.run")
    def test_install_guard_without_moving_an_existing_build_tree(self, launch):
        launch.return_value.returncode = 1
        original = {"BUILDS_ROOT": "/Volumes/Builds", "MISE_DATA_DIR": "/Volumes/Tools"}
        self.agent["EnvironmentVariables"].update(original)
        self.plist.write_bytes(plistlib.dumps(self.agent))
        configure(self.root, self.home, "team/notes", self.hook, keep_storage=True)
        agent = plistlib.loads(self.plist.read_bytes())
        env = agent["EnvironmentVariables"]
        self.assertEqual(Path(env.pop("ACTIONS_RUNNER_HOOK_JOB_STARTED")).read_bytes(), self.hook)
        self.assertEqual(env, self.agent["EnvironmentVariables"])
        self.assertIs(agent["SessionCreate"], False)
        self.assertFalse((self.home / "Library/Caches/notes-ci").exists())

    @patch("runner_setup.subprocess.run")
    def test_existing_runner_must_match_before_changes(self, launch):
        with self.assertRaisesRegex(SystemExit, "different repository"):
            configure(self.root, self.home, "team/calendar", self.hook)
        self.agent["UserName"] = "desktop"
        self.plist.write_bytes(plistlib.dumps(self.agent))
        with self.assertRaisesRegex(SystemExit, "does not belong"):
            self.install()
        launch.assert_not_called()
        self.assertFalse((self.root / "runner-ci-guard.sh").exists())

    @patch("runner_setup.subprocess.run")
    def test_active_agent_cannot_be_reconfigured_in_place(self, launch):
        launch.return_value.returncode = 0
        with self.assertRaisesRegex(SystemExit, "Stop the idle agent"):
            self.install()
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), self.agent)

    def test_guard_checks_the_caller_even_when_the_workflow_changes(self):
        hook = self.root / "guard.sh"
        # Run the real shell conditions with a simulated account name.
        hook.write_bytes(self.hook.replace(b"/usr/bin/id -un", b"echo runner-ci"))
        event = self.root / "event.json"

        def allowed(kind="pull_request", ref="refs/pull/3/merge", actor="maintainer", repo="team/notes",
                    author="maintainer", head="team/notes", workflow="mac.yml"):
            event.write_text(json.dumps({"pull_request": {"user": {"login": author},
                                                           "head": {"repo": {"full_name": head}}}}))
            env = dict(GITHUB_EVENT_NAME=kind, GITHUB_EVENT_PATH=str(event), GITHUB_REF=ref, GITHUB_ACTOR=actor,
                       GITHUB_REPOSITORY=repo, GITHUB_WORKFLOW_REF=f"{repo}/.github/workflows/{workflow}@{ref}")
            return subprocess.run(["/bin/bash", hook], env=env, capture_output=True).returncode == 0

        self.assertTrue(allowed())
        self.assertTrue(allowed("push", "refs/heads/trunk"))
        self.assertTrue(allowed("workflow_dispatch", "refs/heads/feature"))
        for kwargs in (dict(actor="other"), dict(author="other"), dict(head="other/notes"),
                       dict(workflow="other.yml"), dict(repo="team/other"), dict(kind="pull_request_target"),
                       dict(kind="push", ref="refs/heads/feature"), dict(kind="workflow_dispatch", ref="refs/tags/v1")):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(allowed(**kwargs))
        hook.write_bytes(self.hook.replace(b"/usr/bin/id -un", b"echo desktop"))
        self.assertFalse(allowed())

    def test_guard_rejects_untrusted_configuration(self):
        for field in ("repo", "actor", "workflow", "branch"):
            options = dict(repo="org/repo", actor="maintainer", workflow="ci.yml", branch="main")
            options[field] = "$(echo unexpected)"
            with self.subTest(field=field), self.assertRaises(SystemExit):
                guard(**options)
