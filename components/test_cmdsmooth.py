#!/usr/bin/env python3
"""Random test of cmdsmooth.comp on any PC with gcc: no LinuxCNC, no machine.
Output must never step more than its input, must equal the input at rest, when disabled, and when a
joint ends a drive homing while another joint is being jogged."""
import pathlib, subprocess, sys, tempfile
HERE = pathlib.Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as tmp:
    body = (HERE / "cmdsmooth.comp").read_text().split("\n;;\n", 1)[1]
    (pathlib.Path(tmp) / "cmdsmooth_body.inc").write_text(body)
    exe = tmp + "/t"
    subprocess.run(["gcc", "-O2", "-w", "-I", tmp, "-o", exe, str(HERE / "test_cmdsmooth.c"), "-lm"], check=True)
    sys.exit(subprocess.run([exe]).returncode)
