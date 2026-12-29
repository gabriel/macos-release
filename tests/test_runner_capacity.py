"""Verify the installed helper with real lock owners and disposable cache entries."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import runner_capacity as capacity


class RunnerCapacityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def test_slot_follows_worker_lifetime_and_allows_reclaimed_pid(self):
        slot = self.home / "slot"
        with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE) as owner:
            identity = (owner.pid, capacity.process(owner.pid)[1])
            capacity.reserve(slot, identity)
            capacity.reserve(slot, identity)
            command = """
import os, sys
from pathlib import Path
from runner_capacity import process, reserve
reserve(Path(sys.argv[1]), (os.getpid(), process(os.getpid())[1]))
"""
            with subprocess.Popen([sys.executable, "-B", "-c", command, slot],
                                  cwd=Path(capacity.__file__).parent) as other:
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        other.wait(timeout=0.5)
                finally:
                    owner.communicate(timeout=5)
                self.assertEqual(other.wait(timeout=8), 0)
                self.assertEqual(int(slot.read_text().split()[0]), other.pid)
        # A recycled PID with a different start time must not hold the slot.
        slot.write_text(f"{os.getpid()} obsolete\n")
        capacity.reserve(slot, (os.getpid(), capacity.process(os.getpid())[1]))

    def test_pool_reuses_any_vacancy_without_waiting_for_another_live_worker(self):
        slot = self.home / "pool"
        with contextlib.ExitStack() as stack:
            workers = [stack.enter_context(subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE))
                       for _ in range(3)]
            identities = [(p.pid, capacity.process(p.pid)[1]) for p in workers]
            for identity in identities:
                capacity.reserve(slot, identity, slots=3)
            workers[1].communicate(timeout=5)
            capacity.reserve(slot, (os.getpid(), capacity.process(os.getpid())[1]), slots=3)
            self.assertEqual({int(row.split()[0]) for row in slot.read_text().splitlines()},
                             {workers[0].pid, workers[2].pid, os.getpid()})

    def cache(self):
        cargo = self.home / "Cargo"
        self.crate = cargo / "debug/build/sample"
        self.crate.mkdir(parents=True)
        (cargo / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
        (self.home / "build.lock").touch()

    def unit(self, index, kind="lib-sample"):
        unit = self.crate / f"{index:016x}"
        fp = unit / "fingerprint"
        fp.mkdir(parents=True)
        (unit / "out").mkdir()
        for path in (fp / kind, fp / (kind + ".json"), unit / "out/lib.a"):
            path.write_text("data")
            os.utime(path, (1000 + index, 1000 + index))
        return unit

    def test_trim_only_superseded_complete_units_in_the_named_debug_cache(self):
        self.cache()
        rare = self.unit(1, "test-lib-sample")
        linked = self.unit(2)
        (linked / "out/link").symlink_to(self.home)
        incomplete = self.unit(3)
        (incomplete / "fingerprint/lib-sample").unlink()
        pinned = self.unit(4)
        (pinned / ".active").touch()
        entries = [self.unit(i) for i in range(5, 31)]
        entries[0].touch()
        (entries[1] / "out/lib.a").touch()
        with contextlib.redirect_stdout(io.StringIO()) as report:
            capacity.trim(self.home, ["sample"], False)
            self.assertIn(str(entries[0]), report.getvalue())
            self.assertTrue(entries[0].is_dir())
            capacity.trim(self.home, ["sample"], True)
        self.assertEqual(set(self.crate.iterdir()), {rare, linked, incomplete, pinned, entries[1], *entries[3:]})

    def test_respects_build_lock_and_rejects_paths_outside_cache(self):
        self.cache()
        entries = [self.unit(i) for i in range(25)]
        with subprocess.Popen(["/usr/bin/lockf", "-k", self.home / "build.lock", "/bin/sh",
                               "-c", "echo locked; read -r release"], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as lock:
            try:
                self.assertEqual(lock.stdout.readline(), "locked\n")
                capacity.trim(self.home, ["sample"], True)
                self.assertTrue(entries[0].exists())
            finally:
                lock.communicate("release\n", timeout=5)
        with self.assertRaises(SystemExit):
            capacity.trim(self.home, ["../sample"], True)
        link = self.home / "linked"
        link.symlink_to(self.home)
        with self.assertRaises(SystemExit):
            capacity.trim(link, ["sample"], True)
