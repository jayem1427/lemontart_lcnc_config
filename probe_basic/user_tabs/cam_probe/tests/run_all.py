"""Run every camera-probe test.  Needs numpy only:  python3 tests/run_all.py"""
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
failed = 0
for name in sorted(os.listdir(here)):
    if name.startswith("test_") and name.endswith(".py"):
        r = subprocess.run([sys.executable, os.path.join(here, name)], capture_output=True, text=True)
        n = r.stdout.count("\nok ") + r.stdout.startswith("ok ")
        print("%-24s %s" % (name, "%d ok" % n if r.returncode == 0 else "FAILED\n" + r.stdout + r.stderr))
        failed += r.returncode != 0
sys.exit(1 if failed else 0)
