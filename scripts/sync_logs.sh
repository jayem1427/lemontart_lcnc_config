#!/bin/bash
# Add the job logs to git before a push, so they go up with it.
#
# scripts/push.sh runs this, then pushes. It:
#   1. Deletes any log whose name has a profane word in it (names come from
#      the G-code file name). Those never reach git.
#   2. gzips each finished signal CSV (one with a .summary.txt) from SINCE on
#      that has no .csv.gz yet. The raw CSV stays here, gitignored. Older runs
#      were left out on purpose; gzip one by hand to add it.
#   3. Commits only those log files (summaries, .csv.gz, logs/probe/*.csv),
#      nothing else in the working tree. It does not push.
# By hand: scripts/sync_logs.sh [--dry-run]. Docs: docs/SIGNAL_LOGGING.md
# REVERT: LOG SYNC

set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO" || exit 1
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1
SINCE=20261227          # first run date (file name prefix) that gets gzipped

# Whole-word regex of the words, base64 so the list itself isn't readable on
# GitHub. See it: base64 -d <<< "$PROFANE_B64". Edit: decode, change, re-encode
# with base64 -w0.
PROFANE_B64='KF58W15hLXpdKShmdWNrW2Etel0qfHNoaXRbYS16XSp8Y3VtfGNvY2tzP3xkaWNrcz98Y3VudFthLXpdKnxiaXRjaFthLXpdKnxhc3N8YXNzZXN8YXNzaG9sZVthLXpdKnxiYWxsc3xzdWNrW2Etel0qfG5pZ2dbYS16XSp8cGlzc1thLXpdKnxwb3JuW2Etel0qfHRpdHM/fHdhbmtbYS16XSp8dHdhdFthLXpdKnxiYXN0YXJkW2Etel0qKShbXmEtel18JCk='
PROFANE="$(base64 -d <<< "$PROFANE_B64")"

# 1. profane names: delete (and untrack if they ever got in)
find logs -type f | while read -r f; do
    if basename "$f" | tr 'A-Z' 'a-z' | grep -Eq "$PROFANE"; then
        echo "sync_logs: deleting $f"
        if [ $DRY = 0 ]; then
            git rm -q --cached --ignore-unmatch -- "$f"
            rm -f -- "$f"
        fi
    fi
done

# 2. gzip finished signal CSVs (low priority: the mill may be cutting)
for s in logs/signals/*.summary.txt; do
    [ -e "$s" ] || continue
    c="${s%.summary.txt}.csv"
    d="$(basename "$s")"; d="${d:0:8}"
    [[ "$d" =~ ^[0-9]{8}$ ]] && [ "$d" -ge "$SINCE" ] || continue
    [ -f "$c" ] && [ ! -f "$c.gz" ] || continue
    echo "sync_logs: gzip $c"
    [ $DRY = 0 ] && nice -n 19 ionice -c3 gzip -k -6 -- "$c"
done

# 3. commit just the log files
mapfile -t FILES < <(ls logs/signals/*.summary.txt logs/signals/*.csv.gz logs/probe/*.csv 2>/dev/null)
[ ${#FILES[@]} -gt 0 ] || exit 0
if [ $DRY = 1 ]; then
    git add -f -n -- "${FILES[@]}"
    exit 0
fi
git add -f -- "${FILES[@]}"
if ! git diff --cached --quiet -- logs; then
    git commit -q -m "Logs: upload $(date '+%Y-%m-%d %H:%M')" -- logs/signals logs/probe || exit 1
    echo "sync_logs: committed"
fi
