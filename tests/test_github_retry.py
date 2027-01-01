import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import github_release as github
from support import SAMPLE


@patch("github_release.time.sleep")
class GitHubRetryTests(unittest.TestCase):
    def test_metadata_timeout_retries_only_the_failed_read(self, sleep):
        pages = '[[{"tag_name":"v1.0.0","assets":[{"name":"Example-1.0.0.source.json"}]}]]'
        ok = subprocess.CompletedProcess([], 0, '{"version":"1.0.0"}')
        with patch("subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, pages),
            subprocess.CompletedProcess([], 1, "", "Get https://example.org/a?sig=secret: TLS handshake timeout"),
            subprocess.TimeoutExpired("gh", 120), ok,
        ]) as run, patch("builtins.print") as log:
            self.assertEqual(github.inventory(SAMPLE), [{"version": "1.0.0"}])
        self.assertEqual(run.call_count, 4)
        self.assertEqual(sleep.call_count, 2)
        self.assertNotIn("secret", str(log.call_args_list))

    def test_non_transient_failure_is_not_retried(self, sleep):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "HTTP 403")):
            with self.assertRaisesRegex(RuntimeError, "403"):
                github.retry_github(github.gh, "api", "repos/org/example")
        sleep.assert_not_called()

    def test_lost_upload_response_reconciles_before_writing(self, sleep):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "beta.dmg"
            image.write_bytes(b"verified")
            commit = "a" * 40
            draft = dict(isDraft=True, targetCommitish=commit, assets=[])
            uploaded = dict(draft, assets=[dict(name=image.name, digest="sha256:" + github.sha256(image))])
            with patch.object(github, "api", return_value=None), \
                    patch.object(github, "find_release", side_effect=[draft, uploaded, uploaded]), \
                    patch.object(github, "gh", side_effect=[github.GitHubUnavailable("timeout"), ""]) as gh:
                github.retry_github(github.publish, SAMPLE, "beta", "1.0.0-beta.1", commit, [image], image)
            self.assertEqual([c.args[1] for c in gh.call_args_list], ["upload", "edit"])
