"""
PARK AFTER HOME - after REF ALL, move to the park position (issue #83).

When X, Y and Z have all been homed in one go (REF ALL on the screen, the
pendant, anywhere), this runs o<park_after_job> call: Z to the top, then X Y to
JOB PARK. That macro has the guards: Y below 5, soft limits, #5595 = 0.

- Homing one axis while the others are already homed never parks.
- It parks only from Manual, machine on, nothing running, and only within
  GRACE_S of the last axis finishing. Miss that and it does nothing, so the
  machine can't start moving by surprise later.

Started by user_tabs/shop_hub (REVERT: PARK AFTER HOME). Switch:
[DISPLAY]PARK_AFTER_HOME = 1 (on) or 0 (off). Docs: docs/PROBE_BASIC_UI.md
"""

import os
import sys

import linuxcnc
from qtpy.QtCore import QObject, QTimer

try:
    from qtpyvcp.utilities import logger
    LOG = logger.getLogger(__name__)
except Exception:                                   # tests
    import logging
    LOG = logging.getLogger(__name__)

_PY_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "python"))
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)
import mdi_mode  # noqa: E402

POLL_MS = 100
GRACE_S = 3.0
SETTLED = 3                 # polls in a row at rest before it moves
JOINTS = (0, 1, 2)          # X Y Z. A homes in place
PARK_MDI = "o<park_after_job> call"


class Watcher:
    """Decides when to park. No Qt and no motion, so it can be tested on any PC."""

    def __init__(self):
        self.homed_now = set()      # joints seen homing since the last time all were homed
        self.waited = 0.0
        self.settled = 0

    def reset(self):
        self.__init__()

    def step(self, dt, homing, homed, ready):
        """True once, when the park move should be sent. homing/homed: per joint."""
        self.homed_now |= {j for j in JOINTS if homing[j]}
        if any(homing[j] for j in JOINTS) or not all(homed[j] for j in JOINTS):
            self.waited, self.settled = 0.0, 0
            return False
        if self.homed_now != set(JOINTS):
            self.homed_now = set()  # only some axes were homed again
            return False
        self.waited += dt
        self.settled = self.settled + 1 if ready else 0
        if self.settled >= SETTLED:
            self.reset()
            return True
        if self.waited > GRACE_S:
            self.reset()
        return False


class ParkAfterHome(QObject):
    def __init__(self, parent, stat, cmd):
        super(ParkAfterHome, self).__init__(parent)
        self.stat, self.cmd, self.watch = stat, cmd, Watcher()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(POLL_MS)

    def tick(self):
        s = self.stat
        try:
            s.poll()
            homing = [bool(s.joint[j]["homing"]) for j in JOINTS]
            on = s.task_state == linuxcnc.STATE_ON
            if not on:              # E-stop or machine off cancels it
                self.watch.reset()
                return
            ready = (s.interp_state == linuxcnc.INTERP_IDLE and bool(s.inpos)
                     and s.task_mode == linuxcnc.MODE_MANUAL)
            go = self.watch.step(POLL_MS / 1000.0, homing, s.homed, ready)
        except Exception as exc:
            LOG.debug("park_after_home: poll failed: %s", exc)
            return
        if not go:
            return
        LOG.info("park_after_home: all axes homed, parking")
        try:
            with mdi_mode.restoring(s, self.cmd):
                self.cmd.mode(linuxcnc.MODE_MDI)
                self.cmd.wait_complete(1.0)
                self.cmd.mdi(PARK_MDI)
        except Exception as exc:
            LOG.error("park_after_home: %s", exc)


def install(widget):
    """Start it if [DISPLAY]PARK_AFTER_HOME = 1. Returns it, or None."""
    ini = linuxcnc.ini(os.environ["INI_FILE_NAME"])
    if (ini.find("DISPLAY", "PARK_AFTER_HOME") or "0").strip() != "1":
        return None
    return ParkAfterHome(widget, linuxcnc.stat(), linuxcnc.command())
