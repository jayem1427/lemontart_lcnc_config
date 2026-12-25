#!/usr/bin/env python3
"""Load a G-code file into the running Probe Basic, like its file browser does.

    python3 scripts/pb_load.py "/home/jon/linuxcnc/nc_files/fusion/<file>.ngc"

Writes a request that probe_basic/remote_load/remote_load.py (started inside
Probe Basic by the TEACH POINTS tab) picks up within half a second, then waits
for its answer. Exit 0 = loaded, 1 = refused or failed, 2 = no answer (Probe
Basic not running, or REMOTE_LOAD off). Never starts the program.
"""
import json
import os
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(ROOT, "probe_basic", "remote_load")
REQUEST = os.path.join(DIR, ".load_request.json")
RESULT = os.path.join(DIR, ".load_result.json")


def main(argv):
    if len(argv) != 1:
        print(__doc__)
        return 2
    path = os.path.abspath(os.path.expanduser(argv[0]))
    rid = uuid.uuid4().hex
    tmp = REQUEST + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"id": rid, "path": path}, fh)
    os.replace(tmp, REQUEST)
    deadline = time.time() + 5.0
    while time.time() < deadline:
        time.sleep(0.1)
        try:
            with open(RESULT) as fh:
                res = json.load(fh)
        except (OSError, ValueError):
            continue
        if res.get("id") == rid:
            print(("LOADED: " if res.get("ok") else "REFUSED: ") + res.get("message", ""))
            return 0 if res.get("ok") else 1
    try:
        os.remove(REQUEST)
    except OSError:
        pass
    print("NO ANSWER: Probe Basic not running, or [DISPLAY]REMOTE_LOAD = 0 (needs a Probe Basic restart after install)")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
