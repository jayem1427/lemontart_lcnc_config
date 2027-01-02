# launch-jerk.sh starts without a word when an axis has lost its MAX_JERK line

Commit: config `4876020`. Simulation only.

**Setup.** One `MAX_JERK` line missing in `ethercat_mill.ini`, for example after an edit or a merge.

**Expected.** The launcher refuses to start, as it does when a line was renamed.

**Actual.** It starts. The jogs of that axis run without jerk limiting, and nothing says so.

**Where.** `launch-jerk.sh`, the check after `sed`: it compares the number of jerk lines in the copy with the number in the original, so a line that is gone from both is not noticed. In the planner, `src/emc/motion/simple_tp.c:20`: jerk 0 means "not limited".

**Test** (plain shell, in the config repo):

```bash
sed '/^\[AXIS_X\]/,/^\[AXIS_Y\]/{/^MAX_JERK/d}' ethercat_mill.ini > /tmp/broken.ini
for f in ethercat_mill.ini /tmp/broken.ini; do a=$(grep -cE '^\[(AXIS|JOINT)_' $f); j=$(grep -cE '^MAX_JERK[[:space:]]*=' $f); echo "$f: $a axis and joint sections, $j MAX_JERK lines"; done
```

Wanted: the launcher stops at the second. Seen: its own check passes for both.

**Possible fix.** Compare the number of `MAX_JERK` lines with the number of `[AXIS_*]` and `[JOINT_*]` sections, as this test does.
