"""
Work offset (G54-G59.3) scan of a G-code file, and the WCS GUARD verdict.

No Qt, no LinuxCNC: wcs_guard.py runs it on a worker thread, and
test_wcs_scan.py tests it on a PC.

    used = scan_file(path)            # e.g. [1, 2] = G54 then G55, in order of first use
    verdict(used, active_index)       # None, or (level, title, detail)

Index numbers are LinuxCNC's stat.g5x_index: 1 = G54 ... 6 = G59,
7 = G59.1, 8 = G59.2, 9 = G59.3.
"""

import re

NAMES = {1: "G54", 2: "G55", 3: "G56", 4: "G57", 5: "G58", 6: "G59",
         7: "G59.1", 8: "G59.2", 9: "G59.3"}

# G word with a plain number after it; G[#1] style words are not offsets we can read.
_G_WORD = re.compile(r"G([0-9]*\.?[0-9]+)")
_PAREN = re.compile(r"\([^)]*\)?")      # LinuxCNC comments do not nest; an unclosed one runs to EOL
_NAMED = re.compile(r"<[^>]*>")          # o<go_g54> call, #<_g54>: names, not G words
_SPACE = re.compile(r"\s+")

DANGER = "danger"        # can cut in the wrong place: no offset in the program, or it is unset
MISMATCH = "mismatch"    # the program switches to another offset than the active one
NOTICE = "notice"        # several offsets, first one active


def index_for(number):
    """G number (float) -> g5x index 1..9, or None if it is not a work offset select."""
    whole = round(number * 10)              # 54 -> 540, 59.1 -> 591; 54.0 counts as 54
    if whole in (540, 550, 560, 570, 580, 590):
        return (whole - 530) // 10
    if whole in (591, 592, 593):
        return whole - 584
    return None


def scan_line(line):
    """Work offset indexes selected on one line, in order."""
    text = line.split(";", 1)[0]
    text = _PAREN.sub("", text)
    text = _NAMED.sub("", text)
    # LinuxCNC ignores spaces inside words ("G 5 4" is G54), so join the line up first
    text = _SPACE.sub("", text).upper()
    found = []
    for m in _G_WORD.finditer(text):
        try:
            idx = index_for(float(m.group(1)))
        except ValueError:
            continue
        if idx is not None:
            found.append(idx)
    return found


def scan_lines(lines):
    """Work offsets used by the program, in order of first use (no repeats)."""
    used = []
    for line in lines:
        if "G" not in line and "g" not in line:
            continue
        for idx in scan_line(line):
            if idx not in used:
                used.append(idx)
                if len(used) == len(NAMES):
                    return used
    return used


def scan_file(path):
    """scan_lines() over a file on disk (bytes that are not UTF-8 are skipped)."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return scan_lines(fh)


def offsets_from_var(path):
    """{index: (x, y, z)} for G54-G59.3 from linuxcnc.var; {} if unreadable.

    LinuxCNC only writes the file on an interpreter sync, so values can be a
    little stale; the active offset is taken live from linuxcnc.stat instead.
    """
    vals = {}
    try:
        with open(path, "r", encoding="ascii", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        vals[int(parts[0])] = float(parts[1])
                    except ValueError:
                        pass
    except OSError:
        return {}
    out = {}
    for idx in NAMES:
        base = 5201 + 20 * idx          # G54 = 5221..5223, G55 = 5241.., G59.3 = 5381..
        if base in vals:
            out[idx] = (vals.get(base, 0.0), vals.get(base + 1, 0.0), vals.get(base + 2, 0.0))
    return out


def is_unset(xyz):
    return xyz is not None and all(abs(v) < 1e-6 for v in xyz)


def describe(idx, offsets, active):
    """'G54  X 222.048  Y 165.166  Z -96.686' (+ 'NOT SET' / '(active)')."""
    xyz = (offsets or {}).get(idx)
    text = NAMES.get(idx, "G5x #%s" % idx)
    if xyz is None:
        text += "  (values unknown)"
    elif is_unset(xyz):
        text += "  NOT SET (0, 0, 0)"
    else:
        text += "  X %.3f  Y %.3f  Z %.3f" % xyz
    if idx == active:
        text += "  (active)"
    return text


def verdict(used, active, offsets=None):
    """What to show for a program using `used` (list of indexes) with `active` selected.

    offsets: {index: (x, y, z)} (G53 mm) for the offsets that are known; the
    active one should be live from linuxcnc.stat. Returns None when all is
    well, else (level, title, detail):
      DANGER   no G5x word in the program (it runs in whatever is active), or an
               offset it uses is unset (all zero)
      MISMATCH the program starts in another offset than the active one. The
               program switches by itself, so this asks whether the right one
               was probed or set
      NOTICE   several offsets, the first is the active one
    The detail lists every offset involved with its values, one per line.
    """
    offsets = offsets or {}
    act = NAMES.get(active, "G5x #%s" % active)
    if not used:
        return (DANGER, "NO WORK OFFSET IN PROGRAM",
                "It runs in whatever is active:\n" + describe(active, offsets, active))
    unset = [i for i in used if is_unset(offsets.get(i))]
    lines = "\n".join(describe(i, offsets, active) for i in used)
    if unset:
        names = ", ".join(NAMES[i] for i in unset)
        return (DANGER, "%s NOT SET" % names,
                "The program uses an offset that is all zeros:\n" + lines)
    if used[0] != active:
        return (MISMATCH, "PROGRAM SWITCHES TO %s" % NAMES[used[0]],
                "You are in %s. Did you probe / set the right one?\n%s" % (act, lines))
    if len(used) > 1:
        return (NOTICE, "PROGRAM USES %d WORK OFFSETS" % len(used), lines)
    return None
