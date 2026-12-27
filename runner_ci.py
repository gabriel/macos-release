"""Follow an app checkout's pushed commit through its Mac mini GUI tests."""

import json
import os
import re
import subprocess
import time
from urllib.parse import quote

from project import output, require, run


def add_commands(commands):
    test = commands.add_parser("test", help="Run the pushed commit on the Mac mini via GitHub Actions")
    test.add_argument("--workflow", default="ci.yml", help="Caller workflow filename")
    test.add_argument("--branch", default="main", help="Branch to check for a detached HEAD")
    test.add_argument("--label", help="Repository-specific runner label (default: <repo>-isolated-account)")
    test.add_argument("--step", default="Run macOS app tests", help="Required successful GUI step")


def api(repo, path, *args):
    command = ("gh", "api", f"repos/{repo}/{path}", *args)
    # Never replay a dispatch. Only reads with an explicit retry time can wait.
    if args and args[:2] != ("-X", "GET"):
        return json.loads(output(*command))
    try:
        response = output(*command, "--include")
    except subprocess.CalledProcessError as error:
        headers = (error.output or "").partition("\n\n")[0]
        if not re.match(r"HTTP/\S+ (403|429)\b", headers):
            raise
        retry = re.search(r"(?im)^retry-after: (\d+)$", headers)
        reset = re.search(r"(?im)^x-ratelimit-reset: (\d+)$", headers)
        if retry:
            delay = int(retry[1])
        elif reset and re.search(r"(?im)^x-ratelimit-remaining: 0$", headers):
            delay = max(1, int(reset[1]) - int(time.time()) + 1)
        else:
            raise
        print(f"GitHub rate limit reached. Retrying the read in {delay}s.", flush=True)
        time.sleep(delay)
        response = output(*command, "--include")
    return json.loads(response.partition("\n\n")[2])


def watch(repo, run_id):
    # Each refresh asks for the run and its jobs. Multiple apps can be queued
    # for the same graphical login for several minutes.
    command = ("gh", "run", "watch", run_id, "--repo", repo, "--compact", "--interval", "60", "--exit-status")
    try:
        run(*command)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        # gh exits 1 for a failed workflow and for an interrupted API read.
        # Recheck the same run before resuming. Never queue another run here.
        item = api(repo, f"actions/runs/{run_id}")
        if item["status"] != "completed":
            run(*command)
        elif item["conclusion"] != "success":
            raise


def find_or_dispatch(repo, workflow, branch, head):
    path = f"actions/workflows/{workflow}"
    # A queued run can appear in the workflow feed before GitHub's branch
    # and head_sha filters find it. Match the recent jobs locally first.
    recent = api(repo, f"{path}/runs?per_page=30")

    def active(items):
        return next((item for item in items
                     if item["status"] != "completed"
                     and item["event"] in {"pull_request", "push", "workflow_dispatch"}
                     and (item["head_repository"] or {}).get("full_name") == repo
                     and item["head_branch"] == branch and item["head_sha"] == head), None)

    match = active(recent["workflow_runs"])
    if not match and len(recent["workflow_runs"]) == 30:
        # A long-running job may have fallen off the first page.
        older = api(repo, f"{path}/runs", "-X", "GET", "-f", f"branch={branch}", "-f", f"head_sha={head}")
        match = active(older["workflow_runs"])
    if match:
        return match

    dispatch = api(repo, f"{path}/dispatches", "-H", "X-GitHub-Api-Version: 2026-03-10", "-f", f"ref={branch}")
    return api(repo, f"actions/runs/{dispatch['workflow_run_id']}")


def test(repo, args):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "Set repo to OWNER/REPOSITORY in release.toml.")
    require(re.fullmatch(r"[\w.-]+\.ya?ml", args.workflow, re.ASCII), "Use a workflow filename.")
    require(os.getenv("GITHUB_ACTIONS") != "true", "The remote test command cannot dispatch CI recursively.")
    require(not output("git", "status", "--porcelain", "--untracked-files=normal"),
            "Commit and push your changes first. The Mac mini only tests pushed commits.")

    head = output("git", "rev-parse", "HEAD")
    branch = output("git", "branch", "--show-current") or args.branch
    refs = api(repo, f"git/matching-refs/heads/{quote(branch)}")
    require(any(ref["ref"] == f"refs/heads/{branch}" and ref["object"]["sha"] == head for ref in refs),
            f"Push HEAD first. {repo}:{branch} does not point to {head}.")

    item = find_or_dispatch(repo, args.workflow, branch, head)
    print(f"Mac mini CI for {repo} {branch} ({head[:12]}) at {item['html_url']}", flush=True)
    require(item["head_sha"] == head and item["head_branch"] == branch
            and (item["head_repository"] or {}).get("full_name") == repo,
            "The branch moved before CI started. Check the pushed commit and try again.")

    run_id = str(item["id"])
    watch(repo, run_id)
    # A green workflow can still mean a hosted build or a skipped GUI test.
    label = args.label or f"{repo.split('/')[1]}-isolated-account"
    required = {"self-hosted", "runner-ci", label.lower()}
    jobs = api(repo, f"actions/runs/{run_id}/jobs?per_page=100")["jobs"]
    require(any(job["conclusion"] == "success" and required.issubset(s.lower() for s in job["labels"])
                and any(step["name"] == args.step and step["conclusion"] == "success" for step in job["steps"])
                for job in jobs), f"CI did not complete '{args.step}' under runner-ci with label {label}.")
