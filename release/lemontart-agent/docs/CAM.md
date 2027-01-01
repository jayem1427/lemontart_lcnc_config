# CAM: the Fusion 360 post

`post-processor/linuxcnc-djr.cps` is a fork of Autodesk's LinuxCNC post, set
up for this machine: `M600` tool changes, a 4th axis on the table along X, and
no tool length cancel between operations.

## Installing it

1. Copy `linuxcnc-djr.cps` into Fusion's **Posts** folder (Personal Posts).
2. Select it when posting. It needs a current Fusion (post engine 45702 or newer).

**Fusion caches posts.** If the post dialog still shows old options after you
update the file: remove the post from Personal Posts, restart Fusion, copy the
new file in, and select it again.

## Settings that matter

| Setting (post dialog) | Value | Why |
|-----------------------|-------|-----|
| **Tool change command** | `M600` (default) | Runs the park → dialog → measure cycle. See [TOOL_CHANGE.md](TOOL_CHANGE.md) |
| **Preload tool** | Off | On a manual mill, a bare `T<next>` only confuses things |
| **Fourth axis mounted along** | X | Enables A output. Set to None only if you want 3-axis output |
| **4th axis is a table** | On | Matches `trivkins coordinates=XYZA` |
| **G93 inverse time** | On | Used only for simultaneous moves that actually turn A |
| **Park after job** | On | Ends the program with `o<park_after_job> call` (see below). Off = Z to the top only |
| **Vibration filter in roughing (M203)** | Off | Filter on for operations that leave stock, off for the rest. Only useful with `launch-smooth.sh`, see [JERK_LIMITING.md](JERK_LIMITING.md#vibration-filter) |

## End of the program

With **Park after job** on, the program ends with:

```
G53 G0 Z0.
o<park_after_job> call
M30
```

`park_after_job.ngc` stops the spindle and coolant, makes sure Z is at the top,
then rapids X and Y to the **job park** position so the part is easy to reach:

- `#5593 #5594` (machine X Y) when taught: jog there, then Teach Points →
  JOB PARK → **TEACH HERE**;
- otherwise the INI park position (`[JOINT_0]HOME`, `[JOINT_1]HOME`, today
  X 0 Y 10).
- `#5595 = 0` turns the XY move off (Z up only) without re-posting.

Probe Basic's **PARK** button (Probe Basic's GO TO G30, relabelled) goes to the same park position any time (spindle and coolant off, Z up first; issue #80).
It refuses to park Y below 5 (that sits on the Y home switch, and a Y drive home
started there is aborted) or outside the soft limits; it then only raises Z and
says why. PARK and park after job also refuse unless X, Y and Z are homed and
the machine is in G21. Stop / abort never parks: `on_abort.ngc` must not move
(CLAUDE.md rule 5). Programs posted before this setting existed, or written by
hand, end where they are, as before.

### Tool change command options

| Option | Posts | Use when |
|--------|-------|----------|
| `M600` | `T3 M600` | Normal jobs. Every new cutter gets measured |
| `M6` | `T3 M6` | Lengths are already in the table. Dialog only, no move, no probe |
| T only | `T3` | You load and measure from Probe Basic before running the job |

M600 stops the spindle to measure. The post turns it back on (`M3`/`M4`) after
each tool change.

Don't end a program with `T0 M600`, and keep the touch probe (T99) out of CAM
tool lists. Load it from Probe Basic.

## What the post refuses

Since 2026-12-31 posting stops with an error instead of writing something this
machine would run wrong:

| Refused | Why |
|---------|-----|
| Inch output | The M600 and park macros use millimetres |
| Tool number 0 | |
| Length offset H not equal to the tool number (H0 too) | M600 stores the length under the tool number |
| With G41/G42, diameter offset D not equal to the tool number | D reads that row of the tool table |
| Two different cutters with one tool number | M600 skips a same-number change |
| T only mode with more than one tool | Nothing would stop the program between tools |
| Tapping, all six cycle types | The spindle has no encoder |
| Probing operations | Probe from Probe Basic |

**The duplicate tool number check only sees one post.** It cannot see across
files that DJR Batch Post joins. Check the numbers yourself there.

Also new: a second `G90 G53 G0 Z0.` after every tool change line (upward only;
DJR Batch Post drops the retract before the first tool change), work offsets 7,
8 and 9 post as `G59.1` to `G59.3`, the spindle is started again after a Manual
NC spindle stop, and comments are cut at 200 characters.

Cutter compensation: use **In computer** or **In control**. **Wear** would
offset twice, because LinuxCNC's `G41 D` uses the full diameter from the tool
table.

**Test the post** on any PC with Node: `node post-processor/test/run.js`.

## 4th axis

- **Indexing** (rotate A, then cut 3-axis) stays in normal `G94` feed per
  minute.
- **Simultaneous** moves that interpolate A post `G93 G1 X… Y… Z… A… F…`
  (inverse time) and return to `G94` at the end of the section.
- The program header is `G90 G94 G17 G91.1`. Never start a program in `G93`:
  the M600 macro's feeds are in mm/min.
- **No `G49` between operations.** This machine is non-TCP, and a `G49` would
  drop tool length mid-program.
- The post uses tip mapping (`optimizeMachineAngles2(1)`), not TCP. Don't
  enable TCP in Fusion unless you also add TCP kinematics to LinuxCNC.

A Fusion **Machine Definition** on the setup overrides the post's built-in
A-axis settings.

Run the first program of any new kind as an air cut with feed override turned
down.
