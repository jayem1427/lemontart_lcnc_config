#!/bin/bash
# Add the job logs to git before a push, so they go up with it.
#
# scripts/push.sh runs this, then pushes. It:
#   1. Moves any log whose name has a profane word in it (names come from the
#      G-code file name) to logs/.held_back/, which stays out of git. Nothing is
#      deleted: rename one and move it back to upload it.
#   2. gzips each finished signal CSV (one with a .summary.txt) from SINCE on
#      that has no .csv.gz yet. The raw CSV stays here, gitignored. Older runs
#      were left out on purpose; gzip one by hand to add it. Files over 90 MB
#      are listed and left out (GitHub refuses files over 100 MB).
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
PROFANE_B64='KF58W15hLXpdKShmdWNrW2Etel0qfHNoaXRbYS16XSp8Y29ja3M/fGRpY2tzP3xjdW50W2Etel0qfGJpdGNoW2Etel0qfGFzc2hvbGVbYS16XSp8bmlnZ1thLXpdKnxwaXNzW2Etel0qfHBvcm5bYS16XSp8d2Fua1thLXpdKnx0d2F0W2Etel0qfGJhc3RhcmRbYS16XSopKFteYS16XXwkKQ=='
PROFANE="$(base64 -d <<< "$PROFANE_B64")"

# 1. profane names: hold back (and untrack if they ever got in)
# FIX 2026-12-31: move, not rm: a false match used to destroy the only raw CSV.
HELD=logs/.held_back
GONE=()                 # tracked files moved away: their removal goes in the commit
while read -r f; do
    if basename "$f" | tr 'A-Z' 'a-z' | grep -Eq "$PROFANE"; then
        echo "sync_logs: holding back $f (moved to $HELD/)"
        if [ $DRY = 0 ]; then
            if git ls-files --error-unmatch -- "$f" >/dev/null 2>&1; then
                git rm -q --cached -- "$f"
                case "$f" in logs/signals/*|logs/probe/*) GONE+=("$f") ;; esac
            fi
            mkdir -p "$HELD/$(dirname "${f#logs/}")"
            mv --backup=numbered -- "$f" "$HELD/${f#logs/}"
        fi
    fi
done < <(find logs -path logs/.held_back -prune -o -type f -print)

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
FILES=()
for f in logs/signals/*.summary.txt logs/signals/*.csv.gz logs/probe/*.csv; do
    [ -f "$f" ] || continue
    if [ "$(stat -c %s -- "$f")" -gt $((90 * 1024 * 1024)) ]; then
        echo "sync_logs: NOT uploaded, over 90 MB: $f"
        continue
    fi
    FILES+=("$f")
done
if [ $DRY = 1 ]; then
    [ ${#FILES[@]} -eq 0 ] || git add -f -n -- "${FILES[@]}"
    exit 0
fi
[ ${#FILES[@]} -eq 0 ] || git add -f -- "${FILES[@]}"
# FIX 2026-12-31: look at (and commit) only these files: something else staged under
# logs/ used to make the commit fail, and push.sh with it.
ALL=("${FILES[@]}" "${GONE[@]}")
[ ${#ALL[@]} -gt 0 ] || exit 0
# FIX 2026-12-31: -z, or git quotes a non-ASCII name and the commit finds nothing.
mapfile -d '' CHANGED < <(git diff --cached --name-only --no-renames -z -- "${ALL[@]}")
if [ ${#CHANGED[@]} -gt 0 ]; then
    git commit -q -m "Logs: upload $(date '+%Y-%m-%d %H:%M')" -- "${CHANGED[@]}" || exit 1
    echo "sync_logs: committed"
fi
