"""Tell the private host what is safe to repeat. Never infer progress from a build log."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re

import github_release as github
from project import output, require


class Superseded(Exception):
    pass


def expected():
    return os.environ.get("MACOS_RELEASE_BETA_SHA")


def resume():
    value = os.environ.get("MACOS_RELEASE_BETA_RESUME")
    if not value:
        return None
    record = json.loads(value)
    require(expected() and record["commit"] == expected()
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-beta\.[1-9][0-9]*", record["version"])
            and type(record["build"]) is int and record["build"] > 0,
            "Invalid beta recovery record.")
    return record


def check_tip(commit, tip):
    if expected():
        require(commit == expected(), "Checkout changed during preparation.")
        if tip != commit and re.fullmatch("[0-9a-f]{40}", tip):
            raise Superseded
    require(tip == commit, "Release the merged origin/main commit.")


def check_rolling_tip():
    if expected() and not resume():
        require(not output("git", "status", "--porcelain"), "Checkout changed during preparation.")
        check_tip(output("git", "rev-parse", "HEAD"), github.remote_ref("refs/heads/main"))


@contextmanager
def publishing(commit, version, build):
    """After the first possible write, only the exact prepared release can be retried."""
    try:
        yield
    except github.GitHubUnavailable as error:
        error.prepared = dict(commit=commit, version=version, build=int(build))
        raise


@contextmanager
def hosted():
    path = Path(os.environ["MACOS_RELEASE_BETA_RESULT"])
    pending = resume()
    try:
        yield
    except Superseded:
        path.write_text(json.dumps({"result": "superseded"}))
        print("Superseded before publication. Keeping the reserved build.")
    except github.GitHubUnavailable as error:
        # An outage during recovery must not downgrade a partial write to a fresh build.
        path.write_text(json.dumps({"result": "retry", "prepared": error.prepared or pending}))
        raise
