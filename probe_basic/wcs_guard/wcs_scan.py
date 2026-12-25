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

MISMATCH = "mismatch"
NOTICE = "notice"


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


def verdict(used, active):
    """What to show for a program using `used` (list of indexes) with `active` selected.

    None when they agree; otherwise (level, title, detail) with level MISMATCH
    (program starts in another offset) or NOTICE (no offset in the program, or
    several offsets of which the first is the active one).
    """
    act = NAMES.get(active, "G5x #%s" % active)
    if not used:
        return (NOTICE, "NO WORK OFFSET IN PROGRAM",
                "No G54-G59 in the file: it runs in %s, the active one" % act)
    names = ", ".join(NAMES[i] for i in used)
    if used[0] != active:
        if len(used) == 1:
            return (MISMATCH, "WORK OFFSET MISMATCH",
                    "Program %s  -  machine %s" % (names, act))
        return (MISMATCH, "WORK OFFSET MISMATCH",
                "Program starts in %s (uses %s)  -  machine %s" % (NAMES[used[0]], names, act))
    if len(used) > 1:
        return (NOTICE, "PROGRAM USES %d WORK OFFSETS" % len(used),
                "%s  -  machine %s" % (names, act))
    return None
