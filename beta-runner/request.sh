#!/bin/bash
set -eu
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]]
ticket="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
echo "Queued for the Mac signing host."
: > "$BETA_INBOX/$ticket"
last=""
while true; do
    if [[ -f "$BETA_RESULTS/$ticket" ]]; then
        message="$(cat "$BETA_RESULTS/$ticket")"
        if [[ "$message" != "$last" ]]; then
            echo "$message"
            last="$message"
        fi
        case "$message" in
            OK*) exit 0 ;;
            ERROR*) exit 1 ;;
        esac
    fi
    sleep 5
done
