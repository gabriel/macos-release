#!/usr/bin/env python3
"""Poll trusted main pushes and run one app's existing publisher at a time."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import plistlib
import subprocess
import sys


def output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=120).strip()


def api(repo, path):
    return json.loads(output("gh", "api", f"repos/{repo}/{path}"))


def head(repo):
    sha = api(repo, "git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("invalid main SHA")
    return sha


def gate(app, sha):
    repo = app["repo"]
    data = api(repo, f"actions/runs?branch=main&event=push&head_sha={sha}&per_page=100")
    runs = data["workflow_runs"]
    if not runs or len(runs) != data["total_count"]:
        return "missing or incomplete push checks"
    paths = set()
    for run in runs:
        if (run["event"] != "push" or run["head_branch"] != "main" or run["head_sha"] != sha
                or run["actor"]["login"] != app["actor"] or run["triggering_actor"]["login"] != app["actor"]
                or run["repository"]["full_name"] != repo or not run["head_repository"]
                or run["head_repository"]["full_name"] != repo):
            return "untrusted run"
        if run["status"] != "completed" or run["conclusion"] != "success":
            return f'{run["path"]} {run["conclusion"] or run["status"]}'
        paths.add(run["path"])
    # A path-filtered project can have different applicable workflows per push.
    if not paths.intersection(app["workflows"]):
        return "no qualifying workflow"
    return "passed"


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def prepare(app, sha, previous):
    root = Path(app["checkout"])

    def git(*args):
        return output("git", *args, cwd=root)

    def clean():
        if (git("branch", "--show-current") != "main"
                or git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")):
            raise ValueError("expected a clean dedicated main checkout")

    url = f'https://github.com/{app["repo"]}.git'
    if (Path(git("rev-parse", "--show-toplevel")) != root.resolve()
            or git("remote", "get-url", "origin") != url
            or git("remote", "get-url", "--push", "--all", "origin") != url):
        raise ValueError("unexpected checkout or remote")
    clean()
    git("fetch", "--quiet", "origin", "refs/heads/main:refs/remotes/origin/main")
    if git("rev-parse", "origin/main") != sha:
        return "superseded"
    git("merge-base", "--is-ancestor", previous, sha)
    git("merge", "--ff-only", "--quiet", sha)
    clean()
    if git("rev-parse", "HEAD") != sha:
        raise ValueError("wrong local revision")
    if app.get("release_subject"):
        subjects = git("log", "--first-parent", "--format=%s", f"{previous}..{sha}").splitlines()
        if subjects and all(re.fullmatch(app["release_subject"], s) for s in subjects):
            return "release metadata"
    return "ready"


def publish(app, sha, folder, state):
    root = Path(app["checkout"])
    env = dict(os.environ, **app.get("env", {}))
    for directory in app.get("build_dirs", []):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or (path / ".active").is_symlink():
            raise ValueError("unexpected symlink in build storage")
        (path / ".active").touch()
    if app.get("mise"):
        subprocess.run(["mise", "install"], cwd=root, env=env, check=True, timeout=900)
    # Tool installation may take minutes. Re-check the exact revision and all
    # push runs immediately before handing credentials to the app.
    if gate(app, sha) != "passed" or head(app["repo"]) != sha:
        return "CI or main changed"
    if (output("git", "branch", "--show-current", cwd=root) != "main"
            or output("git", "rev-parse", "HEAD", cwd=root) != sha
            or output("git", "status", "--porcelain", "--untracked-files=all", cwd=root)):
        raise ValueError("checkout changed during setup")
    log = folder / f"{sha}.log"
    with log.open("x") as stream:
        # Publication can succeed even if a later verification fails. Never
        # retry an interrupted or failed publisher without operator review.
        save(state, {"sha": sha, "result": "started"})
        print(f'{app["repo"]} {sha} make beta -> {log}', flush=True)
        result = subprocess.run(["make", "beta"], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT)
    outcome = "success" if result.returncode == 0 else f"failed ({result.returncode})"
    save(state, {"sha": sha, "result": outcome})
    return outcome


def poll(app, folder, check=False):
    repo = app["repo"]
    state = folder / "state.json"
    current = json.loads(state.read_text())
    sha = head(repo)
    if current["result"] not in ("baseline", "success", "release metadata"):
        return f'paused after {current["sha"]} {current["result"]}'
    if current["sha"] == sha and not check:
        return f'{sha[:12]} {current["result"]}'
    reason = gate(app, sha)
    if check or reason != "passed":
        return f"{sha[:12]} {reason}"
    # Require a second observation to allow sibling checks to register.
    candidate = folder / "candidate.json"
    if not candidate.exists() or json.loads(candidate.read_text()) != sha:
        save(candidate, sha)
        return f"{sha[:12]} awaiting confirmation"
    status = prepare(app, sha, current["sha"])
    if status == "release metadata":
        save(state, {"sha": sha, "result": status})
    elif status == "ready":
        status = publish(app, sha, folder, state)
    return f"{sha[:12]} {status}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--check", action="store_true", help="inspect live checks without publishing")
    args = parser.parse_args()
    os.umask(0o077)
    root = args.config.resolve().parent
    config = json.loads(args.config.read_text())
    failed = False
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.ismount(config["volume"]):
            sys.exit("build volume unavailable")
        if config.get("volume_uuid"):
            info = subprocess.check_output(["diskutil", "info", "-plist", config["volume"]], timeout=30)
            if plistlib.loads(info)["VolumeUUID"] != config["volume_uuid"]:
                sys.exit("wrong build volume")
        for app in config["apps"]:
            folder = root / app["repo"]
            try:
                result = poll(app, folder, args.check)
                failed |= "failed (" in result or result.startswith("paused")
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                result = f"error: {exc}"
                failed = True
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            print(stamp, app["repo"], result, flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
