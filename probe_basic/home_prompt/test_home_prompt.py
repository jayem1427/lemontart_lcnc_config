#!/usr/bin/env python3
"""Tests for HOME PROMPT (no LinuxCNC needed; Qt runs offscreen).

    python3 probe_basic/home_prompt/test_home_prompt.py
    python3 probe_basic/home_prompt/test_home_prompt.py --preview /tmp/home_prompt.png

--preview draws the dialog the way Probe Basic shows it (its stylesheet, 96 dpi)
to PATH, and to PATH_screen.png at full 1920x1080 scale next to a real tab.
"""

import logging
import os
import sys
import time
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_FONT_DPI", "96")          # the shop screen's dpi (offscreen is 100)

HERE = os.path.abspath(os.path.dirname(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Never load the real qtpyvcp logger here: on first use outside Probe Basic it
# runs initBaseLogger, which EMPTIES ~/qtpyvcp.log, the log of a Probe Basic that
# may be running (it did, 2026-12-27). Plain logging stands in for it.
if "qtpyvcp" not in sys.modules:
    _qv = types.ModuleType("qtpyvcp")
    _qvu = types.ModuleType("qtpyvcp.utilities")
    _qvl = types.ModuleType("qtpyvcp.utilities.logger")
    _qvl.getLogger = logging.getLogger
    _qvu.logger = _qvl
    _qv.utilities = _qvu
    sys.modules.update({"qtpyvcp": _qv, "qtpyvcp.utilities": _qvu, "qtpyvcp.utilities.logger": _qvl})

# Nor the real linuxcnc module: a real linuxcnc.stat() would attach to the
# LinuxCNC that runs the machine. This stand-in hands out the fakes below.
if "linuxcnc" not in sys.modules:
    _lc = types.ModuleType("linuxcnc")
    _lc.STATE_ESTOP, _lc.STATE_ESTOP_RESET, _lc.STATE_OFF, _lc.STATE_ON = 1, 2, 3, 4
    _lc.INTERP_IDLE, _lc.INTERP_READING, _lc.INTERP_PAUSED, _lc.INTERP_WAITING = 1, 2, 3, 4

    def _no_stat():
        raise RuntimeError("test: no real linuxcnc.stat()")

    def _no_ini(path):
        raise RuntimeError("test: no real linuxcnc.ini()")
    _lc.stat, _lc.ini = _no_stat, _no_ini
    sys.modules["linuxcnc"] = _lc
LC = sys.modules["linuxcnc"]

from qtpy.QtCore import QEvent, QPointF, QRect, Qt, qInstallMessageHandler  # noqa: E402
from qtpy.QtGui import (QColor, QFont, QFontDatabase, QKeyEvent, QMouseEvent, QPainter,  # noqa: E402
                        QPixmap)
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import QApplication, QDialog, QMainWindow  # noqa: E402

import home_prompt as hp  # noqa: E402


def _qt_messages(kind, context, text):
    """Drop the offscreen platform's 'This plugin does not support raise()'."""
    if "This plugin does not support" not in text:
        sys.stderr.write(text + "\n")


qInstallMessageHandler(_qt_messages)
logging.getLogger("home_prompt").setLevel(logging.ERROR)   # the tests check what it does, not its log
APP = QApplication.instance() or QApplication(sys.argv[:1])
if os.path.exists("/usr/share/fonts/truetype/BebasKai.ttf"):
    QFontDatabase.addApplicationFont("/usr/share/fonts/truetype/BebasKai.ttf")

STATE_OFF = 3
INTERP_READING, INTERP_PAUSED = 2, 3
MAX_JOINTS = 16
ORDER = "Z, then X, then Y"


class FakeStat:
    """The linuxcnc.stat fields HOME PROMPT reads."""

    def __init__(self, joints=4):
        self.joints = joints
        self.task_state = STATE_OFF
        self.estop = 0
        self.enabled = 0
        self.inpos = 1
        self.interp_state = hp.INTERP_IDLE
        self.homed = (0,) * MAX_JOINTS
        self.joint = [{"homing": 0} for _ in range(MAX_JOINTS)]

    def poll(self):
        pass

    def power(self, on):
        self.task_state = hp.STATE_ON if on else STATE_OFF
        self.enabled = 1 if on else 0

    def set_homed(self, flags):
        """True/False for every joint, or one flag per joint."""
        if isinstance(flags, bool):
            flags = (flags,) * self.joints
        self.homed = tuple(1 if f else 0 for f in flags) + (0,) * (MAX_JOINTS - len(flags))


class FakeIni:
    """linuxcnc.ini.find over a dict of sections."""

    def __init__(self, sections):
        self.sections = sections

    def find(self, section, key):
        return self.sections.get(section, {}).get(key)


# The rules of Probe Basic 0.6.6's probe_basic.qss that reach a QDialog and its buttons
PB_RULES = """
QDialog { background-color: #2e3436; border-color: black; border-style: solid;
          border-width: 2px; border-radius: 4px; }
QDialog QLabel { font: 12pt "Bebas Kai"; color: white; }
QPushButton { color: white; border-color: black; border-style: solid; border-radius: 5px;
    border-width: 2px; font-family: "Bebas Kai"; font-size: 15pt;
    background: qlineargradient(spread:pad, x1:0, y1:1, x2:0, y2:0, stop:0 rgba(213, 218, 216, 255),
        stop:0.169312 rgba(82, 82, 83, 255), stop:0.328042 rgba(72, 70, 73, 255),
        stop:0.492063 rgba(78, 77, 79, 255), stop:0.703704 rgba(72, 70, 73, 255),
        stop:0.86 rgba(82, 82, 83, 255), stop:1 rgba(213, 218, 216, 255)); }
QPushButton:disabled { border-color: gray; }
QPushButton:hover { background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
    stop: 0 #A19E9E, stop: 1.0 #5C5959); }
QPushButton:pressed { background: qlineargradient(spread:pad, x1:0, y1:0, x2:0, y2:1,
    stop:0 rgba(85, 85, 238, 255), stop:0.544974 rgba(90, 91, 239, 255), stop:1 rgba(126, 135, 243, 255)); }
"""

# The homing keys of ethercat_mill.ini on 2026-12-27
MILL_INI = {
    "KINS": {"KINEMATICS": "trivkins coordinates=XYZA", "JOINTS": "4"},
    "TRAJ": {"COORDINATES": "XYZA"},
    "JOINT_0": {"HOME_SEQUENCE": "1", "DRIVE_HOME_ENABLE": "1", "HOME_SEARCH_VEL": "0.0", "HOME_LATCH_VEL": "0.0"},
    "JOINT_1": {"HOME_SEQUENCE": "2", "DRIVE_HOME_ENABLE": "1", "HOME_SEARCH_VEL": "0.0", "HOME_LATCH_VEL": "0.0"},
    "JOINT_2": {"HOME_SEQUENCE": "0", "DRIVE_HOME_ENABLE": "1", "HOME_SEARCH_VEL": "0.0", "HOME_LATCH_VEL": "0.0"},
    "JOINT_3": {"HOME_SEQUENCE": "3", "DRIVE_HOME_ENABLE": "0", "HOME_SEARCH_VEL": "0.0", "HOME_LATCH_VEL": "0.0"},
}


class TextTests(unittest.TestCase):
    def test_mill_order(self):
        self.assertEqual(hp.homing_order(FakeIni(MILL_INI)), ORDER)
        self.assertEqual(hp.detail_text(ORDER), "Not homed yet. Homing moves Z, then X, then Y.")

    def test_switch_homing_and_shared_sequence(self):
        ini = {
            "KINS": {"KINEMATICS": "trivkins", "JOINTS": "3"},
            "TRAJ": {"COORDINATES": "X Y Z"},
            "JOINT_0": {"HOME_SEQUENCE": "1", "HOME_SEARCH_VEL": "20", "HOME_LATCH_VEL": "-2"},
            "JOINT_1": {"HOME_SEQUENCE": "-1", "HOME_SEARCH_VEL": "20", "HOME_LATCH_VEL": "-2"},
            "JOINT_2": {"HOME_SEQUENCE": "0", "HOME_SEARCH_VEL": "10", "HOME_LATCH_VEL": "1"},
        }
        self.assertEqual(hp.homing_order(FakeIni(ini)), "Z, then X and Y")

    def test_nothing_moves(self):
        ini = {"KINS": {"JOINTS": "1"}, "JOINT_0": {"HOME_SEQUENCE": "0"}}
        self.assertEqual(hp.detail_text(hp.homing_order(FakeIni(ini))), "Not homed yet.")

    def test_partly_homed_names_the_rest(self):
        self.assertEqual(hp.detail_text(ORDER, ["Y"]), "Y is not homed. Homing moves Z, then X, then Y.")
        self.assertEqual(hp.detail_text(ORDER, ["X", "Y"]),
                         "X and Y are not homed. Homing moves Z, then X, then Y.")
        self.assertEqual(hp.detail_text(ORDER, ["X", "Y", "A"]),
                         "X, Y and A are not homed. Homing moves Z, then X, then Y.")
        self.assertEqual(hp.detail_text("", ["A"]), "A is not homed.")


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.window = QMainWindow()
        self.window.setGeometry(40, 30, 720, 540)  # the offscreen screen is 800x600
        self.window.show()
        self.stat = FakeStat()
        self.calls = []
        self.prompt = self.make_prompt()
        self.answers = []
        self.prompt.dialog.answered.connect(self.answers.append)

    def make_prompt(self):
        prompt = hp.HomePrompt(self.window, self.stat, FakeIni(MILL_INI),
                               home_all=lambda: self.calls.append(1))
        prompt.timer.stop()                         # the tests call tick() themselves
        return prompt

    def tearDown(self):
        self.prompt.timer.stop()
        self.prompt.dialog.hide()
        self.window.close()
        self.window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def ticks(self, n=1):
        for _ in range(n):
            self.prompt.tick()

    def shown(self):
        """On screen and waiting for an answer (not just closing after a click)."""
        d = self.prompt.dialog
        return d.isVisible() and not d.closing()

    def switch_on(self):
        self.stat.power(True)
        self.ticks(hp.SETTLE_POLLS)

    def arm(self):
        """Skip the ARM_MS wait (test_buttons_arm_after_ARM_MS waits for real)."""
        self.prompt.dialog.arm_timer.stop()
        self.prompt.dialog._arm()

    def yes(self):
        self.arm()
        self.prompt.dialog.yes.click()

    def finish_closing(self):
        """Skip the CLOSE_MS after a click (test_double_click_... waits for real)."""
        d = self.prompt.dialog
        if d.close_timer.isActive():
            d.close_timer.stop()
            d.hide()

    @staticmethod
    def wait_until(cond, timeout=5.0):
        """Run Qt until cond() is true; seconds it took. Polls, so a slow machine can't flake it."""
        start = time.monotonic()
        while not cond() and time.monotonic() - start < timeout:
            QTest.qWait(10)
        return time.monotonic() - start

    def key(self, key, text=""):
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(self.prompt.dialog, QKeyEvent(kind, key, Qt.NoModifier, text))

    # ---- when it asks ----------------------------------------------------
    def test_off_never_asks(self):
        self.ticks(10)
        self.assertFalse(self.shown())

    def test_waits_for_drives_to_enable(self):
        self.stat.power(True)
        self.ticks(hp.SETTLE_POLLS - 1)
        self.assertFalse(self.shown())
        self.ticks(1)
        self.assertTrue(self.shown())

    def test_waits_for_motion_enabled(self):
        self.stat.task_state = hp.STATE_ON           # task on, motion not enabled yet
        self.ticks(5)
        self.assertFalse(self.shown())
        self.stat.enabled = 1
        self.ticks(hp.SETTLE_POLLS)
        self.assertTrue(self.shown())

    def test_homed_machine_is_not_asked(self):
        self.stat.set_homed(True)
        self.switch_on()
        self.assertFalse(self.shown())

    def test_not_homed_text(self):
        self.switch_on()
        self.assertEqual(self.prompt.dialog.title.text(), "Home the machine?")
        self.assertEqual(self.prompt.dialog.detail.text(), "Not homed yet. Homing moves Z, then X, then Y.")

    def test_aborted_homing_names_axes_and_yes_homes_all(self):
        self.stat.set_homed((0, 0, 1, 0))            # Z done, stopped during X
        self.switch_on()
        self.assertTrue(self.shown())
        self.assertEqual(self.prompt.dialog.detail.text(),
                         "X, Y and A are not homed. Homing moves Z, then X, then Y.")
        self.assertEqual(self.prompt.dialog.yes.text(), "Yes, home all axes")
        self.yes()
        self.assertEqual(self.calls, [1])            # home all, not just the rest: Z goes up first

    def test_one_unhomed_joint_asks(self):
        self.stat.set_homed((1, 1, 1, 0))
        self.switch_on()
        self.assertTrue(self.shown())
        self.assertEqual(self.prompt.dialog.detail.text(), "A is not homed. Homing moves Z, then X, then Y.")

    def test_text_follows_the_machine_each_time(self):
        self.stat.set_homed((0, 0, 1, 0))
        self.switch_on()
        self.arm()
        self.prompt.dialog.no.click()
        self.finish_closing()
        self.stat.power(False)
        self.stat.set_homed(False)
        self.ticks(1)
        self.switch_on()
        self.assertEqual(self.prompt.dialog.detail.text(), "Not homed yet. Homing moves Z, then X, then Y.")

    def test_busy_interpreter_waits(self):
        self.stat.interp_state = INTERP_READING      # MDI or program
        self.switch_on()
        self.assertFalse(self.shown())
        self.stat.interp_state = hp.INTERP_IDLE
        self.ticks(1)
        self.assertTrue(self.shown())

    def test_paused_program_waits(self):
        self.stat.interp_state = INTERP_PAUSED
        self.switch_on()
        self.ticks(5)
        self.assertFalse(self.shown())

    def test_jogging_waits(self):
        self.stat.inpos = 0                          # keyboard or pendant jog
        self.switch_on()
        self.ticks(5)
        self.assertFalse(self.shown())
        self.stat.inpos = 1
        self.ticks(1)
        self.assertTrue(self.shown())

    def test_waits_for_main_window(self):
        self.window.hide()                           # Probe Basic still starting up
        self.switch_on()
        self.ticks(5)
        self.assertFalse(self.shown())
        self.window.show()
        self.ticks(1)
        self.assertTrue(self.shown())

    def test_waits_for_another_dialog(self):
        other = QDialog(self.window)
        other.setWindowModality(Qt.ApplicationModal)
        other.show()
        try:
            self.switch_on()
            self.ticks(5)
            self.assertFalse(self.shown())
        finally:
            other.hide()
        self.ticks(1)
        self.assertTrue(self.shown())

    def test_restart_with_machine_already_on(self):
        self.prompt.dialog.hide()
        self.stat.power(True)
        self.prompt = self.make_prompt()             # Probe Basic starts with the machine on
        self.prompt.tick()
        self.assertFalse(self.prompt.dialog.isVisible())
        self.ticks(hp.SETTLE_POLLS - 1)
        self.assertTrue(self.prompt.dialog.isVisible())

    def test_rapid_on_off(self):
        for i in range(20):                          # never on for two polls in a row
            self.stat.power(i % 2 == 0)
            self.ticks(1)
        self.assertFalse(self.shown())
        self.switch_on()
        self.assertTrue(self.shown())
        self.stat.power(False)
        self.ticks(1)
        self.assertFalse(self.shown())
        self.switch_on()
        self.yes()
        self.assertEqual(self.calls, [1])

    def test_joint_count_unknown_is_ignored(self):
        self.stat.joints = 0                         # stat not filled in yet: all([]) is not "homed"
        self.switch_on()
        self.ticks(3)
        self.assertFalse(self.shown())
        self.stat.joints = 4
        self.ticks(hp.SETTLE_POLLS)
        self.assertTrue(self.shown())

    def test_broken_stat_is_ignored(self):
        class Broken(FakeStat):
            def poll(self):
                raise RuntimeError("emcStatusBuffer invalid")
        self.prompt.stat = Broken()
        self.ticks(5)
        self.assertFalse(self.shown())

    # ---- answers ---------------------------------------------------------
    def test_yes_homes_once(self):
        self.switch_on()
        self.yes()
        self.assertEqual(self.calls, [1])
        self.assertFalse(self.shown())
        self.ticks(20)                               # still unhomed while it homes
        self.assertFalse(self.shown())
        self.assertEqual(self.calls, [1])

    def test_no_does_not_home_and_does_not_nag(self):
        self.switch_on()
        self.arm()
        self.prompt.dialog.no.click()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.answers, [False])
        self.ticks(20)
        self.assertFalse(self.shown())

    def test_asks_again_after_off_and_on(self):
        self.switch_on()
        self.arm()
        self.prompt.dialog.no.click()
        self.finish_closing()
        self.stat.power(False)
        self.ticks(1)
        self.switch_on()
        self.assertTrue(self.shown())

    def test_escape_is_no(self):
        self.switch_on()
        self.key(Qt.Key_Escape)
        self.assertFalse(self.prompt.dialog.isVisible())     # at once: a key can't hit the screen behind
        self.assertEqual(self.calls, [])
        self.assertEqual(self.answers, [False])
        self.ticks(10)
        self.assertFalse(self.shown())

    def test_window_close_is_no(self):
        self.switch_on()
        self.prompt.dialog.close()                   # Alt+F4
        self.assertFalse(self.shown())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.answers, [False])

    def test_yes_after_machine_went_off_does_not_home(self):
        self.switch_on()
        self.stat.power(False)                       # no tick yet: dialog still up
        self.yes()
        self.assertEqual(self.calls, [])

    def test_yes_checks_again_before_homing(self):
        def homing():
            self.stat.joint[2]["homing"] = 1

        def busy():
            self.stat.interp_state = INTERP_READING

        def moving():
            self.stat.inpos = 0

        def homed():
            self.stat.set_homed(True)

        def estop():
            self.stat.estop = 1

        for change in (homing, busy, moving, homed, estop):
            with self.subTest(change.__name__):
                self.stat = FakeStat()
                self.prompt.dialog.hide()
                self.prompt = self.make_prompt()
                self.switch_on()
                self.assertTrue(self.shown())
                change()                             # between the last poll and the click
                self.yes()
                self.assertEqual(self.calls, [])

    def test_yes_with_unreadable_stat_does_not_home(self):
        self.switch_on()

        def broken():
            raise RuntimeError("emcStatusBuffer invalid")
        self.stat.poll = broken
        self.yes()
        self.assertEqual(self.calls, [])

    # ---- closing by itself -----------------------------------------------
    def test_estop_while_shown_closes_it(self):
        self.switch_on()
        self.stat.estop = 1
        self.ticks(1)
        self.assertFalse(self.shown())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.answers, [])           # closing by itself is not an answer

    def test_machine_off_while_shown_closes_it(self):
        self.switch_on()
        self.stat.power(False)
        self.ticks(1)
        self.assertFalse(self.shown())

    def test_homed_another_way_closes_it(self):
        self.switch_on()
        self.stat.set_homed(True)
        self.ticks(1)
        self.assertFalse(self.shown())

    def test_homing_started_elsewhere_closes_it_for_good(self):
        self.switch_on()
        self.stat.joint[2]["homing"] = 1             # REF ALL or the pendant
        self.ticks(1)
        self.assertFalse(self.shown())
        self.stat.joint[2]["homing"] = 0             # a poll between Z and X
        self.ticks(5)
        self.assertFalse(self.shown())

    def test_homing_before_it_asks_means_no_question(self):
        self.stat.power(True)
        self.ticks(1)
        self.stat.joint[2]["homing"] = 1
        self.ticks(1)
        self.stat.joint[2]["homing"] = 0             # gap between joints, still unhomed
        self.ticks(5)
        self.assertFalse(self.shown())

    def test_program_or_mdi_while_shown_closes_it(self):
        self.switch_on()
        self.stat.interp_state = INTERP_READING
        self.ticks(1)
        self.assertFalse(self.shown())
        self.stat.interp_state = hp.INTERP_IDLE
        self.ticks(5)
        self.assertFalse(self.shown())               # once per machine-on

    def test_pendant_jog_while_shown_keeps_it(self):
        self.switch_on()
        self.stat.inpos = 0
        self.ticks(3)
        self.assertTrue(self.shown())
        self.stat.inpos = 1
        self.yes()
        self.assertEqual(self.calls, [1])

    # ---- no accidents ----------------------------------------------------
    def test_keys_do_nothing(self):
        self.switch_on()
        self.arm()
        for key, text in ((Qt.Key_Return, "\r"), (Qt.Key_Enter, "\r"), (Qt.Key_Space, " "),
                          (Qt.Key_Y, "y"), (Qt.Key_N, "n"), (Qt.Key_H, "h")):
            self.key(key, text)
        self.assertTrue(self.shown())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.answers, [])

    def test_no_default_button_no_focus_no_mnemonics(self):
        self.switch_on()
        for btn in (self.prompt.dialog.yes, self.prompt.dialog.no):
            self.assertFalse(btn.isDefault())
            self.assertFalse(btn.autoDefault())
            self.assertEqual(btn.focusPolicy(), Qt.NoFocus)
            self.assertNotIn("&", btn.text())

    def test_clicks_ignored_until_armed(self):
        self.switch_on()
        d = self.prompt.dialog
        self.assertFalse(d.armed())
        d.yes.click()                                # a click meant for the screen behind
        d.no.click()
        self.assertTrue(self.shown())
        self.assertEqual(self.calls, [])
        self.arm()
        d.yes.click()
        self.assertEqual(self.calls, [1])

    def test_double_click_cannot_reach_the_screen_behind(self):
        self.switch_on()
        d = self.prompt.dialog
        self.arm()
        clicked = time.monotonic()
        d.yes.click()
        self.assertEqual(self.calls, [1])            # homes at once ...
        self.assertTrue(d.isVisible())               # ... but stays up for the second click
        self.assertTrue(d.closing())
        self.assertTrue(d.yes.isDown())              # showing which one was taken
        self.assertFalse(d.armed())
        d.yes.click()                                # the second click of a double-click
        d.no.click()
        self.key(Qt.Key_Escape)
        self.assertEqual(self.calls, [1])
        self.assertEqual(self.answers, [True])
        self.stat.joint[2]["homing"] = 1             # homing under way: the poll doesn't cut it short
        self.ticks(1)
        self.assertTrue(d.isVisible())
        self.wait_until(lambda: not d.isVisible())
        self.assertFalse(d.isVisible())
        self.assertGreaterEqual(time.monotonic() - clicked, 0.9 * hp.CLOSE_MS / 1000.0)
        self.assertFalse(d.yes.isDown())

    def test_machine_off_while_closing_then_on_asks_again(self):
        self.switch_on()
        self.arm()
        self.prompt.dialog.no.click()
        self.stat.power(False)
        self.ticks(1)
        self.stat.power(True)
        self.ticks(hp.SETTLE_POLLS)                  # still closing: waits for it
        self.assertFalse(self.shown())
        self.wait_until(lambda: not self.prompt.dialog.isVisible())
        self.ticks(1)
        self.assertTrue(self.shown())
        self.assertFalse(self.prompt.dialog.closing())

    def test_buttons_arm_after_ARM_MS(self):
        start = time.monotonic()
        self.switch_on()
        d = self.prompt.dialog
        self.assertFalse(d.armed())
        self.wait_until(d.armed)
        self.assertTrue(d.armed())
        self.assertGreaterEqual(time.monotonic() - start, 0.9 * hp.ARM_MS / 1000.0)
        self.stat.power(False)                       # shown again: waits again
        self.ticks(1)
        self.assertFalse(d.armed())
        self.switch_on()
        self.assertFalse(d.armed())

    # ---- look and place --------------------------------------------------
    def test_centred_over_window_and_follows_it(self):
        self.switch_on()
        d, w = self.prompt.dialog, self.window
        self.assertLessEqual(abs(d.frameGeometry().center().x() - w.frameGeometry().center().x()), 1)
        self.assertLessEqual(abs(d.frameGeometry().center().y() - w.frameGeometry().center().y()), 1)
        w.setGeometry(10, 10, 760, 400)
        QApplication.processEvents()
        self.assertLessEqual(abs(d.frameGeometry().center().x() - w.frameGeometry().center().x()), 1)
        self.assertLessEqual(abs(d.frameGeometry().center().y() - w.frameGeometry().center().y()), 1)

    def test_stays_on_screen(self):
        self.window.setGeometry(-500, -400, 720, 540)
        self.switch_on()
        avail = QApplication.primaryScreen().availableGeometry()
        self.assertTrue(avail.contains(self.prompt.dialog.frameGeometry()))

    def test_size_and_buttons(self):
        self.stat.set_homed((0, 0, 1, 0))            # the longest text
        self.switch_on()
        d = self.prompt.dialog
        self.assertEqual(d.yes.width(), d.no.width())
        self.assertLess(d.yes.x(), d.no.x())         # YES left, like RESUME in the tool change
        self.assertLessEqual(d.width(), 700)         # a dialog, not a banner, on 1920x1080
        self.assertGreaterEqual(d.detail.width(), d.detail.sizeHint().width())
        self.assertTrue(d.mask().isEmpty())          # a plain rectangle the compositor can shadow

    def test_probe_basic_stylesheet_does_not_leak_in(self):
        """Probe Basic styles every QDialog and QPushButton; ours must win in every state."""
        self.window.setStyleSheet(PB_RULES)
        self.switch_on()
        d = self.prompt.dialog
        QApplication.processEvents()

        def px(widget, x, y):
            img = widget.grab().toImage()
            return img.pixelColor(x if x >= 0 else img.width() + x, y if y >= 0 else img.height() + y)

        self.assertEqual(px(d, 0, 0).name(), "#000000")      # square corner, no 4 px radius
        self.assertEqual(px(d, -1, -1).name(), "#000000")
        self.assertEqual(px(d, 4, 4).name(), "#636666")
        for btn in (d.yes, d.no):                            # disarmed: no grey :disabled border
            self.assertEqual(px(btn, 0, btn.height() // 2).name(), "#000000")
        yes_top = px(d.yes, d.yes.width() // 2, 6)
        self.assertGreater(yes_top.green(), yes_top.red() + 60)
        no_top = px(d.no, d.no.width() // 2, 6).name()

        def hover(btn):
            btn.setAttribute(Qt.WA_UnderMouse, True)
            QApplication.sendEvent(btn, QMouseEvent(QEvent.MouseMove, QPointF(btn.rect().center()),
                                                    Qt.NoButton, Qt.NoButton, Qt.NoModifier))

        hover(d.no)                                          # mouse on NO while disarmed: no hover
        self.assertEqual(px(d.no, d.no.width() // 2, 6).name(), no_top)
        self.arm()                                           # armed: it lights up, YES unchanged
        self.assertNotEqual(px(d.no, d.no.width() // 2, 6).name(), no_top)
        self.assertEqual(px(d.yes, d.yes.width() // 2, 6).name(), yes_top.name())
        for btn in (d.yes, d.no):
            self.assertEqual(px(btn, 0, btn.height() // 2).name(), "#000000")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.window = QMainWindow()
        self.saved = (LC.ini, LC.stat, os.environ.get("INI_FILE_NAME"))
        os.environ["INI_FILE_NAME"] = "/nonexistent/test.ini"
        LC.stat = FakeStat

    def tearDown(self):
        LC.ini, LC.stat, ini_file = self.saved
        if ini_file is None:
            os.environ.pop("INI_FILE_NAME", None)
        else:
            os.environ["INI_FILE_NAME"] = ini_file
        self.window.deleteLater()

    def use_ini(self, display):
        sections = dict(MILL_INI, DISPLAY=display)
        LC.ini = lambda path: FakeIni(sections)

    def test_off(self):
        self.use_ini({"HOME_PROMPT": "0"})
        self.assertIsNone(hp.install(self.window))

    def test_on_by_default(self):
        self.use_ini({})
        prompt = hp.install(self.window)
        self.assertIsInstance(prompt, hp.HomePrompt)
        prompt.timer.stop()
        self.assertEqual(prompt.order, ORDER)
        self.assertIs(prompt.window, self.window)

    def test_failure_is_logged_not_raised(self):
        def missing(path):
            raise IOError("no ini")
        LC.ini = missing
        self.assertIsNone(hp.install(self.window))


# ---- preview ----------------------------------------------------------------
PB_QSS = "/usr/lib/python3/dist-packages/probe_basic/probe_basic.qss"
TAB_PNG = os.path.join(HERE, os.pardir, os.pardir, "docs", "assets", "readme", "tab_vise_zero.png")


def _face(window, homed, hover=None, down=None):
    """The dialog as it looks on screen, mouse on `hover`, `down` held down."""
    stat = FakeStat()
    stat.set_homed(homed)
    stat.power(True)
    prompt = hp.HomePrompt(window, stat, FakeIni(MILL_INI), home_all=lambda: None)
    prompt.timer.stop()
    for _ in range(hp.SETTLE_POLLS):
        prompt.tick()
    d = prompt.dialog
    d.arm_timer.stop()
    d._arm()
    if hover is not None:
        btn = getattr(d, hover)
        btn.setAttribute(Qt.WA_UnderMouse, True)
        QApplication.sendEvent(btn, QMouseEvent(QEvent.MouseMove, QPointF(btn.rect().center()),
                                                Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    if down is not None:
        getattr(d, down).setDown(True)
    APP.processEvents()
    img = d.grab().toImage()
    d.hide()
    prompt.deleteLater()
    return img


def preview(path):
    """Draw it like Probe Basic does: its stylesheet, BebasKai, 96 dpi."""
    if os.path.exists(PB_QSS):
        with open(PB_QSS) as fh:
            APP.setStyleSheet(fh.read())
    window = QMainWindow()
    window.setGeometry(0, 0, 800, 600)
    window.show()
    shots = [("AT MACHINE ON", _face(window, False)),
             ("AFTER AN ABORTED HOMING, MOUSE ON YES", _face(window, (0, 0, 1, 0), "yes")),
             ("MOUSE ON NO", _face(window, False, "no")),
             ("YES HELD DOWN", _face(window, False, "yes", "yes"))]
    pad, cap = 40, 30
    width = max(img.width() for _, img in shots) + 2 * pad
    height = sum(img.height() + cap + pad for _, img in shots) + pad
    canvas = QPixmap(width, height)
    canvas.fill(QColor("#2e3436"))
    p = QPainter(canvas)
    font = QFont("BebasKai")
    font.setPointSize(12)
    p.setFont(font)
    y = pad
    for caption, img in shots:
        p.setPen(QColor("#9a9e9f"))
        p.drawText(pad, y + 18, caption)
        p.drawImage(pad, y + cap, img)
        y += img.height() + cap + pad
    p.end()
    canvas.save(path)

    # Full scale on the 1920x1080 screen. A real tab (docs screenshot) sits where
    # Probe Basic's tab pages are: top left, under the menu and the tab bar, with
    # the 253 px side bar on its right and the 340 px control row under it.
    screen = QPixmap(1920, 1080)
    screen.fill(QColor("#2e3436"))
    p = QPainter(screen)
    if os.path.exists(TAB_PNG):
        p.drawPixmap(QRect(8, 70, 1645, 619), QPixmap(TAB_PNG))
    face = shots[0][1]
    p.drawImage((1920 - face.width()) // 2, (1080 - face.height()) // 2, face)
    p.end()
    root, ext = os.path.splitext(path)
    screen.save(root + "_screen" + (ext or ".png"))
    print("preview: %s and %s_screen%s (dialog %dx%d)" % (path, root, ext or ".png",
                                                        face.width(), face.height()))


if __name__ == "__main__":
    if "--preview" in sys.argv:
        preview(sys.argv[sys.argv.index("--preview") + 1])
        sys.exit(0)
    unittest.main()
