"""python3 probe_basic/screen_load/test_screen_load.py     No LinuxCNC needed, only PyQt5 and QtPy."""
import csv
import gzip
import importlib.util
import logging
import os
import sys
import tempfile
import time
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from qtpy.QtCore import QObject, QTimer, Signal  # noqa: E402
from qtpy.QtWidgets import QApplication  # noqa: E402

# Importing the real qtpyvcp empties ~/qtpyvcp.log, also while Probe Basic is running (CLAUDE.md).
for name in ("qtpyvcp", "qtpyvcp.utilities", "qtpyvcp.utilities.logger"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["qtpyvcp.utilities"].logger = sys.modules["qtpyvcp.utilities.logger"]
sys.modules["qtpyvcp.utilities.logger"].getLogger = logging.getLogger

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("screen_load", os.path.join(HERE, "screen_load.py"))
sl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sl)
APP = QApplication.instance() or QApplication(sys.argv[:1])


class Chan(QObject):
    signal = Signal(object)


class Status(QObject):
    def __init__(self, ms=10):
        super().__init__()
        self.stat = types.SimpleNamespace(file="", interp_state=1, position=(1.0, 2.0), motion_line=5)
        self.channels = {"motion_line": Chan()}
        self.timer = QTimer()
        self.timer.timeout.connect(self._periodic)
        self.polls, self.timer_ms = 0, ms
        self.timer.start(ms)

    def _periodic(self):
        self.polls += 1
        self.stat.motion_line += 1
        self.channels["motion_line"].signal.emit(self.stat.motion_line)


class Plot:
    def __init__(self):
        self.n, self.draws, self._render_scheduled = 8, 0, False
        self.renderer_window = types.SimpleNamespace(GetMultiSamples=lambda: self.n, SetMultiSamples=lambda v: setattr(self, "n", v))

    def _render_now(self):
        self.draws += 1

    def _request_render(self):
        QTimer.singleShot(0, self._render_now)


class Edit(QObject):
    def __init__(self, st):
        super().__init__()
        self.lines = []
        st.channels["motion_line"].signal.connect(self.setCurrentLine)

    def setCurrentLine(self, n):
        self.lines.append(n)


def spin(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.001)


class Test(unittest.TestCase):
    def setUp(self):
        self.st = Status()
        self.plot, self.edit = Plot(), Edit(self.st)
        self.tmp = tempfile.TemporaryDirectory()
        sl.SLOT_S = 0.15

    def tearDown(self):
        self.st.timer.stop()
        self.tmp.cleanup()

    def make(self, **k):
        return sl.ScreenLoad(None, self.st, [self.plot], [self.edit], log_dir=self.tmp.name, **k)

    def test_settings(self):
        f = lambda d: (lambda sec, key: d.get(key))
        normal = dict(refresh_ms=75, smoothing=True, follow_ms=0, test=False)
        self.assertEqual(sl.settings(f({})), normal)
        self.assertEqual(sl.settings(f({"SCREEN_REFRESH_MS": "75", "BACKPLOT_SMOOTHING": "1", "GCODE_FOLLOW_MS": "0", "SCREEN_TEST": "0"})), normal)
        self.assertEqual(sl.settings(f({"SCREEN_REFRESH_MS": "abc", "GCODE_FOLLOW_MS": "-4", "BACKPLOT_SMOOTHING": "7"})), normal)
        self.assertEqual(sl.settings(f({"SCREEN_REFRESH_MS": "5"}))["refresh_ms"], 75)
        self.assertEqual(sl.settings(f({"SCREEN_REFRESH_MS": "200", "BACKPLOT_SMOOTHING": "0"})), dict(normal, refresh_ms=200, smoothing=False))

    def test_fix_settings(self):
        o = self.make(refresh_ms=20, smoothing=False, follow_ms=100)
        self.assertEqual((self.st.timer.interval(), self.plot.n), (20, 0))
        spin(0.55)
        self.assertLess(len(self.edit.lines), 8)                    # 27 without the limit
        self.st.timer.stop()
        spin(0.15)
        self.assertEqual(self.edit.lines[-1], self.st.stat.motion_line)     # the last line is always shown
        self.assertIsNone(o.arm)

    def test_idle_or_other_program_does_nothing(self):
        o = self.make(test=True)
        self.st.stat.file, self.st.stat.interp_state = "/x/real_part.ngc", 2
        spin(0.3)
        self.assertIsNone(o.arm)
        self.assertEqual((os.listdir(self.tmp.name), self.plot.n, self.st.timer.interval()), ([], 8, 10))
        self.assertGreater(len(self.edit.lines), 10)

    def test_run(self):
        o = self.make(test=True)
        self.st.stat.file, self.st.stat.interp_state = "/x/jump_test.ngc", 2
        seen = set()
        end = time.monotonic() + 2.2
        while time.monotonic() < end:
            spin(0.01)
            self.plot._request_render()
            seen.add((o.arm, self.st.timer.interval(), self.plot.n, o.draw, o.follow))
        self.assertEqual({a[0] for a in seen} - {None}, set(sl.ARMS))
        self.assertIn(("slow_110", 110, 8, True, True), seen)
        self.assertIn(("no_smoothing", 10, 0, True, True), seen)
        self.assertIn(("numbers_only", 10, 8, False, False), seen)
        self.st.stat.interp_state = 1
        spin(2.5)
        self.assertEqual((o.arm, self.st.timer.interval(), self.plot.n, o.draw, o.follow), (None, 10, 8, True, True))
        name, = os.listdir(self.tmp.name)
        with gzip.open(os.path.join(self.tmp.name, name), "rt") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(",".join(rows[0]), sl.HEAD)
        self.assertGreater(len(rows), 60)
        draws, lines = self.plot.draws, len(self.edit.lines)
        self.plot._request_render()
        spin(0.1)
        self.assertGreater(self.plot.draws, draws)
        self.assertGreater(len(self.edit.lines), lines)

    def test_unknown_backplot_is_left_alone(self):
        o = sl.ScreenLoad(None, self.st, [object()], [self.edit], test=True, log_dir=self.tmp.name)
        self.assertEqual(o.plots, [])


if __name__ == "__main__":
    unittest.main()
