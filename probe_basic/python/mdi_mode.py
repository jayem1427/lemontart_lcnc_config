"""Put Manual mode back after a tab has used MDI (issue #78).

The tabs switch LinuxCNC to MDI to send commands. Left there, the jog buttons
look enabled but do nothing. Wrap every such use:

    with mdi_mode.restoring(stat, cmd):
        cmd.mode(linuxcnc.MODE_MDI)
        ...cmd.mdi(...)

After the outermost block ends, a QTimer waits until the MDI has really
finished and then returns to Manual, but only if the machine was in Manual
before and is still in MDI. Never switch modes while something executes:
a mode change aborts running motion (emcTaskSetMode -> emcTaskAbort).
"""

import logging
from contextlib import contextmanager

import linuxcnc

from qtpy.QtCore import QTimer

LOG = logging.getLogger(__name__)

POLL_MS = 100
SETTLE = 3          # idle polls in a row before switching; status can lag a command

# START REVERT: MDI MODE RESTORE (FIX 2026-12-31)  False = stay in MDI as before
RESTORE = True
# END REVERT: MDI MODE RESTORE


class _State(object):
    pending = False     # it was Manual before; put it back
    holds = 0           # tabs still inside restoring()
    quiet = 0
    timer = None
    cmd = None
    stat = None


_s = _State()


@contextmanager
def restoring(stat, cmd):
    """Remember the mode now; restore it after the MDI, on the error path too."""
    try:
        stat.poll()
        mode = stat.task_mode
    except Exception:
        mode = None
    if mode == linuxcnc.MODE_MANUAL:
        _s.pending = True
    elif mode != linuxcnc.MODE_MDI:
        _s.pending = False      # in MDI an earlier request may still be waiting: keep it
    _s.holds += 1
    try:
        yield
    finally:
        _s.holds -= 1
        _s.stat, _s.cmd, _s.quiet = stat, cmd, 0
        if RESTORE and _s.pending and not _s.holds:
            if _s.timer is None:
                _s.timer = QTimer()
                _s.timer.setInterval(POLL_MS)
                _s.timer.timeout.connect(tick)
            _s.timer.start()


def idle(stat):
    """Nothing executing: interpreter, motion queue and queued MDI all finished."""
    # FIX 2026-12-31: inpos stays True during a jog; only the velocity shows it
    return bool(stat.interp_state == linuxcnc.INTERP_IDLE and stat.inpos
                and abs(getattr(stat, "current_vel", 0.0)) < 1e-3
                and not stat.queue and not stat.queued_mdi_commands
                and stat.state != linuxcnc.RCS_EXEC)


def sync_params(stat, cmd):
    """Have LinuxCNC write linuxcnc.var now. True when it did.

    FIX 2026-12-31: task refuses the sync in Auto with an operator error, and it
    stays in Auto after a program. So switch to Manual first (aborts nothing and
    keeps the loaded program). Never while something executes, moves (jog) or is
    paused. Call it after a button press only: a timer must not change the mode,
    so it has to stay away while the mode is Auto.
    """
    try:
        stat.poll()
        if stat.estop or not idle(stat):
            return False
        if stat.task_mode == linuxcnc.MODE_AUTO:
            cmd.mode(linuxcnc.MODE_MANUAL)
            cmd.wait_complete(1.0)
            stat.poll()
            if stat.task_mode == linuxcnc.MODE_AUTO:
                return False
        cmd.task_plan_synch()
        return cmd.wait_complete(1.0) == linuxcnc.RCS_DONE
    except Exception as exc:
        LOG.warning("sync failed: %s", exc)
        return False


def _done():
    _s.pending = False
    if _s.timer is not None:
        _s.timer.stop()


def tick():
    if _s.holds or not _s.pending:
        return
    try:
        _s.stat.poll()
        if _s.stat.task_mode != linuxcnc.MODE_MDI:
            _done()             # someone else changed the mode: leave it
            return
        if not idle(_s.stat):
            _s.quiet = 0
            return
        _s.quiet += 1
        if _s.quiet < SETTLE:
            return
        _done()
        _s.cmd.mode(linuxcnc.MODE_MANUAL)
    except Exception:
        _s.quiet = 0
