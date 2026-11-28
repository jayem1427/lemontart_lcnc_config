#!/usr/bin/env bash
# Remove Probe Basic tab folders that a git branch switch left behind.
#
# Probe Basic loads every folder in probe_basic/user_tabs/ and will not start
# if one has no <name>/<name>.py. Switching away from a branch that has an
# extra tab leaves exactly that: a folder holding only __pycache__ (git does
# not track it, so git does not remove it).
#
# A folder is deleted only when it contains no files at all outside
# __pycache__. Anything else without its .py is reported and left alone.
# Called by launch.sh and launch-tpnext.sh; safe to run by hand.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for parent in "$HERE/probe_basic/user_tabs" "$HERE/probe_basic/hub_tabs"; do
  [ -d "$parent" ] || continue
  for dir in "$parent"/*/; do
    [ -d "$dir" ] || continue
    name="$(basename "$dir")"
    [ -f "$dir$name.py" ] && continue
    if [ -z "$(find "$dir" -type f -not -path '*/__pycache__/*' -print -quit)" ]; then
      rm -rf "$dir" && echo "clean_stale_tabs: removed leftover tab folder ${dir#"$HERE"/}"
    else
      echo "clean_stale_tabs: WARNING ${dir#"$HERE"/} has no $name.py - Probe Basic will not start" >&2
    fi
  done
done
exit 0
