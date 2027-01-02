"""
SCREEN LOAD - makes Probe Basic's redraw lighter, and can test which part of it
delays the servo thread.

Why: while the machine moves, Probe Basic reads the status every 75 ms and then
redraws positions, backplot and G-code view on its one screen thread. In the
recordings of 2027-01-01 the EtherCAT frame leaves 0.1 to 0.4 ms late at exactly
those moments (logs/jobs/20270101_mill_session, section 1c).

Settings, all in [DISPLAY]. As shipped they change nothing and touch nothing:
  SCREEN_REFRESH_MS  = 75    how often the status is read and the numbers change
  BACKPLOT_SMOOTHING = 1     0 = no edge smoothing in the backplot (VTK's default is 8x)
  GCODE_FOLLOW_MS    = 0     highlight the running line at most this often (0 = every refresh)
  SCREEN_TEST        = 0     1 = during jump_test*.ngc only, switch parts of the
                             screen off and on every 4 s and write
                             logs/clunk/<stamp>_screen.csv.gz for scripts/screen_report.py
  FPS                        Probe Basic's own setting: backplot redraws per second, 30 if not set

Nothing here talks to LinuxCNC, HAL or the drives. It only changes what is drawn.
The position display, E-stop and every button stay live in every test step.

Started by user_tabs/shop_hub (REVERT: SCREEN LOAD).
"""

import gzip
import os
import random
import time

from qtpy.QtCore import QObject, QTimer

try:
    from qtpyvcp.utilities import logger
    LOG = logger.getLogger(__name__)
except Exception:                                   # tests without qtpyvcp
    import logging
    LOG = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "logs", "clunk"))
INTERP_IDLE = 1                                     # linuxcnc.INTERP_IDLE
SLOT_S = 4.0
SLOW_MS = 110
# what each test step leaves out: (refresh ms or None, backplot drawn, smoothing, line followed)
ARMS = {"as_is": (None, True, True, True),
        "slow_110": (SLOW_MS, True, True, True),
        "no_backplot": (None, False, True, True),
        "no_smoothing": (None, True, False, True),
        "no_follow": (None, True, True, False),
        "numbers_only": (None, False, True, False)}
HEAD = "mono_s,arm,slot,poll_ms,render_ms,follow_ms,busy_ms,x,y,line"


class ScreenLoad(QObject):
    def __init__(self, parent, status, backplots, editors, refresh_ms=0, smoothing=True,
                 follow_ms=0, test=False, log_dir=LOG_DIR):
        super(ScreenLoad, self).__init__(parent)
        self.st, self.editors, self.log_dir = status, editors, log_dir
        self.plots = [b for b in backplots if hasattr(b, "_render_now") and hasattr(b, "_request_render")]
        if len(self.plots) < len(backplots):
            LOG.warning("screen_load: this Probe Basic draws its backplot another way, left alone")
        self.follow_s, self.test = follow_ms / 1000.0, test
        if refresh_ms and refresh_ms != self.st.timer.interval():
            self.st.timer.setInterval(int(refresh_ms))
        self.base_ms = self.st.timer.interval()
        self.samples = [b.renderer_window.GetMultiSamples() for b in self.plots]
        self.smoothing = smoothing
        if not smoothing:
            self._set_smoothing(False)
        self.draw = self.follow = True
        self.arm, self.slot, self.slot_end, self.order, self.rows, self.idle_since = None, -1, 0.0, [], [], 0.0
        self.t_render = self.t_follow = 0.0
        self.rng = random.Random(1)
        if follow_ms or test:
            self._hook_follow()
        if test:
            self._hook_plots()
            self.st.timer.timeout.disconnect(self.st._periodic)
            self.st.timer.timeout.connect(self._periodic)

    # ---- the three parts of a redraw -------------------------------------------------
    def _set_smoothing(self, on):
        for b, n in zip(self.plots, self.samples):
            b.renderer_window.SetMultiSamples(n if on else 0)

    def _hook_plots(self):
        for b in self.plots:
            orig = b._render_now

            def draw(b=b, orig=orig):
                if not self.draw:
                    b._render_scheduled = False
                    return
                t = time.monotonic()
                orig()
                self.t_render += time.monotonic() - t
            b._render_now = draw

    def _hook_follow(self):
        chan = self.st.channels["motion_line"]
        self.line, self.last_follow = None, 0.0
        self.trail = QTimer(self)                   # so the last line is always shown in the end
        self.trail.setSingleShot(True)
        self.trail.timeout.connect(self._follow_now)
        for e in self.editors:
            chan.signal.disconnect(e.setCurrentLine)
        chan.signal.connect(self._line)

    def _line(self, line):
        self.line = line
        if not self.follow:
            return
        wait = self.last_follow + self.follow_s - time.monotonic()
        if wait <= 0:
            self._follow_now()
        elif not self.trail.isActive():
            self.trail.start(int(wait * 1000) + 1)

    def _follow_now(self):
        if self.line is None or not self.follow:
            return
        t = self.last_follow = time.monotonic()
        for e in self.editors:
            e.setCurrentLine(self.line)
        self.t_follow += time.monotonic() - t

    # ---- the test --------------------------------------------------------------------
    def _running(self):
        s = self.st.stat
        return (os.path.basename(s.file or "").startswith("jump_test")
                and s.interp_state != INTERP_IDLE)

    def _periodic(self):
        t0 = time.monotonic()
        self.t_render = self.t_follow = 0.0
        self.st._periodic()
        t1 = time.monotonic()
        try:
            if self._running():
                self.idle_since = 0.0
                if t0 >= self.slot_end:
                    self._next_slot(t0)
                p = self.st.stat.position
                row = [t0, self.arm, self.slot, (t1 - t0) * 1000, 0, 0, 0, p[0], p[1], self.st.stat.motion_line]
                self.rows.append(row)
                QTimer.singleShot(1, lambda: self._done(row, t0))      # runs after the repaints
            elif self.arm is not None:
                self.idle_since = self.idle_since or t0
                if t0 - self.idle_since > 2.0:
                    self.finish()
        except Exception as exc:                    # the test must never stop the screen
            LOG.warning("screen_load: test stopped: %s", exc)
            self.finish()
            self.test = False

    def _done(self, row, t0):
        row[4], row[5], row[6] = self.t_render * 1000, self.t_follow * 1000, (time.monotonic() - t0) * 1000

    def _next_slot(self, now):
        if not self.order:
            self.order = self.rng.sample(sorted(ARMS), len(ARMS))      # every round has every step once
        self._apply(self.order.pop())
        self.slot += 1
        self.slot_end = now + SLOT_S

    def _apply(self, arm):
        ms, self.draw, smooth, self.follow = ARMS[arm or "as_is"]
        self.arm = arm
        want = ms or self.base_ms
        if self.st.timer.interval() != want:
            self.st.timer.setInterval(want)
        self._set_smoothing(smooth and self.smoothing)

    def finish(self):
        """Everything back to normal, then write the file."""
        self._apply(None)
        self._follow_now()
        for b in self.plots:
            b._request_render()
        rows, self.rows, self.slot, self.slot_end, self.order, self.idle_since = self.rows, [], -1, 0.0, [], 0.0
        if not rows:
            return None
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            path = os.path.join(self.log_dir, time.strftime("%Y%m%d_%H%M%S") + "_screen.csv.gz")
            with gzip.open(path, "wt") as fh:
                fh.write(HEAD + "\n")
                for r in rows:
                    fh.write("%.6f,%s,%d,%.2f,%.2f,%.2f,%.2f,%.5f,%.5f,%d\n" % tuple(r))
            LOG.info("screen_load: wrote %s", path)
            return path
        except OSError as exc:
            LOG.warning("screen_load: could not write the test file: %s", exc)
            return None


def settings(find):
    """find(section, key) -> text or None. A bad number means the normal value."""
    def num(key, default, lo, hi):
        try:
            v = int(float(str(find("DISPLAY", key) or default).split("#")[0].strip()))
        except ValueError:
            LOG.warning("screen_load: %s is not a number, ignored", key)
            return default
        return v if v == default or lo <= v <= hi else default
    return dict(refresh_ms=num("SCREEN_REFRESH_MS", 75, 50, 500), smoothing=num("BACKPLOT_SMOOTHING", 1, 0, 1) == 1,
                follow_ms=num("GCODE_FOLLOW_MS", 0, 0, 2000), test=num("SCREEN_TEST", 0, 0, 1) == 1)


def install(widget):
    """Start it if a setting asks for it. Returns it, or None with everything left alone."""
    import linuxcnc
    from qtpy.QtWidgets import QApplication
    from qtpyvcp.plugins import getPlugin
    ini = linuxcnc.ini(os.environ["INI_FILE_NAME"])
    s = settings(ini.find)
    if s["refresh_ms"] == 75 and s["smoothing"] and not s["follow_ms"] and not s["test"]:
        return None
    every = QApplication.allWidgets()
    def named(cls):
        return [w for w in every if any(c.__name__ == cls for c in type(w).__mro__)]
    status = getPlugin("status")
    editors = [w for w in named("GcodeTextEdit")]
    obj = ScreenLoad(widget, status, named("VTKBackPlot"), editors, **s)
    LOG.info("screen_load: on, %s, %d backplot, %d G-code views", s, len(obj.plots), len(editors))
    return obj
