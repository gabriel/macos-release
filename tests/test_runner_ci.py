"""Check remote test selection and completion without contacting GitHub."""

import argparse
import unittest
from unittest.mock import patch

import runner_ci


class MacMiniTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"GITHUB_ACTIONS": "false"})
        env.start()
        self.addCleanup(env.stop)
        self.repo = "example/Sketch"
        parser = argparse.ArgumentParser()
        runner_ci.add_commands(parser.add_subparsers())
        self.args = parser.parse_args(["test"])
        self.output = self.mock("output")
        self.output.side_effect = ["", "abc", "fix/chat"]
        self.api = self.mock("api")
        self.watch = self.mock("run")
        self.refs = [{"ref": "refs/heads/fix/chat", "object": {"sha": "abc"}}]
        self.run_info = {"id": 42, "status": "in_progress", "event": "pull_request", "head_branch": "fix/chat",
                         "head_sha": "abc", "head_repository": {"full_name": self.repo}, "html_url": "CI"}
        self.job = {"labels": ["self-hosted", "runner-ci", "sketch-isolated-account"], "conclusion": "success",
                    "steps": [{"name": "Run macOS app tests", "conclusion": "success"}]}

    def mock(self, name):
        patcher = patch(f"runner_ci.{name}")
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_dirty_checkout_stays_local(self):
        self.output.side_effect = ["?? untracked.swift"]
        with self.assertRaisesRegex(SystemExit, "Commit and push"):
            runner_ci.test(self.repo, self.args)
        self.api.assert_not_called()

    def test_matching_branch_prefix_or_old_commit_is_insufficient(self):
        self.api.return_value = [{"ref": "refs/heads/fix/chat-more", "object": {"sha": "abc"}},
                                 {"ref": "refs/heads/fix/chat", "object": {"sha": "old"}}]
        with self.assertRaisesRegex(SystemExit, "Push HEAD"):
            runner_ci.test(self.repo, self.args)
        self.assertEqual(self.api.call_count, 1)

    def test_joins_active_pr_and_waits_for_its_tests(self):
        self.api.side_effect = [self.refs, {"workflow_runs": [self.run_info]}, {"jobs": [self.job]}]
        runner_ci.test(self.repo, self.args)
        self.assertEqual(self.watch.call_args.args[:4], ("gh", "run", "watch", "42"))
        self.assertIn("--exit-status", self.watch.call_args.args)
        self.assertIn(self.repo, self.watch.call_args.args)
        self.assertEqual(self.api.call_args.args[1], "actions/runs/42/jobs?per_page=100")

    def test_joins_queued_run_missing_from_filtered_results(self):
        queued = dict(self.run_info, status="queued")
        recent = [dict(queued, head_branch="other", id=43), dict(queued, head_sha="old", id=44),
                  dict(queued, event="pull_request_target", id=45), queued]

        def feed(repo, path, *args):
            if path.endswith("/dispatches"):
                self.fail("A queued job already covers this commit")
            return {"workflow_runs": [] if args else recent}

        self.api.side_effect = feed
        self.assertEqual(runner_ci.find_or_dispatch(self.repo, "ci.yml", "fix/chat", "abc"), queued)

    def test_finds_a_long_build_beyond_the_latest_runs(self):
        page = [dict(self.run_info, head_sha="other")] * 30
        self.api.side_effect = [{"workflow_runs": page}, {"workflow_runs": [self.run_info]}]
        self.assertEqual(runner_ci.find_or_dispatch(self.repo, "ci.yml", "fix/chat", "abc"), self.run_info)
        self.assertIn("branch=fix/chat", self.api.call_args.args)
        self.assertIn("head_sha=abc", self.api.call_args.args)

    def test_dispatches_instead_of_joining_a_fork_or_finished_run_and_detects_a_race(self):
        runs = [dict(self.run_info, head_repository={"full_name": "fork/Sketch"}),
                dict(self.run_info, status="completed")]
        self.api.side_effect = [self.refs, {"workflow_runs": runs}, {"workflow_run_id": 51},
                                dict(self.run_info, id=51, head_sha="changed")]
        with self.assertRaisesRegex(SystemExit, "branch moved"):
            runner_ci.test(self.repo, self.args)
        self.assertEqual(self.api.call_args_list[2].args[1], "actions/workflows/ci.yml/dispatches")
        self.assertEqual(self.api.call_args.args[1], "actions/runs/51")
        self.watch.assert_not_called()

    def test_hosted_build_and_skipped_steps_do_not_count(self):
        jobs = [dict(self.job, labels=["macos-26"]), dict(self.job, steps=[]),
                dict(self.job, labels=["self-hosted", "runner-ci", "other-isolated-account"]),
                dict(self.job, steps=[{"name": self.args.step, "conclusion": "skipped"}])]
        self.api.side_effect = [self.refs, {"workflow_runs": [self.run_info]}, {"jobs": jobs}]
        with self.assertRaisesRegex(SystemExit, "runner-ci"):
            runner_ci.test(self.repo, self.args)

    def test_custom_workflow_and_label_can_dispatch_a_detached_default_branch(self):
        self.output.side_effect = ["", "abc", ""]
        self.args.workflow = "public-ci.yml"
        self.args.label = "sketch-ci"
        self.args.step = "Exercise the app"
        self.args.branch = "trunk"
        self.job.update(labels=["runner-ci", "self-hosted", "sketch-ci"],
                        steps=[{"name": self.args.step, "conclusion": "success"}])
        self.api.side_effect = [[{"ref": "refs/heads/trunk", "object": {"sha": "abc"}}],
                                {"workflow_runs": []}, {"workflow_run_id": 50},
                                dict(self.run_info, id=50, head_branch="trunk"), {"jobs": [self.job]}]
        runner_ci.test(self.repo, self.args)
        self.assertEqual(self.api.call_args_list[2].args[1], "actions/workflows/public-ci.yml/dispatches")
        self.assertIn("ref=trunk", self.api.call_args_list[2].args)

    def test_ci_cannot_call_itself(self):
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}), self.assertRaisesRegex(SystemExit, "recursively"):
            runner_ci.test(self.repo, self.args)
        self.api.assert_not_called()
