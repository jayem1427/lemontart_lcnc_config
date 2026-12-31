"""
HOME PROMPT - asks "HOME THE MACHINE?" with YES / NO when the machine is
switched on and not every joint is homed (2026-12-27).

- YES runs Probe Basic's own REF ALL (qtpyvcp machine.home.all). It homes every
  joint in the [JOINT_n]HOME_SEQUENCE order, Z, then X, then Y (A homes in
  place), also the ones already homed, so Z always goes up first.
- NO, Esc or Alt+F4 close it. It asks again the next time the machine is
  switched on unhomed.
- After an aborted homing it names the axes that are not homed
  ("X and Y are not homed."). YES still homes all of them.
- It only asks when nothing else is going on: machine on for 0.5 s (drives
  enabled), no program, MDI or pause, no axis moving (jog, pendant), no homing,
  Probe Basic's window on screen and no other dialog open. It asks once per
  machine-on.
- It closes itself on machine off or E-stop, when homing starts some other way
  (REF ALL, pendant), when every joint is homed, and when a program or MDI
  starts.
- Hard to hit by accident: no default button and no keyboard focus, so Enter
  and Space do nothing. Both buttons ignore clicks for the first 0.6 s on
  screen, so a click meant for the screen behind can't land on YES. After a
  click it stays 0.4 s with that button held down, so the second click of a
  double-click can't land on a Probe Basic button behind it. YES checks the
  machine again (on, idle, still, not homing) before it homes.
- Polls linuxcnc.stat four times a second, like WCS GUARD.

Started by user_tabs/shop_hub (REVERT: HOME PROMPT). Off: [DISPLAY]HOME_PROMPT = 0.
Docs: docs/PROBE_BASIC_UI.md#home-prompt
Tests: python3 probe_basic/home_prompt/test_home_prompt.py (--preview PATH draws it)
"""

import os
from types import SimpleNamespace

from qtpy.QtCore import QEvent, QObject, Qt, QTimer, Signal
from qtpy.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow, QPushButton,
                            QVBoxLayout)

try:
    from qtpyvcp.utilities import logger
    LOG = logger.getLogger(__name__)
except Exception:                                   # offscreen preview / tests
    import logging
    LOG = logging.getLogger(__name__)

try:
    import linuxcnc
    STATE_ON = linuxcnc.STATE_ON
    INTERP_IDLE = linuxcnc.INTERP_IDLE
except Exception:                                   # tests without LinuxCNC
    STATE_ON, INTERP_IDLE = 4, 1

POLL_MS = 250
SETTLE_POLLS = 2                                    # on for 2 polls (0.5 s) before asking
ARM_MS = 600                                        # buttons ignore clicks this long after it appears
CLOSE_MS = 400                                      # stays this long after a click (Qt's double-click
                                                    # time), so a 2nd click can't hit the screen behind

# The house panel look (vise_stop.qss, vise_zero.qss): flat #636666, 2 px black
# border, BebasKai in pt like the rest of Probe Basic, gradients only on the
# buttons. YES is the green of the tool-change RESUME button, NO the house grey
# button with Probe Basic's own hover. No :disabled rules on purpose: while the
# buttons wait out ARM_MS they look the same, they just don't take clicks.
# Square corners: the window is a plain rectangle so xfwm4's compositor can put
# its shadow under it, and a radius (Probe Basic's QDialog rule has 4 px) would
# leave grey specks in the corners of a frameless window.
STYLE = """
QDialog#homePrompt {
    background: #636666;
    border: 2px solid #000000;
    border-radius: 0px;
}
QLabel { background: transparent; border: none; }
QLabel#homePromptTitle { color: #ffffff; font: 26pt "BebasKai"; }
QLabel#homePromptDetail { color: #d3d7cf; font: 16pt "BebasKai"; }
QPushButton {
    color: #ffffff;
    font: 18pt "BebasKai";
    border: 2px solid #000000;
    border-radius: 5px;
    min-height: 56px;
    min-width: 240px;
    padding: 0 16px;
}
QPushButton#homePromptYes {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5cb85c, stop:1 #3d8b3d);
}
QPushButton#homePromptYes:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #6cc76c, stop:1 #469e46);
}
QPushButton#homePromptYes:pressed { background: #449d44; }
QPushButton#homePromptNo {
    background: qlineargradient(spread:pad, x1:0, y1:1, x2:0, y2:0,
        stop:0 rgba(46, 52, 54, 255), stop:0.5 rgba(82, 82, 83, 255),
        stop:0.86 rgba(82, 82, 83, 255), stop:1 rgba(213, 218, 216, 255));
}
QPushButton#homePromptNo:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #a19e9e, stop:1 #5c5959);
}
QPushButton#homePromptNo:pressed {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5a5f61, stop:1 #2e3436);
}
"""


def _coordinates(ini):
    """Axis letter per joint: trivkins coordinates=, else [TRAJ]COORDINATES."""
    kins = ini.find("KINS", "KINEMATICS") or ""
    for word in kins.split():
        if word.lower().startswith("coordinates="):
            return word.split("=", 1)[1].strip().upper()
    coords = "".join((ini.find("TRAJ", "COORDINATES") or "").split()).upper()
    return coords or "XYZABCUVW"


def _number(ini, section, key):
    try:
        return float(ini.find(section, key) or 0)
    except ValueError:
        return 0.0


def _letter(letters, joint):
    return letters[joint] if joint < len(letters) else "J%d" % joint


def _and(words):
    """['X', 'Y', 'A'] -> 'X, Y and A'."""
    if len(words) < 2:
        return "".join(words)
    return "%s and %s" % (", ".join(words[:-1]), words[-1])


def homing_order(ini):
    """'Z, then X, then Y' from [JOINT_n]HOME_SEQUENCE.

    Joints that home in place (no drive homing, search and latch velocity 0)
    are left out: they do not move. Joints with the same sequence number are
    joined with "and".
    """
    try:
        joints = int(ini.find("KINS", "JOINTS") or 0)
    except ValueError:
        joints = 0
    letters = _coordinates(ini)
    groups = {}
    for j in range(joints):
        section = "JOINT_%d" % j
        raw = (ini.find(section, "HOME_SEQUENCE") or "").strip()
        if not raw:
            continue
        try:
            seq = abs(int(float(raw)))
        except ValueError:
            continue
        moves = (_number(ini, section, "DRIVE_HOME_ENABLE") != 0
                 or _number(ini, section, "HOME_SEARCH_VEL") != 0
                 or _number(ini, section, "HOME_LATCH_VEL") != 0)
        if not moves:
            continue
        groups.setdefault(seq, []).append(_letter(letters, j))
    return ", then ".join(" and ".join(groups[k]) for k in sorted(groups))


def detail_text(order, unhomed=None):
    """The line under the question.

    order: homing_order(); unhomed: letters of the joints that are not homed,
    or None when none is homed (the normal case at power on).
    """
    if unhomed:
        state = "%s %s not homed." % (_and(unhomed), "is" if len(unhomed) == 1 else "are")
    else:
        state = "Not homed yet."
    if order:
        return "%s Homing moves %s." % (state, order)
    return state


class PromptDialog(QDialog):
    """The question. Emits answered(True) for YES, answered(False) for NO, Esc or close."""

    answered = Signal(bool)

    def __init__(self, parent, detail=""):
        super(PromptDialog, self).__init__(
            parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setObjectName("homePrompt")
        self.setWindowTitle("Home the machine?")
        self.setWindowModality(Qt.ApplicationModal)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(STYLE)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 20)
        lay.setSpacing(0)
        self.title = QLabel("Home the machine?")
        self.title.setObjectName("homePromptTitle")
        self.detail = QLabel(detail)
        self.detail.setObjectName("homePromptDetail")
        for lbl in (self.title, self.detail):
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setTextFormat(Qt.PlainText)
            lay.addWidget(lbl)
        lay.addSpacing(14)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.yes = QPushButton("Yes, home all axes")
        self.yes.setObjectName("homePromptYes")
        self.no = QPushButton("No, not now")
        self.no.setObjectName("homePromptNo")
        for btn in (self.yes, self.no):              # YES left like RESUME in the tool change
            btn.setAutoDefault(False)               # Enter must never start homing
            btn.setDefault(False)
            btn.setFocusPolicy(Qt.NoFocus)          # nor Space
            row.addWidget(btn, 1)
        lay.addLayout(row)
        self.yes.clicked.connect(lambda: self._clicked(True))
        self.no.clicked.connect(lambda: self._clicked(False))

        # Disabled = no clicks; the look stays the same (see STYLE).
        self.arm_timer = QTimer(self)
        self.arm_timer.setSingleShot(True)
        self.arm_timer.timeout.connect(self._arm)
        self.close_timer = QTimer(self)
        self.close_timer.setSingleShot(True)
        self.close_timer.timeout.connect(self.hide)
        self._closing = False
        self._arm(False)

    def set_detail(self, text):
        self.detail.setText(text)

    def armed(self):
        return self.yes.isEnabled()

    def closing(self):
        """Answered by a click, on screen for CLOSE_MS more."""
        return self._closing

    def _arm(self, on=True):
        for btn in (self.yes, self.no):
            btn.setEnabled(on)

    def _reset(self):
        self.arm_timer.stop()
        self.close_timer.stop()
        self._closing = False
        self._arm(False)
        for btn in (self.yes, self.no):
            btn.setDown(False)

    def showEvent(self, event):
        self._reset()
        self.arm_timer.start(ARM_MS)
        super(PromptDialog, self).showEvent(event)

    def hideEvent(self, event):
        self._reset()
        super(PromptDialog, self).hideEvent(event)

    def _clicked(self, yes):
        """Answer at once, close CLOSE_MS later with that button held down."""
        if self._closing:
            return
        self._closing = True
        self._arm(False)                            # first: disabling releases a down button
        (self.yes if yes else self.no).setDown(True)
        self.close_timer.start(CLOSE_MS)
        self.answered.emit(yes)

    def reject(self):
        """Esc: NO, closed at once (a key can't land on the screen behind)."""
        if not self._closing:
            self.hide()
            self.answered.emit(False)

    def closeEvent(self, event):
        """Window manager close (Alt+F4): same as Esc."""
        event.ignore()
        self.reject()


class HomePrompt(QObject):
    """Watches linuxcnc.stat and asks once per machine-on when the machine is not homed."""

    def __init__(self, window, stat, ini=None, home_all=None, poll_ms=POLL_MS):
        super(HomePrompt, self).__init__(window)
        self.window = window
        self.stat = stat
        self.home_all = home_all or _home_all
        self.order = homing_order(ini) if ini is not None else ""
        self.letters = _coordinates(ini) if ini is not None else "XYZABCUVW"
        self.dialog = PromptDialog(window, detail_text(self.order))
        self.dialog.answered.connect(self._on_answer)
        self._on_polls = 0          # consecutive polls with the machine on
        self._asked = False         # asked, or nothing to ask, since the machine came on
        if window is not None:
            window.installEventFilter(self)          # keep it centred if the window moves

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(poll_ms)

    # ---- machine state ---------------------------------------------------
    def _read(self):
        """One stat poll, or None while the joint count isn't known yet."""
        s = self.stat
        s.poll()
        joints = int(s.joints)
        if joints <= 0:
            return None
        homed = tuple(bool(s.homed[j]) for j in range(joints))
        return SimpleNamespace(
            on=s.task_state == STATE_ON and not s.estop and bool(s.enabled),
            homed=homed,
            all_homed=all(homed),
            homing=any(s.joint[j]["homing"] for j in range(joints)),
            idle=s.interp_state == INTERP_IDLE,
            still=bool(s.inpos))

    def tick(self):
        try:
            st = self._read()
        except Exception as exc:
            LOG.debug("home_prompt: stat poll failed: %s", exc)
            return
        if st is None:
            return

        if not st.on:
            self._on_polls = 0
            self._asked = False
            self._dismiss()
            return
        self._on_polls += 1
        if st.all_homed or st.homing:
            # Homed, or homing under way (REF ALL, pendant): nothing to ask until
            # the next machine-on, even if a poll lands between two joints.
            self._asked = True
            self._dismiss()
            return
        if not st.idle:
            self._dismiss()
            return
        if self._asked or self._on_polls < SETTLE_POLLS or not st.still or not self._can_show():
            return
        self._asked = True
        unhomed = None
        if any(st.homed):
            unhomed = []
            for j, done in enumerate(st.homed):
                letter = _letter(self.letters, j)
                if not done and letter not in unhomed:
                    unhomed.append(letter)
        self.dialog.set_detail(detail_text(self.order, unhomed))
        self._show()

    def _why_not_home(self):
        """Re-check just before homing; '' when it is fine to home."""
        try:
            st = self._read()
        except Exception as exc:
            return "the machine state can't be read (%s)" % exc
        if st is None:
            return "the machine state can't be read"
        if not st.on:
            return "the machine is off now"
        if st.homing:
            return "homing has started already"
        if st.all_homed:
            return "it is homed already"
        if not st.idle:
            return "a program or MDI is running"
        if not st.still:
            return "an axis is moving"
        return ""

    # ---- dialog ----------------------------------------------------------
    def _can_show(self):
        win = self.window
        if win is not None and (not win.isVisible() or win.isMinimized()):
            return False                            # Probe Basic still starting up
        if self.dialog.isVisible():
            return False                            # last answer still closing
        return QApplication.activeModalWidget() is None   # no other dialog open

    def _place(self):
        """Centre over Probe Basic's window, kept on the screen."""
        d = self.dialog
        win = self.window
        if win is not None and win.isVisible():
            area = win.frameGeometry()
        else:
            area = QApplication.primaryScreen().availableGeometry()
        screen = QApplication.screenAt(area.center()) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        x = area.x() + (area.width() - d.width()) // 2
        y = area.y() + (area.height() - d.height()) // 2
        x = max(avail.left(), min(x, avail.left() + avail.width() - d.width()))
        y = max(avail.top(), min(y, avail.top() + avail.height() - d.height()))
        d.move(x, y)

    def _show(self):
        d = self.dialog
        d.adjustSize()
        self._place()
        d.show()
        d.raise_()
        d.activateWindow()
        LOG.info("home_prompt: machine on and not homed, asking (%s)", d.detail.text())

    def _dismiss(self):
        d = self.dialog
        if d.isVisible() and not d.closing():       # an answered one finishes its CLOSE_MS
            d.hide()

    def eventFilter(self, obj, event):
        if (obj is self.window and event.type() in (QEvent.Move, QEvent.Resize)
                and self.dialog.isVisible()):
            self._place()
        return False

    def _on_answer(self, yes):
        if not yes:
            LOG.info("home_prompt: NO")
            return
        why = self._why_not_home()
        if why:
            LOG.warning("home_prompt: YES, but %s; not homing", why)
            return
        LOG.info("home_prompt: YES, homing all joints")
        try:
            self.home_all()
        except Exception as exc:
            LOG.error("home_prompt: home all failed: %s", exc)


def _home_all():
    """Exactly what Probe Basic's REF ALL button runs."""
    from qtpyvcp.actions.machine_actions import home
    home.all()


def _main_window(widget):
    win = widget.window() if widget is not None else None
    if isinstance(win, QMainWindow):
        return win
    for top in QApplication.topLevelWidgets():
        if isinstance(top, QMainWindow):
            return top
    return win


def install(widget):
    """Start the prompt on the main window that holds `widget`; returns it, or None."""
    try:
        import linuxcnc
        ini = linuxcnc.ini(os.environ["INI_FILE_NAME"])
        if (ini.find("DISPLAY", "HOME_PROMPT") or "1").strip() == "0":
            LOG.info("home_prompt: off ([DISPLAY]HOME_PROMPT = 0)")
            return None
        win = _main_window(widget)
        if win is None:
            LOG.warning("home_prompt: main window not found")
            return None
        return HomePrompt(win, linuxcnc.stat(), ini)
    except Exception as exc:
        LOG.warning("home_prompt: not started: %s", exc)
        return None
