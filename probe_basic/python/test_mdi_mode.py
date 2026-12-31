"""Tests for mdi_mode and the tab guards around it. Offscreen, no LinuxCNC.

    QT_QPA_PLATFORM=offscreen python3 probe_basic/python/test_mdi_mode.py

Needs PyQt5. LinuxCNC and QtPyVCP are faked by scripts/_render_stubs.py.
"""

import importlib.util
import os
import sys
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
PB = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(os.path.dirname(PB), "scripts"))

try:
    import qtpy  # noqa: F401
except ImportError:     # plain PyQt5: stand in for qtpy
    from PyQt5 import QtCore, QtGui, QtWidgets, uic
    QtCore.Signal = QtCore.pyqtSignal
    shim = types.ModuleType("qtpy")
    shim.QtCore, shim.QtGui, shim.QtWidgets, shim.uic = QtCore, QtGui, QtWidgets, uic
    sys.modules.update({"qtpy": shim, "qtpy.QtCore": QtCore, "qtpy.QtGui": QtGui,
                        "qtpy.QtWidgets": QtWidgets, "qtpy.uic": uic})

import _render_stubs as rs  # noqa: E402

rs.install_modules()
import linuxcnc  # noqa: E402
from qtpy.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])
TMP = tempfile.mkdtemp(prefix="tabs_test_")

M = {}              # the fake machine
SENT = []
ON_SYNC = []        # callables run by task_plan_synch


def reset(**kw):
    M.clear()
    M.update(task_mode=linuxcnc.MODE_MANUAL, interp_state=linuxcnc.INTERP_IDLE, inpos=True,
             queue=0, queued_mdi_commands=0, state=linuxcnc.RCS_DONE, estop=0, enabled=True,
             homed=(1,) * 9, tool_in_spindle=3, g5x_index=1,
             actual_position=(10.0, 20.0, 0.0) + (0.0,) * 6,
             g5x_offset=(10.0, 20.0, -100.0) + (0.0,) * 6)
    M.update(kw)
    del SENT[:]
    del ON_SYNC[:]


class Command(object):
    def mode(self, m):
        SENT.append(("mode", m))
        M["task_mode"] = m

    def mdi(self, line):
        SENT.append(("mdi", line))

    def wait_complete(self, *a):
        return linuxcnc.RCS_DONE

    def task_plan_synch(self):
        for fn in ON_SYNC:
            fn()

    def abort(self):
        pass


linuxcnc.command = Command
rs.STAT_HOOKS.append(lambda s: [setattr(s, k, v) for k, v in M.items()])


def mdis():
    return [line for kind, line in SENT if kind == "mdi"]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(PB, path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_var(values):
    path = os.path.join(TMP, "linuxcnc.var")
    with open(path, "w") as fh:
        fh.write("".join("%d\t%f\n" % kv for kv in sorted(values.items())))
    return path


class ModeRestore(unittest.TestCase):
    def setUp(self):
        reset()
        import mdi_mode
        self.m = mdi_mode
        mdi_mode._done()
        mdi_mode._s.holds = 0
        self.stat, self.cmd = linuxcnc.stat(), Command()

    def use(self):
        with self.m.restoring(self.stat, self.cmd):
            self.cmd.mode(linuxcnc.MODE_MDI)
            self.cmd.mdi("M9")

    def ticks(self, n=None):
        for _ in range(n or self.m.SETTLE):
            self.m.tick()

    def test_restores_after_settle(self):
        self.use()
        self.ticks(self.m.SETTLE - 1)
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI)
        self.ticks(1)
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MANUAL)

    def test_never_while_something_executes(self):
        self.use()
        for busy in (dict(interp_state=linuxcnc.INTERP_READING), dict(queue=1), dict(inpos=False),
                     dict(queued_mdi_commands=1), dict(state=linuxcnc.RCS_EXEC)):
            saved = dict((k, M[k]) for k in busy)
            M.update(busy)
            self.ticks(10)
            self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI, busy)
            M.update(saved)
        self.ticks()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MANUAL)

    def test_overlapping_requests_keep_manual(self):
        self.use()
        self.ticks(1)
        self.use()      # second request while the machine already reads MDI
        self.ticks()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MANUAL)

    def test_not_while_a_tab_is_still_sending(self):
        with self.m.restoring(self.stat, self.cmd):
            self.cmd.mode(linuxcnc.MODE_MDI)
            self.ticks(10)
            self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI)

    def test_stays_in_mdi_if_it_was_mdi(self):
        M["task_mode"] = linuxcnc.MODE_MDI
        self.use()
        self.ticks()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI)

    def test_leaves_a_later_mode_change_alone(self):
        self.use()
        M["task_mode"] = linuxcnc.MODE_AUTO
        self.ticks()
        M["task_mode"] = linuxcnc.MODE_MDI
        self.ticks()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI)

    def test_error_path(self):
        with self.assertRaises(RuntimeError):
            with self.m.restoring(self.stat, self.cmd):
                self.cmd.mode(linuxcnc.MODE_MDI)
                raise RuntimeError("mdi failed")
        self.ticks()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MANUAL)


class TeachPoints(unittest.TestCase):
    """G54 was just re-probed: LinuxCNC has Z -100, the var file still says -150."""

    VAR = {3014: 99, 5220: 1, 5221: 10, 5222: 20, 5223: -150}

    def setUp(self):
        reset()
        self.tp = load("hub_tabs/teach_points/teach_points.py", "tp_under_test")
        self.tp.points.VAR_FILE = write_var(self.VAR)
        self.tab = self.tp.UserTab()
        self.tab._select([r for r in self.tab._rows if r.point["name"] == "G54"][0])
        self.tab._ask = lambda *a: True
        self.length = self.tab._tool()[1]
        del SENT[:]

    def synced(self):
        ON_SYNC.append(lambda: write_var({**self.VAR, 5223: M["g5x_offset"][2]}))

    def test_unverifiable_offset_is_refused(self):
        self.tab._on_z()        # the sync writes nothing
        self.assertEqual(mdis(), [])

    def test_uses_the_live_offset(self):
        self.synced()
        self.tab._on_z()
        self.assertEqual(mdis(), ["o<teach_go_z> call [{:.4f}]".format(-100 + self.length)])

    def test_jog_while_dialog_open_is_refused(self):
        self.synced()

        def ask(*_):
            M["actual_position"] = (200.0, 100.0, 0.0) + (0.0,) * 6
            return True
        self.tab._ask = ask
        self.tab._on_z()
        self.assertEqual(mdis(), [])

    def test_offset_changed_while_dialog_open_is_refused(self):
        self.synced()

        def ask(*_):
            M["g5x_offset"] = (10.0, 20.0, -120.0) + (0.0,) * 6
            return True
        self.tab._ask = ask
        self.tab._on_z()
        self.assertEqual(mdis(), [])


class OtherTabs(unittest.TestCase):
    def test_tab_returns_to_manual(self):
        reset()
        import mdi_mode
        mdi_mode._done()
        tab = load("user_tabs/vise_stop/vise_stop.py", "vs_under_test3").UserTab()
        tab._retract()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MDI)
        for _ in range(mdi_mode.SETTLE):
            mdi_mode.tick()
        self.assertEqual(M["task_mode"], linuxcnc.MODE_MANUAL)

    def test_vise_stop_aborted_descent_is_not_at_stop(self):
        reset()
        tab = load("user_tabs/vise_stop/vise_stop.py", "vs_under_test2").UserTab()
        tab._expect_z, tab._pending = -120.0, "go"
        M["actual_position"] = (0.0, 0.0, -60.0) + (0.0,) * 6
        tab._poll()
        self.assertIn("STOPPED BEFORE", tab.lblStatus.text())

    def test_vise_stop_retract_needs_homing(self):
        reset()
        tab = load("user_tabs/vise_stop/vise_stop.py", "vs_under_test").UserTab()
        M.update(homed=(0,) * 9)
        tab._retract()
        self.assertEqual(mdis(), [])

    def test_vise_zero_restores_after_estop(self):
        reset(tool_in_spindle=99, probe_val=0)
        vz = load("user_tabs/vise_zero/vise_zero.py", "vz_under_test")
        vz.RESTORE_FILE = os.path.join(TMP, "restore.json")
        values = {3028: 50.8, 3029: 50.8, 3030: 0, 4901: -96.5}
        vz.VAR_FILE = write_var(values)
        tab = vz.UserTab()
        tab._on_go()
        write_var({**values, 3030: 1})   # the macro set it
        M.update(estop=1, enabled=False)
        del SENT[:]
        tab._watch()
        self.assertEqual(mdis(), [])
        M.update(estop=0, enabled=True)
        # a new GUI picks the restore up too
        tab2 = vz.UserTab()
        ON_SYNC.append(lambda: write_var({**values, 3030: 0})
                       if "#3030=0.000000" in mdis() else None)
        tab2._restore_tick()
        tab2._restore_tick()
        self.assertIn("#3030=0.000000", mdis())
        self.assertFalse(os.path.exists(vz.RESTORE_FILE))

    def test_laser_refuses_nested_action(self):
        reset()
        ls = load("user_tabs/laser_setter/laser_setter.py", "ls_under_test")
        tab = ls.UserTab()
        tab._write_var_params = lambda u: True
        M.update(interp_state=linuxcnc.INTERP_READING, task_mode=linuxcnc.MODE_MDI)
        tab.leBeamWidth.setText("-0.5")
        tab._on_beam_width_edited()
        self.assertEqual(SENT, [])

    def test_laser_rejects_absurd_beam_width(self):
        reset()
        ls = load("user_tabs/laser_setter/laser_setter.py", "ls_under_test2")
        tab = ls.UserTab()
        tab._write_var_params = lambda u: True
        tab.leMasterPin.setText("6")
        tab._last_raw_diam_mm = 3.0
        tab._calibrate_beam_width()
        self.assertEqual(SENT, [])


if __name__ == "__main__":
    unittest.main()
