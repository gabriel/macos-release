#!/usr/bin/env python3
"""Optional Mac mini job-start helpers. Run only after the repository guard."""

import argparse
from collections import Counter
import fcntl
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time


def process(pid):
    """Identify a live process without reading its arguments or environment."""
    result = subprocess.run(
        ["/bin/ps", "-p", str(pid), "-o", "ppid=,lstart=,comm="],
        capture_output=True, text=True, env={"LC_ALL": "C"},
    )
    if result.returncode == 1 and not result.stdout.strip():
        return None
    result.check_returncode()
    parent, *stamp, command = result.stdout.strip().split(maxsplit=6)
    return int(parent), " ".join(stamp), command


def worker():
    pid = os.getppid()
    while pid > 1:
        info = process(pid)
        if not info:
            break
        parent, started, command = info
        if Path(command).name == "Runner.Worker":
            return pid, started
        pid = parent
    raise SystemExit("Expected a GitHub Actions runner job-start hook.")


def reserve(path, owner, slots=1):
    # Only the short read/check/write needs a mutex. The worker outlives the
    # hook. A cancelled job frees its slot without needing a completion hook.
    deadline = time.monotonic() + 3600
    while True:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as slot:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink != 1:
                raise SystemExit("Expected a private runner slot file.")
            fcntl.flock(slot, fcntl.LOCK_EX)
            live = []
            for line in slot:
                pid, started = line.strip().split(" ", 1)
                current = process(int(pid))
                if current and current[1] == started:
                    live.append((int(pid), started))
            if owner in live:
                return
            if len(live) < slots:
                slot.seek(0)
                slot.truncate(0)
                for entry in [*live, owner]:
                    print(*entry, file=slot)
                return
        if time.monotonic() >= deadline:
            raise SystemExit("Timed out waiting for the additional Mac mini job slot.")
        time.sleep(2)


def measure(path):
    """Ignore touched parent dates. A link, special file or marker protects the unit."""
    newest = size = 0
    with os.scandir(path) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if entry.name.startswith("."):
                return None
            if stat.S_ISDIR(info.st_mode):
                child = measure(entry.path)
                if child is None:
                    return None
                stamp, allocated = child
            elif stat.S_ISREG(info.st_mode):
                stamp, allocated = info.st_mtime_ns, info.st_blocks * 512
            else:
                return None
            newest = max(newest, stamp)
            size += allocated
    return newest, size


def candidates(crate):
    # Only recognize the per-unit Cargo layout with a finished fingerprint.
    units = []
    for unit in crate.iterdir():
        if not re.fullmatch("[0-9a-f]{16}", unit.name) or unit.is_symlink() or not unit.is_dir():
            continue
        if not {p.name for p in unit.iterdir()} <= {"fingerprint", "out", "run"}:
            continue
        record = measure(unit)
        if not record or not (unit / "out").is_dir():
            continue
        fingerprints = list((unit / "fingerprint").glob("*.json"))
        if len(fingerprints) == 1 and fingerprints[0].with_suffix("").is_file():
            units.append((*record, unit, fingerprints[0].stem))
    # Retain a warm set across revisions and protect rare build/test variants.
    seen = Counter()
    stale = []
    for index, (stamp, size, unit, kind) in enumerate(sorted(units, reverse=True)):
        seen[kind] += 1
        if index >= 24 and seen[kind] > 3:
            stale.append((stamp, size, unit))
    return stale


def trim(worktree, crates, apply):
    if not worktree.is_absolute() or worktree.resolve() != worktree:
        raise SystemExit("Supply an absolute, physical worktree build directory.")
    cargo = worktree / "Cargo"
    tag = cargo / "CACHEDIR.TAG"
    if not tag.exists():
        return
    if tag.resolve() != tag or not tag.read_bytes().startswith(b"Signature: 8a477f597d28d172789f06886806bc55"):
        raise SystemExit("Unrecognized Cargo cache.")
    lock = worktree / "build.lock"
    if lock.is_symlink() or not lock.is_file():
        raise SystemExit("Expected the checkout's build.lock.")
    with lock.open("r") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Skipping busy checkout.")
            return
        stale = []
        for name in set(crates):
            if not re.fullmatch("[A-Za-z0-9_-]+", name):
                raise SystemExit("Invalid crate name.")
            crate = cargo / "debug" / "build" / name
            if crate.resolve() == crate and crate.is_dir():
                stale.extend(candidates(crate))
        for stamp, size, unit in sorted(stale):
            if apply:
                shutil.rmtree(unit)
            print("removed" if apply else "candidate", size, stamp, unit, sep="\t")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pool = commands.add_parser("reserve")
    pool.add_argument("--slots", type=int, default=1)
    prune = commands.add_parser("trim")
    prune.add_argument("worktree", type=Path)
    prune.add_argument("crates", nargs="+")
    prune.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.command == "reserve":
        if args.slots < 1:
            parser.error("Provide at least one slot.")
        reserve(Path.home() / "Library/Caches/runner-mac-mini-extra.slot", worker(), args.slots)
    else:
        trim(args.worktree, args.crates, args.apply)


if __name__ == "__main__":
    main()
