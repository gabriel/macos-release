"""Exercise the Mac mini lock with real processes under a temporary home."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SESSION = Path(__file__).resolve().parents[1] / "runner-ci/bin/runner-ci-session"


class RunnerSessionTests(unittest.TestCase):
    def test_waits_for_an_existing_app_and_releases_after_failure(self):
        with tempfile.TemporaryDirectory(prefix="runner home ") as home:
            cache = Path(home) / "Library/Caches"
            cache.mkdir(parents=True)
            lock = cache / "runner-mac-mini-session.lock"
            marker = Path(home) / "entered"
            env = dict(os.environ, HOME=home)
            # Older app jobs call lockf directly. Wait for one to own the lock.
            with subprocess.Popen(["/usr/bin/lockf", "-k", lock, "/bin/sh", "-c",
                                   "echo locked; read -r release"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as owner:
                self.assertEqual(owner.stdout.readline(), "locked\n")
                inode = lock.stat().st_ino
                with subprocess.Popen([SESSION, "/bin/sh", "-c", 'touch "$1"; exit 17', "job", marker],
                                      env=env) as contender:
                    try:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            contender.wait(timeout=0.3)
                        self.assertFalse(marker.exists())
                    finally:
                        owner.communicate("release\n", timeout=10)
                    self.assertEqual(contender.wait(timeout=10), 17)
            self.assertTrue(marker.exists())
            subprocess.run([SESSION, "/usr/bin/true"], env=env, check=True, timeout=10)
            self.assertEqual(lock.stat().st_ino, inode)

    def test_requires_a_command(self):
        result = subprocess.run([SESSION], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)
