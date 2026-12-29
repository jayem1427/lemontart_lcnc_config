#!/bin/bash
# Push the current branch with the latest job logs: scripts/sync_logs.sh
# commits any new logs first, then git push. Use this instead of a bare
# "git push" (extra arguments go to git push).
set -e
cd "$(dirname "$0")/.."
scripts/sync_logs.sh
git push origin "$(git rev-parse --abbrev-ref HEAD)" "$@"
