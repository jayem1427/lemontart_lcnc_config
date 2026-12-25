"""
REMOTE LOAD - lets a script (scripts/pb_load.py) load a G-code file into Probe
Basic exactly as the file browser does, so the screen (program name, text,
backplot) shows what will run.

Why: opening a file with linuxcnc.command().program_open() from outside the
GUI changes what the task runs, but Probe Basic's screen may keep showing the
old program (seen 2026-12-24).

How: twice a second this checks REQUEST (a small JSON file). When one appears
it is checked, loaded with qtpyvcp's own program_actions.load(), and a JSON
answer is written to RESULT with the same id. The request is always deleted.

Refuses (and says why) unless: the machine is idle (no program running or
paused, no MDI), the file exists, ends in .ngc/.nc/.tap, and is inside
[DISPLAY]PROGRAM_PREFIX. Never starts a program; Cycle Start stays manual.

Started by user_tabs/shop_hub (REVERT: REMOTE LOAD). Off: [DISPLAY]REMOTE_LOAD = 0.
Docs: docs/PROBE_BASIC_UI.md#remote-load
"""

import json
import os
import time

from qtpy.QtCore import QObject, QTimer

try:
    from qtpyvcp.utilities import logger
    LOG = logger.getLogger(__name__)
except Exception:                                   # tests without qtpyvcp
    import logging
    LOG = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
REQUEST = os.path.join(HERE, ".load_request.json")
RESULT = os.path.join(HERE, ".load_result.json")
EXTENSIONS = (".ngc", ".nc", ".tap")
POLL_MS = 500
INTERP_IDLE = 1                                     # linuxcnc.INTERP_IDLE


def check(path, prefix, interp_state):
    """None if `path` may be loaded, else the reason it may not."""
    if interp_state != INTERP_IDLE:
        return "machine busy (program running, paused or MDI)"
    if not path:
        return "no file given"
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        return "file not found: %s" % path
    if not real.lower().endswith(EXTENSIONS):
        return "not a G-code file (%s)" % ", ".join(EXTENSIONS)
    if prefix:
        root = os.path.realpath(prefix)
        if os.path.commonpath([root, real]) != root:
            return "outside PROGRAM_PREFIX (%s)" % prefix
    return None


def write_result(rid, ok, message, path=RESULT):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"id": rid, "ok": ok, "message": message, "time": time.time()}, fh)
    os.replace(tmp, path)


class RemoteLoad(QObject):
    def __init__(self, parent, stat, loader, prefix, poll_ms=POLL_MS):
        super(RemoteLoad, self).__init__(parent)
        self.stat, self.loader, self.prefix = stat, loader, prefix
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(poll_ms)

    def tick(self):
        if not os.path.exists(REQUEST):
            return
        rid, path = None, None
        try:
            with open(REQUEST) as fh:
                req = json.load(fh)
            rid, path = req.get("id"), req.get("path")
        except Exception as exc:
            LOG.warning("remote_load: bad request: %s", exc)
        finally:
            try:
                os.remove(REQUEST)
            except OSError:
                pass
        try:
            self.stat.poll()
            reason = check(path, self.prefix, int(self.stat.interp_state))
        except Exception as exc:
            reason = "cannot read machine state: %s" % exc
        if reason:
            LOG.warning("remote_load: refused %s: %s", path, reason)
            write_result(rid, False, reason)
            return
        try:
            self.loader(os.path.realpath(path))
            LOG.info("remote_load: loaded %s", path)
            write_result(rid, True, "loaded %s" % os.path.realpath(path))
        except Exception as exc:
            LOG.warning("remote_load: load failed %s: %s", path, exc)
            write_result(rid, False, "load failed: %s" % exc)


def install(widget):
    """Start the watcher; returns it, or None when off or not possible."""
    try:
        import linuxcnc
        ini = linuxcnc.ini(os.environ["INI_FILE_NAME"])
        if (ini.find("DISPLAY", "REMOTE_LOAD") or "1").strip() == "0":
            LOG.info("remote_load: off ([DISPLAY]REMOTE_LOAD = 0)")
            return None
        from qtpyvcp.actions.program_actions import load
        prefix = ini.find("DISPLAY", "PROGRAM_PREFIX") or ""
        return RemoteLoad(widget, linuxcnc.stat(), load, os.path.expanduser(prefix))
    except Exception as exc:
        LOG.warning("remote_load: not started: %s", exc)
        return None
