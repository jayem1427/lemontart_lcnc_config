#!/usr/bin/env python3
"""Run the mill with the 4th axis (A drive, EtherCAT slave 3) unplugged.

Both launchers call this with the INI they are about to start:

    INI="$(scripts/no_4th_axis.py path/to/ethercat_mill.ini)"

[FOURTH_AXIS] ENABLED = 1 in that INI: prints the same path, changes nothing.
[FOURTH_AXIS] ENABLED = 0: writes *_no4th copies next to the originals and prints
the copy of the INI. The originals are never written. The copies are rebuilt on
every launch and gitignored: edit the originals, never the copies.

What is different in the copies:
  ethercat-conf.xml   slave 3 left out
  main HAL file       every lcec.0.3 / cia402.3 line commented out; joint 3 follows
                      its own command (no motor); the two E-stop chain inputs that
                      came from the A drive are held TRUE
  custom.hal          the three A drive telemetry lines commented out
  INI                 A limited to +/- 1 degree, so a 4-axis program is refused

SAFETY: the software E-stop switch is wired to the A drive (slave 3 DI1). With
ENABLED = 0 that switch does NOTHING. The mains E-stop and the on-screen E-stop work.

[FOURTH_AXIS] CABLE = 1 (with ENABLED = 0): the A drive's EtherCAT cable is plugged
in, its motor is not. The drive stays on the bus only for its inputs, so the software
E-stop switch works again. It is never enabled (it sits in an encoder alarm with no
motor) and its fault is not looked at. Different from the list above:
  ethercat-conf.xml   not copied: slave 3 stays in
  main HAL file       the two E-stop chain lines (switch on DI1, drive online) stay live
Pulling the cable out in this mode E-stops the machine, like any other drive.

Any line this script expects and does not find stops the launch.
Docs: docs/CONFIG_TOUR.md, "Running without the 4th axis".
"""
import os
import re
import sys

TAG = "_no4th"
OFF = "# no 4th axis: "
A_DRIVE = re.compile(r"\b(?:lcec\.0\.3|cia402\.3)\.")


class Problem(Exception):
    pass


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def copy_name(name):
    root, ext = os.path.splitext(name)
    return root + TAG + ext


def is_code(line):
    return bool(line.strip()) and not line.lstrip().startswith("#")


def sub_once(pattern, repl, text, what):
    text, n = re.subn(pattern, repl, text, flags=re.M)
    if n != 1:
        raise Problem("expected one %s, found %d" % (what, n))
    return text


def enabled(ini):
    section, found = None, []
    for line in ini.splitlines():
        m = re.match(r"\s*\[(\w+)\]", line)
        if m:
            section = m.group(1)
            continue
        m = re.match(r"\s*ENABLED\s*=\s*(\S+)", line)
        if m and section == "FOURTH_AXIS":
            found.append(m.group(1))
    if found not in (["0"], ["1"]):
        raise Problem("[FOURTH_AXIS] ENABLED must be there once, 0 or 1 (found %s)" % (found or "nothing"))
    return found == ["1"]


def cable(ini):
    """[FOURTH_AXIS] CABLE: 1 = the A drive is on the bus for its inputs only. Default 0."""
    section, found = None, []
    for line in ini.splitlines():
        m = re.match(r"\s*\[(\w+)\]", line)
        if m:
            section = m.group(1)
            continue
        m = re.match(r"\s*CABLE\s*=\s*(\S+)", line)
        if m and section == "FOURTH_AXIS":
            found.append(m.group(1))
    if found not in ([], ["0"], ["1"]):
        raise Problem("[FOURTH_AXIS] CABLE must be 0 or 1, at most once (found %s)" % found)
    return found == ["1"]


def make_xml(text):
    text, n = re.subn(r'[ \t]*<slave idx="3".*?</slave>[ \t]*\n', "", text, flags=re.S)
    if n != 1 or text.count("<slave ") != 3 or text.count("</slave>") != 3:
        raise Problem("ethercat-conf.xml: could not take out exactly slave 3")
    return text


ESTOP_SW = r"^net estop-sw-ok\s+lcec\.0\.3\.di-1 => and2\.2\.in1[ \t]*$"
OPER_3 = r"^net ethercat-oper-3\s+lcec\.0\.3\.slave-oper => estop-chain\.in-05[ \t]*$"


def make_main_hal(text, with_cable=False):
    # Joint 3 follows its own command: command in, straight back as feedback.
    text = sub_once(r"^net a-pos-float-cmd\s.*$",
                    "net a-pos-float-cmd joint.3.motor-pos-cmd => joint.3.cia-pos-cmd joint.3.cia-pos-fb-in",
                    text, "net a-pos-float-cmd")
    text = sub_once(r"^net a-vel-cmd\s.*$",
                    "net a-vel-cmd joint.3.vel-cmd => joint.3.cia-velocity-cmd", text, "net a-vel-cmd")
    if with_cable:
        # The drive is on the bus: its two E-stop chain lines stay as they are.
        for pattern, what in ((ESTOP_SW, "net estop-sw-ok"), (OPER_3, "net ethercat-oper-3")):
            if len(re.findall(pattern, text, flags=re.M)) != 1:
                raise Problem("expected one %s, found %d" % (what, len(re.findall(pattern, text, flags=re.M))))
        return comment_a_drive(text, keep=(ESTOP_SW, OPER_3))
    # E-stop chain inputs that came from the A drive.
    text = sub_once(ESTOP_SW,
                    OFF + r"\g<0>" + "\n# SAFETY: the software E-stop switch does nothing now\nsetp and2.2.in1 1",
                    text, "net estop-sw-ok")
    text = sub_once(OPER_3,
                    OFF + r"\g<0>" + "\nsetp estop-chain.in-05 1", text, "net ethercat-oper-3")
    return comment_a_drive(text)


def comment_a_drive(text, keep=()):
    def stays(ln):
        return any(re.match(p, ln) for p in keep)
    lines = [OFF + ln if is_code(ln) and A_DRIVE.search(ln) and not stays(ln) else ln for ln in text.split("\n")]
    return "\n".join(lines)


def make_ini(text, halfiles):
    for name in halfiles:
        text = sub_once(r"^(HALFILE\s*=\s*)%s[ \t]*$" % re.escape(name),
                        lambda m, n=name: m.group(1) + copy_name(n), text, "HALFILE = " + name)
    for section in ("AXIS_A", "JOINT_3"):
        m = re.search(r"^\[%s\].*?(?=^\[|\Z)" % section, text, re.M | re.S)
        if not m:
            raise Problem("no [%s] section" % section)
        body = sub_once(r"^MIN_LIMIT\s*=.*$", "MIN_LIMIT = -1.0", m.group(0), "[%s] MIN_LIMIT" % section)
        body = sub_once(r"^MAX_LIMIT\s*=.*$", "MAX_LIMIT = 1.0", body, "[%s] MAX_LIMIT" % section)
        text = text[:m.start()] + body + text[m.end():]
    return text


def build(ini_path):
    """Return the INI to start."""
    ini_path = os.path.abspath(ini_path)
    here = os.path.dirname(ini_path)
    ini = read(ini_path)
    if enabled(ini):
        return ini_path
    halfiles = re.findall(r"^HALFILE\s*=\s*(\S+)[ \t]*$", ini, re.M)
    main = [n for n in halfiles if re.fullmatch(r"ethercat_mill(_\w+)?\.hal", n)]
    if len(main) != 1:
        raise Problem("expected one ethercat_mill*.hal HALFILE, found %s" % main)
    with_cable = cable(ini)
    changed = {
        main[0]: make_main_hal(read(os.path.join(here, main[0])), with_cable),
    }
    # launch.sh starts custom_stock.hal (issue #68), the tpnext launchers custom.hal.
    for name in halfiles:
        if name in ("custom.hal", "custom_stock.hal"):
            changed[name] = comment_a_drive(read(os.path.join(here, name)))
    if not with_cable:
        changed["ethercat-conf.xml"] = make_xml(read(os.path.join(here, "ethercat-conf.xml")))
        changed["ethercat_loadusr.hal"] = sub_once(r"^(loadusr -W lcec_conf )ethercat-conf\.xml[ \t]*$",
                                                   r"\g<1>" + copy_name("ethercat-conf.xml"),
                                                   read(os.path.join(here, "ethercat_loadusr.hal")), "lcec_conf line")
    # Nothing that gets loaded may still name the A drive's EtherCAT pins
    # (with the cable in: nothing but the two E-stop chain lines).
    allowed = (ESTOP_SW, OPER_3) if with_cable else ()
    for name in halfiles:
        text = changed.get(name) or read(os.path.join(here, name))
        for n, line in enumerate(text.split("\n"), 1):
            if is_code(line) and "lcec.0.3." in line and not any(re.match(p, line) for p in allowed):
                raise Problem("%s:%d still uses the A drive: %s" % (name, n, line.strip()))
    new_ini = make_ini(ini, [n for n in halfiles if n in changed])
    for name, text in changed.items():
        write(os.path.join(here, copy_name(name)), text)
    for name in ("ethercat-conf.xml", "ethercat_loadusr.hal"):
        stale = os.path.join(here, copy_name(name))
        if name not in changed and os.path.exists(stale):
            os.remove(stale)  # a copy from a launch without the cable: not used now
    out = copy_name(ini_path)
    write(out, new_ini)
    return out


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: no_4th_axis.py <ini>")
    try:
        out = build(sys.argv[1])
    except (Problem, OSError) as exc:
        sys.exit("no_4th_axis.py: %s" % exc)
    if TAG in os.path.basename(out):
        if cable(read(sys.argv[1])):
            print("4TH AXIS OFF, CABLE IN ([FOURTH_AXIS] ENABLED = 0, CABLE = 1): "
                  "the software E-stop switch works; the A drive is never enabled.", file=sys.stderr)
        else:
            print("4TH AXIS OFF ([FOURTH_AXIS] ENABLED = 0): the software E-stop SWITCH does nothing.", file=sys.stderr)
    print(out)


if __name__ == "__main__":
    main()
