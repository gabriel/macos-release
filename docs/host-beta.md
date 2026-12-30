# Publish betas from the Mac host

Run `host_beta.py` on the signing Mac, outside the Tart guest. It polls GitHub
Actions with the host's GitHub CLI. It accepts only a push to the current
`main` SHA from the configured repository and trusted actor. The account that
requests a rerun must also match. At least one listed workflow must run,
and every push workflow on that SHA must succeed. A change with no matching
checks waits. PRs, manual runs, and runs for an older SHA cannot qualify.

Only enable this for repositories whose reviewed main branch, dependencies
and build scripts you trust with the release account. The command executes
the app's own `make beta`, including signing, notarization and publication.
It never checks out PR heads or downloads CI artifacts. Keep signing keys,
GitHub and deployment credentials on the host. Use a fixed, reviewed copy of
this script, independent of the app checkouts.

## Configure the release account

Create an owner-only directory outside all checkouts. Install the executable
`Tart CI Beta Publisher` and `host_beta.py` together there. Put a private
`config.json` in it, for example

```json
{
  "volume": "/Volumes/Builds",
  "apps": [{
    "repo": "example/notes",
    "actor": "example",
    "workflows": [".github/workflows/ci.yml"],
    "checkout": "/Users/release/sources/notes",
    "mise": true,
    "build_dirs": ["/Volumes/Builds/Machine/Notes/worktrees/checkout-id"]
  }]
}
```

Use an absolute mount point and optionally set `volume_uuid` from
`diskutil info -plist` to identify the intended disk. For each app use a
dedicated clean HTTPS clone with the exact origin
`https://github.com/OWNER/REPO.git` on local branch `main`. Provision its
tools, trust its reviewed mise config, check release credentials and confirm
that unattended Git, GitHub CLI and any deployment commands work. Set
`build_dirs` to the app's actual worktree directories for activity markers.
Use optional `env` for per-app paths only. Keep credentials out of the config.
For an app that pushes version bumps back to main, `release_subject` accepts
a Python regular expression. A range is skipped only if every first-parent
subject since the previous handled revision fully matches it.

Initialize each app once, while the scheduler is off, with the current main
SHA as the baseline. This prevents publishing old commits on installation.

```sh
cd "$PRIVATE_DIRECTORY"
umask 077
repo=example/notes
mkdir -p "$repo"
sha=$(gh api "repos/$repo/git/ref/heads/main" --jq .object.sha) &&
  (set -C && printf '{"sha":"%s","result":"baseline"}\n' "$sha" > "$repo/state.json")
"./Tart CI Beta Publisher" --check
```

Set the user LaunchAgent's `ProgramArguments` to a single entry, the absolute
path to `Tart CI Beta Publisher`. This gives the login item a recognizable
name. The script runs Python internally and locates the worker and config
beside itself. Set `StartInterval` to 60 and configure the correct
`PATH`, `BUILDS_ROOT` and Xcode selection, and private stdout and stderr logs.
The account must stay logged in. Each invocation exits after one pass.
The worker holds a single lock and runs publishers sequentially. It waits
for a second successful observation before fast-forwarding, then rechecks
CI and the main tip immediately before starting. A newer push supersedes
waiting work. Started publishers finish normally.

## Recovery

Inspect the scheduler output, `OWNER/REPO/state.json` and
`OWNER/REPO/SHA.log`. Missing state blocks publication. Unavailable APIs,
dirty clones, setup errors and failed CI are checked again on the next poll.
A failed or interrupted publisher pauses that app because it could already
have uploaded a release or reserved a version.

Stop scheduling while idle. Inspect the channel, tags, local artifacts and
logs. Finish a partial release with the app's own recovery commands. After
verifying publication, mark that SHA as `success` in its state file. For a
confirmed safe retry, archive the attempt log and restore the previous
handled SHA with result `baseline`. Check the live tip before resuming.
Never delete a release checkout to clear a failure.
