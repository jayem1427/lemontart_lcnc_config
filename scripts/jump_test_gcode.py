#!/usr/bin/env python3
"""Write ~/linuxcnc/nc_files/jump_test.ngc: the same circles in the air, cut into ever shorter lines.

The path and the feed stay the same from block to block, only the number of program lines
changes. So if the jumps come with the lines, the later blocks have more of them.
Record it with: python3 scripts/jump_capture.py --blocks      (docs/JERK_LIMITING.md)

  python3 scripts/jump_test_gcode.py [output.ngc]

Starts where the machine stands and uses X +0..+60, Y -30..+30 from there. Z and the
spindle are never touched. G90 and G64 P0.01 are active at the end.
"""
import math
import os
import sys

R = 30.0
# (feed mm/min, line length mm or 0 for a G2 arc). The last block repeats the first.
BLOCKS = [(5000, 0), (5000, 2.0), (5000, 1.0), (5000, 0.5), (5000, 0.25),
          (2500, 0.5), (2500, 0.25), (10000, 1.0), (5000, 0)]
SECONDS = 20


def program():
    out = ["(jump test: 60 mm circles in the air, XY only, Z and spindle untouched)",
           "(start with Z raised. Uses X +0 to +60 and Y -30 to +30 from where it stands)",
           "G21 G90 G94 G17 G91.1", "M5", "G64 P0.01", "G91"]
    for k, (feed, seg) in enumerate(BLOCKS, 1):
        laps = max(1, round(feed / 60 * SECONDS / (2 * math.pi * R)))
        what = f"{seg:g} mm lines, about {feed / 60 / seg:.0f} lines/s" if seg else "G2 arcs"
        out.append(f"(block {k}: F{feed}, {what}, {laps} laps)")
        out.append(f"G1 F{feed}")
        if not seg:
            out += [f"G2 X0 Y0 I{R:g} J0"] * laps
        else:
            n = round(2 * math.pi * R / seg)
            px = py = 0
            lap = []
            for i in range(1, n + 1):          # clockwise from the left end, in whole 0.1 um
                a = math.pi - 2 * math.pi * i / n
                x, y = round((R + R * math.cos(a)) * 1e4), round(R * math.sin(a) * 1e4)
                if i == n:
                    x = y = 0
                lap.append(f"X{(x - px) / 1e4:.4f} Y{(y - py) / 1e4:.4f}")
                px, py = x, y
            out += lap * laps
        out.append("G4 P1")
    return "\n".join(out + ["G90", "M2", ""])


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/linuxcnc/nc_files/jump_test.ngc")
    with open(path, "w", encoding="ascii", newline="\n") as fh:
        fh.write(program())
    print(path)


if __name__ == "__main__":
    main()
