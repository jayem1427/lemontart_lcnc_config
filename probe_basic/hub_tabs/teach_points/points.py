"""Every taught point on the mill, in one list.

This is the single source for the TEACH POINTS tab and for docs/TEACH_POINTS.md
(regenerate the doc with:  python3 probe_basic/hub_tabs/teach_points/points.py --markdown).
No Qt and no LinuxCNC imports here, so it runs anywhere.

Each point: group, name, codes (where the value lives), teach (how it gets
set), used (what reads it), value(ctx) -> text, taught(ctx) -> True/False/None
(None = always valid, nothing to teach). Points with an XY spot also have
goto(ctx) -> (x, y) in G53 mm, or None while it isn't set (GO TO XY), and
z(ctx) -> Z in G53 mm or None (GO TO Z). With tip=True that Z is a work zero:
the tab adds the loaded tool's length so the tool TIP goes there. Without it
the Z is a machine position of the spindle nose.

A point with teach_here=(x param, y param, enable param) gets a TEACH HERE
button that stores the current machine X Y there (and sets the enable to 1).

FIXTURES are named work zeros kept in permanent #params (a vise or plate that
always sits in the same place). SAVE copies the active work offset into one,
SET copies it back into the active work offset.
"""

import os
import re
import sys

CONFIG_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, os.pardir))
VAR_FILE = os.path.join(CONFIG_DIR, "linuxcnc.var")
INI_FILE = os.path.join(CONFIG_DIR, "ethercat_mill.ini")
TOUCH_OFF = os.path.join(CONFIG_DIR, "probe_basic", "subroutines", "tool_touch_off.ngc")

WCS = ["G54", "G55", "G56", "G57", "G58", "G59", "G59.1", "G59.2", "G59.3"]


class Context(object):
    """Reads linuxcnc.var, the INI and the tool-load spot in tool_touch_off.ngc."""

    def __init__(self):
        self.reload()

    def reload(self):
        self.vars, self.inis, self.load = {}, {}, {}
        try:
            with open(VAR_FILE, "r", encoding="utf-8") as fh:
                for line in fh:
                    p = line.split()
                    if len(p) >= 2:
                        try:
                            self.vars[int(p[0])] = float(p[1])
                        except ValueError:
                            pass
        except OSError:
            pass
        try:
            section = ""
            with open(INI_FILE, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#")[0].strip()
                    if line.startswith("["):
                        section = line.strip("[]")
                    elif "=" in line:
                        k, v = line.split("=", 1)
                        self.inis.setdefault((section, k.strip()), v.strip())
        except OSError:
            pass
        try:
            with open(TOUCH_OFF, "r", encoding="utf-8") as fh:
                for m in re.finditer(r"#<tool_load_([xyz])_coords>\s*=\s*(-?[0-9.]+)", fh.read()):
                    self.load[m.group(1)] = float(m.group(2))
        except OSError:
            pass

    def v(self, n):
        return self.vars.get(n, 0.0)

    def ini(self, section, key, default="?"):
        return self.inis.get((section, key), default)


def _xyz(ctx, x, y, z=None):
    s = "X {:.3f}  Y {:.3f}".format(ctx.v(x), ctx.v(y))
    return s + ("  Z {:.3f}".format(ctx.v(z)) if z else "")


def _set(ctx, *nums):
    return any(abs(ctx.v(n)) > 1e-4 for n in nums)


def _trim(text):
    """'370.0' -> '370' (shorter on the tab); anything else unchanged."""
    return text[:-2] if text.endswith(".0") else text


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _var_xy(x, y, need=None):
    """goto for a point stored in two #params (G53). None until taught."""
    def go(c):
        if not _set(c, *(need or (x, y))):
            return None
        return c.v(x), c.v(y)
    return go


def _var_z(z, need):
    def go(c):
        return c.v(z) if _set(c, *need) else None
    return go


def _wcs_z(base):
    """Z0 of that work offset in G53, before tool length (adds an active G92)."""
    def go(c):
        if not _set(c, base, base + 1, base + 2):
            return None
        return c.v(base + 2) + (c.v(5213) if c.v(5210) >= 0.5 else 0.0)
    return go


def _wcs_origin(base):
    """Where X0 Y0 of that work offset is, in G53 (adds an active G92)."""
    def go(c):
        if not _set(c, base, base + 1, base + 2):
            return None
        g92 = c.v(5210) >= 0.5
        return (c.v(base) + (c.v(5211) if g92 else 0.0),
                c.v(base + 1) + (c.v(5212) if g92 else 0.0))
    return go


def _wcs_point(i):
    base = 5221 + 20 * i
    name = WCS[i]
    return dict(
        group="WORK OFFSETS (G53 MM)", name=name,
        codes="#{}-#{}  (R #{})".format(base, base + 2, base + 9),
        teach="Probe screen routines, SET Z, or G10 L2 P{}".format(i + 1),
        used="Programs running in {}".format(name) + ("; vise stop if selected" if i < 6 else ""),
        value=lambda c, b=base: _xyz(c, b, b + 1, b + 2) + (
            "  R {:.3f}".format(c.v(b + 9)) if abs(c.v(b + 9)) > 1e-6 else ""),
        taught=lambda c, b=base: _set(c, b, b + 1, b + 2),
        goto=_wcs_origin(base), z=_wcs_z(base), tip=True,
        active=lambda c, n=i + 1: int(round(c.v(5220))) == n,
        optional=True)


# (short name for the row, full description, first of three #params: X Y Z in G53)
# Machine specific. To add another, pick three free numbers below 5600 and add
# them to linuxcnc.var (sorted) so LinuxCNC keeps them. 5593-5595 are the job
# park (JOB PARK above); 5596-5598 are INCEPTION; 5599 is LinuxCNC's own (DEBUG messages on/off).
FIXTURES = [
    ("H67 LEFT", "LEFT 52MM PLATE, H67 JAWS ALONG Y", 5590),
    ("INCEPTION", "INCEPTION VISE, PART CENTRE, Z JAW TOP", 5596),
]


def _fixture_point(name, label, base):
    need = (base, base + 1, base + 2)
    return dict(
        group="FIXTURES (G53 MM)", name=name, label=label, fixture=base,
        codes="#{} #{} #{}".format(*need),
        teach="Probe its zero into a work offset, make that offset active, then SAVE",
        used="SET copies it into the active work offset",
        value=lambda c: _xyz(c, *need),
        taught=lambda c: _set(c, *need),
        goto=_var_xy(base, base + 1, need=need), z=_var_z(base + 2, need), tip=True)


POINTS = [
    dict(group="MACHINE", name="HOME",
         codes="INI [JOINT_n] HOME_OFFSET",
         teach="REF ALL. A joint with DRIVE_HOME_ENABLE = 1 homes on its encoder index, "
               "the rest on their switch. Offsets are measured, see DRIVE_HOMING.md",
         used="Everything in G53",
         value=lambda c: "X {}  Y {}  Z {}".format(
             c.ini("JOINT_0", "HOME_OFFSET"), c.ini("JOINT_1", "HOME_OFFSET"),
             c.ini("JOINT_2", "HOME_OFFSET")),
         detail=lambda c: "INDEX HOMING ON: " + (" ".join(
             a for j, a in enumerate("XYZ")
             if c.ini("JOINT_%d" % j, "DRIVE_HOME_ENABLE", "0") == "1") or "NONE"),
         taught=lambda c: None),
    dict(group="MACHINE", name="PARK",
         codes="INI [JOINT_n] HOME",
         teach="Edit the INI. GO TO HOME (go_to_home.ngc) uses the same X and Y",
         used="Where each axis stops after REF ALL",
         value=lambda c: "X {}  Y {}  Z {}".format(
             c.ini("JOINT_0", "HOME"), c.ini("JOINT_1", "HOME"), c.ini("JOINT_2", "HOME")),
         goto=lambda c: (lambda x, y: (x, y) if x is not None and y is not None else None)(
             _num(c.ini("JOINT_0", "HOME")), _num(c.ini("JOINT_1", "HOME"))),
         z=lambda c: _num(c.ini("JOINT_2", "HOME")),
         taught=lambda c: None),

    dict(group="MACHINE", name="JOB PARK",
         codes="#5593 #5594  (#5595 = 0: off)",
         teach="Jog there, tap the row, TEACH HERE. Not taught: the PARK position. Y must be 5 or more",
         used="End of every job posted with 'Park after job' (o<park_after_job>)",
         value=lambda c: "OFF: Z UP ONLY" if c.v(5595) < 0.5 else (
             _xyz(c, 5593, 5594) if _set(c, 5593, 5594) else
             "X {}  Y {}  (PARK)".format(c.ini("JOINT_0", "HOME"), c.ini("JOINT_1", "HOME"))),
         goto=lambda c: (c.v(5593), c.v(5594)) if _set(c, 5593, 5594) else (
             lambda x, y: (x, y) if x is not None and y is not None else None)(
             _num(c.ini("JOINT_0", "HOME")), _num(c.ini("JOINT_1", "HOME"))),
         teach_here=(5593, 5594, 5595),
         taught=lambda c: None),

    dict(group="TOOL CHANGE (G53 MM)", name="TOOL LOAD",
         codes="tool_touch_off.ngc  #<tool_load_x/y/z_coords>",
         teach="Edit the three numbers in the macro",
         used="M600: where the spindle waits for you to swap the tool",
         value=lambda c: "X {:.3f}  Y {:.3f}  Z {:.3f}".format(
             c.load.get("x", 0), c.load.get("y", 0), c.load.get("z", 0)) if c.load else "?",
         goto=lambda c: (c.load["x"], c.load["y"]) if "x" in c.load and "y" in c.load else None,
         z=lambda c: c.load.get("z"),
         taught=lambda c: bool(c.load)),
    dict(group="TOOL CHANGE (G53 MM)", name="SETTER",
         codes="#5181 #5182 #5183  (G30)",
         teach="Jog over the setter, Tool page: SET TOOL TOUCH OFF POS (G30.1)",
         used="M600 length probe (X Y only, probes down from G53 Z0), GO TO G30",
         value=lambda c: _xyz(c, 5181, 5182, 5183),
         goto=_var_xy(5181, 5182), z=_var_z(5183, (5181, 5182)),
         taught=lambda c: _set(c, 5181) and _set(c, 5182)),
    dict(group="TOOL CHANGE (G53 MM)", name="NOSE ZERO",
         codes="#3010",
         teach="Empty collet (T0) over the setter, Tool page: PROBE SPINDLE NOSE ZERO (measures from G53 Z0); then re-measure every tool",
         used="M600: tool length = trip height - this",
         value=lambda c: "Z {:.4f}".format(c.v(3010)),
         taught=lambda c: _set(c, 3010)),
    dict(group="TOOL CHANGE (G53 MM)", name="G28",
         codes="#5161 #5162 #5163  (G28)",
         teach="MDI G28.1 at the spot (unused here: GO TO HOME goes to the park position)",
         used="G28 in a program",
         value=lambda c: _xyz(c, 5161, 5162, 5163),
         goto=_var_xy(5161, 5162, need=(5161, 5162, 5163)), z=_var_z(5163, (5161, 5162, 5163)),
         taught=lambda c: _set(c, 5161, 5162, 5163), optional=True),

    dict(group="PROBE (T99)", name="TOOL NO",
         codes="#3014  (HAL routing is fixed at 99)",
         teach="Probe screen, then UPDATE PROBE PARAMS",
         used="Probe routines; probe input routing",
         value=lambda c: "T{:.0f}".format(c.v(3014)),
         taught=lambda c: _set(c, 3014)),
    dict(group="PROBE (T99)", name="PROBE CAL",
         codes="#3032",
         teach="Probe screen: calibrate on a ring or square of known size",
         used="Every XY probe result",
         value=lambda c: "{:.4f}".format(c.v(3032)),
         taught=lambda c: _set(c, 3032)),

    dict(group="LASER SETTER (G53 MM)", name="BEAM XY",
         codes="#5501 #5502",
         teach="Laser Setter tab: CAPTURE BEAM",
         used="Laser diameter measurement",
         value=lambda c: _xyz(c, 5501, 5502),
         goto=_var_xy(5501, 5502),
         taught=lambda c: _set(c, 5501) and _set(c, 5502)),
    dict(group="LASER SETTER (G53 MM)", name="BEAM Z",
         codes="#5504",
         teach="MDI: o<laser_set_beam_z> call (length experiment only)",
         used="Laser MEASURE LENGTH",
         value=lambda c: "Z {:.3f}".format(c.v(5504)),
         taught=lambda c: _set(c, 5504), optional=True),
    dict(group="LASER SETTER (G53 MM)", name="BEAM CAL",
         codes="#5516 #5517",
         teach="Laser Setter tab: calibrate on the master pin",
         used="diameter = raw + #5516",
         value=lambda c: "{:+.4f}  PIN {:.3f}".format(c.v(5516), c.v(5517)),
         taught=lambda c: _set(c, 5516)),

    dict(group="VISE STOP", name="VISE",
         codes="#5586 #5580 #5581",
         teach="Vise Stop tab. The WCS itself is probed at the vise center",
         used="GO TO STOP",
         value=lambda c: "{}  JAWS {}  PART {}".format(
             WCS[int(c.v(5586)) - 1] if 1 <= int(c.v(5586)) <= 6 else "NOT SET",
             "Y" if c.v(5580) >= 0.5 else "X", "-" if c.v(5581) < 0 else "+"),
         taught=lambda c: 1 <= int(c.v(5586)) <= 6),
    dict(group="VISE STOP", name="STOP PIN",
         codes="#5583 #5587 #5585",
         teach="Vise Stop tab. DEPTH below the vise Z0 and nose CLEARance above it: edit linuxcnc.var",
         used="GO TO STOP",
         value=lambda c: "DEPTH {:.1f}  CLEAR {:.1f}  LEN {:.3f}".format(
             c.v(5583), c.v(5587), c.v(5585)),
         taught=lambda c: _set(c, 5583)),
] + [_fixture_point(*f) for f in FIXTURES] + [_wcs_point(i) for i in range(9)]


def groups():
    out = []
    for p in POINTS:
        if not out or out[-1][0] != p["group"]:
            out.append((p["group"], []))
        out[-1][1].append(p)
    return out


def state(p, ctx):
    """'ok', 'missing' (should be taught, isn't), or 'empty' (optional and unset)."""
    t = p["taught"](ctx)
    if t is None or t:
        return "ok"
    return "empty" if p.get("optional") else "missing"


def markdown():
    ctx = Context()
    lines = []
    for title, pts in groups():
        lines += ["", "## " + title.title().replace("G53 Mm", "G53 mm").replace("T99", "T99"), "",
                  "| Point | Code | How to teach it | Used by | Go to | Value in the repo |",
                  "|---|---|---|---|---|---|"]
        for p in pts:
            lines.append("| {} | `{}` | {} | {} | {} | {} |".format(
                p.get("label", p["name"]).title(), p["codes"], p["teach"], p["used"],
                " ".join(k for k, f in (("XY", "goto"), ("Z", "z")) if f in p),
                p["value"](ctx) if state(p, ctx) != "empty" else "not set"))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    if "--markdown" in sys.argv:
        sys.stdout.write(markdown())
    else:
        c = Context()
        for p in POINTS:
            print("{:8} {:42} {:40} {}".format(state(p, c), p["name"], p["codes"], p["value"](c)))
