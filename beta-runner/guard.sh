#!/bin/bash
set -eu
if [[ "$GITHUB_REPOSITORY" == "$BETA_REPO" && "$GITHUB_ACTOR" == "$BETA_ACTOR" &&
      "$GITHUB_REF" == refs/heads/main &&
      "$GITHUB_WORKFLOW_REF" == "$BETA_REPO/.github/workflows/beta.yml@refs/heads/main" &&
      ( "$GITHUB_EVENT_NAME" == workflow_dispatch || "$GITHUB_EVENT_NAME" == workflow_run ) ]]; then
    exit 0
fi
echo "Release runner accepts only trusted main Beta runs." >&2
exit 1
