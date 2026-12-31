"""Publish the prepared DMG to GitHub, preserving immutable assets on retry."""

from project import sha256
import json
import re
import subprocess
import sys
import time


VERSION_PATTERN = r"[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[1-9][0-9]*)?"


class GitHubUnavailable(RuntimeError):
    """GitHub was unreachable, possibly after applying a write."""

    prepared = None


def retry_github(action, *args):
    for delay in (1, 2, 4):
        try:
            return action(*args)
        except GitHubUnavailable as error:
            print(f"{error}\nRetrying in {delay}s.", file=sys.stderr)
            time.sleep(delay)
    return action(*args)


def remote_ref(ref):
    result = retry_github(command, "git", "ls-remote", "origin", ref)
    return result.split()[0] if result.strip() else ""


def command(*args, missing=None):
    operation = " ".join(args[:2])
    # Uploads can be much larger than the small source metadata downloads.
    timeout = 1800 if args[:3] == ("gh", "release", "upload") else 120
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitHubUnavailable(f"{operation} timed out") from None
    if not result.returncode:
        return result.stdout
    message = result.stderr.strip()
    if missing and re.search(missing, message):
        return None
    # Signed GitHub asset URLs include temporary credentials.
    message = re.sub(r"https?://[^\s\"']+\?[^\s\"']+", "[URL]", message)
    if re.search(r"\bHTTP (?:408|500|502|503|504)\b|timed? out|timeout|deadline exceeded|"
                 r"connection reset by peer|could not resolve host|temporary failure in name resolution",
                 message, re.I):
        raise GitHubUnavailable(f"{operation} failed: {message}")
    raise RuntimeError(f"{operation} failed: {message or result.returncode}")


def gh(*args, missing=None):
    return command("gh", *args, missing=missing)


def api(repo, path):
    data = gh("api", f"repos/{repo}/{path}".rstrip("/"), missing=r"\(HTTP 404\)")
    return json.loads(data) if data is not None else None


def check_access(repo):
    repository = api(repo, "")
    if not repository or not repository.get("permissions", {}).get("push"):
        raise RuntimeError(f"GitHub publication requires write access to {repo}; run gh auth login.")


def find_release(repo, tag):
    data = gh("release", "view", tag, "--repo", repo,
              "--json", "isDraft,isPrerelease,targetCommitish,assets", missing=r"^release not found$")
    return json.loads(data) if data is not None else None


def publish(project, channel, version, commit, files, notes):
    repo = project.repo
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Release source metadata needs a full Git commit SHA.")
    tag = f"v{version}"
    # Missing Git refs return 404. Looking up a missing tag as a commit returns 422.
    tagged = api(repo, f"git/ref/tags/{tag}")
    if tagged:
        resolved = api(repo, f"commits/tags/{tag}")
        if not resolved:
            raise ValueError(f"Could not resolve GitHub tag {tag} to a commit.")
        if resolved["sha"] != commit:
            raise ValueError(f"GitHub tag {tag} points to a different source commit.")
    release = find_release(repo, tag)
    if release and release["isDraft"] and not tagged and release["targetCommitish"] != commit:
        raise ValueError(f"GitHub draft {tag} targets a different source commit.")
    existing = {asset["name"]: asset for asset in release["assets"]} if release else {}
    for file in files:
        if file.name in existing:
            expected = "sha256:" + sha256(file)
            if existing[file.name].get("digest") != expected:
                raise ValueError(f"GitHub asset {file.name} differs from the prepared artifact; refusing to overwrite it.")
    if not release:
        gh("release", "create", tag, "--repo", repo, "--draft", "--target", commit,
           "--title", f"{project.name} {version}", "--notes-file", str(notes),
           f"--prerelease={'true' if channel == 'beta' else 'false'}")
    missing = [str(file) for file in files if file.name not in existing]
    if missing:
        gh("release", "upload", tag, *missing, "--repo", repo)
    verified = find_release(repo, tag)
    if not verified:
        raise ValueError(f"Could not find GitHub release {tag} after upload; retry publication.")
    uploaded = {asset['name']: asset for asset in verified['assets']}
    for file in files:
        if uploaded.get(file.name, {}).get('digest') != 'sha256:' + sha256(file):
            raise ValueError(f"GitHub upload verification failed for {file.name}; retry publication.")
    if not verified["isDraft"] and channel == "beta" and not verified["isPrerelease"] and "-" in version:
        raise ValueError(f"GitHub {tag} is already marked stable.")
    # Only a draft or a Beta being promoted still needs an edit.
    if not verified["isDraft"] and (channel == "beta" or not verified["isPrerelease"]):
        print(f"GitHub {tag} is already published; verified its assets.")
        return
    gh("release", "edit", tag, "--repo", repo, "--draft=false",
       f"--prerelease={'true' if channel == 'beta' else 'false'}",
       f"--latest={'false' if channel == 'beta' else 'true'}")
    print(f"Published GitHub {channel}: https://github.com/{repo}/releases/tag/{tag}")


def inventory(project):
    repo = project.repo
    pages = json.loads(retry_github(gh, "api", "--paginate", "--slurp",
                                    f"repos/{repo}/releases?per_page=100"))
    records = []
    for page in pages:
        for release in page:
            tag = release['tag_name']
            if not re.fullmatch(f'v{VERSION_PATTERN}', tag):
                continue
            filename = f"{project.name}-{tag[1:]}.source.json"
            if not any(asset['name'] == filename for asset in release['assets']):
                raise ValueError(f"GitHub {tag} has no {filename}; finish or reconcile that release before building another Beta.")
            source = json.loads(retry_github(gh, 'release', 'download', tag, '--repo', repo,
                                             '--pattern', filename, '--output', '-'))
            if source['version'] != tag[1:]:
                raise ValueError(f"GitHub {tag} source metadata has a different version.")
            records.append(source)
    return records
