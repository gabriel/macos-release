# Tart runner capacity and cache retention

## User requests

The Tart CI seems very slow and stuff is queued for long waits

"The [last Hancho run](https://github.com/gabriel/hancho/actions/runs/52616743625) waited **10m 35s** before the Mac job started, then ran for **3m 07s**. [Fritz](https://github.com/gabriel/fritz/actions/runs/52615587516) waited **12m 54s** and ran for **6m 26s**. The largest delay was waiting for a runner. I’d prioritize PRs over repeat builds of `main` and batch dependency updates to reduce reruns."

## Follow-up requests

Should we add more CPU and memory to the VM? Can we have the VM share CPU amd memory with system instead of partitioning and taking it?

Also "They’re still waiting behind earlier builds." Why is this... I think we need to fix the serial blocking.

Yes go ahead and bump to 8 CPUs and add the extra runners. Can we clean up the old build caches and keep them from growing so much?

## Delegated CI monitoring

Monitor the open PR for codex/tart-runner-capacity in gabriel/macos-release from ~/projects/macos-release-tart-ci until all checks on the latest head complete. Inspect failures, fix any caused by the changes, commit and push and monitor again. Report the check links and final head. Do not merge or touch the active VM or any other checkout. Follow AGENTS.md.

## Follow-up CI monitoring

Monitor the updated head of gabriel/macos-release #4 after the shared three-slot change. Fix any check failures caused by this change in ~/projects/macos-release-tart-ci, commit, push and monitor again. Report the head and check links. Leave the VM and other checkouts untouched. Do not merge.
