"""
VISE ZERO - guided probing of the vise zero on the zero-point plate.

Finds X0 Y0 Z0 for a self-centering vise that drops onto the plate, and saves
it in the fixture "LEFT 52MM PLATE, H67 JAWS ALONG Y" (#5590-#5592, see
hub_tabs/teach_points/points.py and docs/VISE_ZERO.md).

  1  JAW TOP     empty vise, probe the top of a jaw            -> Z0
  2  BLOCK       clamp a 1-2-3 block, probe its center         -> X Y (first)
  3  TURN 180    turn the vise half a turn on the plate with
                 the block still clamped, probe it again       -> X Y (second)
  4  RESULT      zero = mean of the two centers; half their difference is how
                 far the block sat from the middle (it cancels out)

The probing is two macros: o<vise_zero_jaw_z> and o<vise_zero_block>, which
runs Probe Basic's own ridge probes in measure-only mode. They only move in
G38 probing moves and the ridge macros' own positioning, and change no offset.
Results come back through #4901-#4905 in linuxcnc.var. Nothing is saved until
SAVE, which asks first.

Pictures: images/*.png (720x400, tools/vise_render/make_zero_images.py). Each
step shows its own set, changing every few seconds; while a block probe runs it
steps through the four touches (block_<side>_a/b). A missing picture just
shows its name.
"""

import json
import os
import sys

import linuxcnc

from qtpy import uic
from qtpy.QtCore import Qt, QTimer
from qtpy.QtGui import QFontDatabase, QPixmap
from qtpy.QtWidgets import (QDoubleSpinBox, QAbstractSpinBox, QFrame, QGridLayout, QHBoxLayout,
                            QLabel, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from qtpyvcp.utilities import logger

_PY_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       os.pardir, os.pardir, "python"))
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)
import mdi_mode  # noqa: E402

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
VAR_FILE = os.path.join(CONFIG_DIR, "linuxcnc.var")
IMG_DIR = os.path.join(HERE, "images")
PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"

FIXTURE_NAME = "LEFT 52MM PLATE, H67 JAWS ALONG Y"
FIXTURE = 5590                      # #5590 X, #5591 Y, #5592 Z
P_JAW_Z, P_X1, P_Y1, P_X2, P_Y2 = 4901, 4902, 4903, 4904, 4905
P_HINT_X, P_HINT_Y, P_MODE, P_MAX_Z = 3028, 3029, 3030, 3020
HINT_MARGIN = 2.0                   # mm added to the block size for the ridge probe's hint
WARN_OFFSET = 0.5                   # mm: block further off-center than this gets a note
PROBE_TOOL = 99
SIDES = ("Xneg", "Xpos", "Yneg", "Ypos")     # touch order of probe_ridge_x then probe_ridge_y
PIC_MS, PROBE_PIC_MS = 3000, 1500
# FIX 2026-12-31: probe parameters still to put back after a block probe, kept
# outside the repo so an E-stop followed by a GUI restart does not lose them.
RESTORE_FILE = os.path.expanduser("~/.cache/lemontart_vise_zero_restore.json")
RESTORE_MS = 1000

# (key, title, picture, what to do)
STEPS = (
    ("jaw", "1  JAW TOP", ("jaw_z",),
     "EMPTY VISE ON THE PLATE.  JOG THE PROBE OVER THE TOP OF A JAW, ABOUT 5 MM ABOVE IT."),
    ("a", "2  BLOCK", ("clamp_block", "probe_a"),
     "CLAMP THE 1-2-3 BLOCK, LONG SIDE ALONG THE JAWS, AND TORQUE THE VISE TO SPEC.  "
     "JOG THE PROBE OVER THE MIDDLE OF THE BLOCK, LESS THAN {maxz:g} MM ABOVE IT."),
    ("b", "3  TURN 180", ("rotate",),
     "LIFT THE VISE, TURN IT HALF A TURN, SEAT IT AGAIN.  DO NOT TOUCH THE BLOCK.  "
     "JOG THE PROBE OVER THE MIDDLE OF THE BLOCK, LESS THAN {maxz:g} MM ABOVE IT."),
    ("done", "4  RESULT", ("done",),
     "CHECK THE NUMBERS, THEN SAVE.  USE IT FROM TEACH POINTS: H67 LEFT, SET G5x."),
)


def read_var():
    out = {}
    try:
        with open(VAR_FILE, "r", encoding="utf-8") as fh:
            for line in fh:
                p = line.split()
                if len(p) >= 2:
                    try:
                        out[int(p[0])] = float(p[1])
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def load_restore():
    try:
        with open(RESTORE_FILE, "r", encoding="utf-8") as fh:
            return {int(n): float(val) for n, val in json.load(fh).items()} or None
    except (OSError, ValueError, AttributeError):
        return None


def store_restore(values):
    """Write the marker, or remove it when values is None."""
    try:
        if values is None:
            if os.path.exists(RESTORE_FILE):
                os.remove(RESTORE_FILE)
            return
        os.makedirs(os.path.dirname(RESTORE_FILE), exist_ok=True)
        tmp = RESTORE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(values, fh)
        os.replace(tmp, RESTORE_FILE)
    except OSError as exc:
        LOG.warning("vise_zero: %s: %s", RESTORE_FILE, exc)


def result(v):
    """Zero and block offsets from the wizard values, or None while incomplete."""
    if not all(abs(v.get(n, 0.0)) > 1e-6 for n in (P_JAW_Z, P_X1, P_Y1, P_X2, P_Y2)):
        return None
    return dict(x=(v[P_X1] + v[P_X2]) / 2.0, y=(v[P_Y1] + v[P_Y2]) / 2.0, z=v[P_JAW_Z],
                dx=(v[P_X1] - v[P_X2]) / 2.0, dy=(v[P_Y1] - v[P_Y2]) / 2.0)


class UserTab(QWidget):
    def __init__(self, parent=None):
        super(UserTab, self).__init__(parent)
        uic.loadUi(os.path.join(HERE, "vise_zero.ui"), self)
        self.setObjectName("VISEZERO")
        if os.path.exists(PB_FONT_PATH):
            QFontDatabase.addApplicationFont(PB_FONT_PATH)
        try:
            with open(os.path.join(HERE, "vise_zero.qss"), "r", encoding="utf-8") as fh:
                self.setStyleSheet(fh.read())
        except OSError as exc:
            LOG.warning("vise_zero: no stylesheet: %s", exc)
        self.setAttribute(Qt.WA_StyledBackground, True)
        try:
            self._stat = linuxcnc.stat()
        except Exception as exc:
            LOG.warning("vise_zero: no linuxcnc stat: %s", exc)
            self._stat = None
        self._cmd = None
        self._vars = read_var()
        self._pending = None        # step key while a probe runs
        self._restore = load_restore()      # probe params still to put back
        self._still = None          # position at the last restore tick
        self._msg = ""
        self._pics = {}             # file name -> QPixmap (or None when missing)
        self._frame = 0
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._watch)
        self._pic_timer = QTimer(self)
        self._pic_timer.timeout.connect(self._next_frame)
        self._restore_timer = QTimer(self)
        self._restore_timer.setInterval(RESTORE_MS)
        self._restore_timer.timeout.connect(self._restore_tick)
        if self._restore:
            self._restore_timer.start()
        self._build_ui()
        self._show()

    # ------------------------------------------------------------------ UI
    def _label(self, text, name, wrap=False):
        lbl = QLabel(text)
        lbl.setObjectName(name)
        lbl.setWordWrap(wrap)
        return lbl

    def _panel(self, title):
        panel = QFrame()
        panel.setObjectName("panel")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._label(title, "panelTitle"))
        body = QVBoxLayout()
        body.setContentsMargins(12, 10, 12, 12)
        body.setSpacing(8)
        outer.addLayout(body, 1)
        return panel, body

    def _spin(self, value):
        spin = QDoubleSpinBox()
        spin.setRange(5.0, 300.0)
        spin.setDecimals(2)
        spin.setValue(value)
        spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        spin.setFixedSize(110, 36)
        return spin

    def _build_ui(self):
        root = self.layout()
        cols = QHBoxLayout()
        cols.setSpacing(8)

        left, ll = self._panel("VISE ZERO  -  " + FIXTURE_NAME)
        left.setFixedWidth(700)
        self.stepName, self.stepValue = {}, {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(0)
        for row, (key, title, _img, _text) in enumerate(STEPS):
            name = self._label(title, "stepName")
            value = self._label("", "stepValue")
            value.setTextFormat(Qt.RichText)
            name.setMinimumHeight(40)
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            self.stepName[key], self.stepValue[key] = name, value
        grid.setColumnStretch(1, 1)
        ll.addLayout(grid)

        sizes = QHBoxLayout()
        sizes.setSpacing(8)
        sizes.addWidget(self._label("BLOCK ACROSS JAWS (X)", "fieldLabel"))
        self.spnX = self._spin(25.4)
        sizes.addWidget(self.spnX)
        sizes.addSpacing(12)
        sizes.addWidget(self._label("ALONG JAWS (Y)", "fieldLabel"))
        self.spnY = self._spin(76.2)
        sizes.addWidget(self.spnY)
        sizes.addStretch(1)
        ll.addLayout(sizes)

        self.lblDo = self._label("", "lblDo", wrap=True)
        self.lblDo.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        ll.addWidget(self.lblDo, 1)
        self.lblStatus = self._label("", "lblStatus", wrap=True)
        ll.addWidget(self.lblStatus)

        acts = QHBoxLayout()
        acts.setSpacing(8)
        self.btnGo = QPushButton("PROBE")
        self.btnGo.setObjectName("btnGo")
        self.btnGo.setMinimumHeight(72)
        self.btnGo.clicked.connect(lambda *_: self._on_go())
        self.btnRestart = QPushButton("START OVER")
        self.btnRestart.setMinimumHeight(72)
        self.btnRestart.clicked.connect(lambda *_: self._on_restart())
        acts.addWidget(self.btnGo, 3)
        acts.addWidget(self.btnRestart, 1)
        ll.addLayout(acts)
        cols.addWidget(left)

        right, rl = self._panel("")
        self.picTitle = right.findChild(QLabel, "panelTitle")
        self.pic = QLabel()
        self.pic.setObjectName("pic")
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        rl.addWidget(self.pic, 1)
        cols.addWidget(right, 1)
        root.addLayout(cols, 1)

    # --------------------------------------------------------------- state
    def _step(self):
        """Index into STEPS of the step to do next."""
        v = self._vars
        if abs(v.get(P_JAW_Z, 0.0)) < 1e-6:
            return 0
        if abs(v.get(P_X1, 0.0)) < 1e-6 or abs(v.get(P_Y1, 0.0)) < 1e-6:
            return 1
        if abs(v.get(P_X2, 0.0)) < 1e-6 or abs(v.get(P_Y2, 0.0)) < 1e-6:
            return 2
        return 3

    @staticmethod
    def _xyz(**kw):
        return "&nbsp;&nbsp;&nbsp;".join(
            "<span style='color:#babdb6'>{}</span>&nbsp;{:.3f}".format(k.upper(), val)
            for k, val in kw.items())

    def _show(self):
        step = self._step()
        v = {n: self._vars.get(n, 0.0) for n in (P_JAW_Z, P_X1, P_Y1, P_X2, P_Y2)}
        res = result(v)
        texts = {
            "jaw": self._xyz(z=v[P_JAW_Z]) if step > 0 else "",
            "a": self._xyz(x=v[P_X1], y=v[P_Y1]) if step > 1 else "",
            "b": self._xyz(x=v[P_X2], y=v[P_Y2]) if step > 2 else "",
            "done": self._xyz(x=res["x"], y=res["y"], z=res["z"]) if res else "",
        }
        for i, (key, _title, _img, _text) in enumerate(STEPS):
            state = "now" if i == step else ("done" if i < step else "todo")
            for w in (self.stepName[key], self.stepValue[key]):
                if w.property("state") != state:
                    w.setProperty("state", state)
                    w.style().unpolish(w)
                    w.style().polish(w)
            self.stepValue[key].setText(texts[key] or ("—" if i > step else ""))
        key, title, img, text = STEPS[step]
        text = text.format(maxz=self._vars.get(P_MAX_Z, 5.0))
        if res:
            off = max(abs(res["dx"]), abs(res["dy"]))
            text = ("BLOCK SAT {:+.3f} IN X AND {:+.3f} IN Y FROM THE MIDDLE (CANCELLED BY THE TURN).  "
                    .format(res["dx"], res["dy"]) + text)
            if off > WARN_OFFSET:
                text = "THAT IS A LOT: CHECK THE VISE SEATED BOTH TIMES.  " + text
        self.lblDo.setText(text)
        self.lblStatus.setText(self._msg)
        self.btnGo.setText({0: "PROBE JAW TOP", 1: "PROBE BLOCK", 2: "PROBE BLOCK AGAIN",
                            3: "SAVE TO FIXTURE"}[step])
        self.btnGo.setEnabled(self._pending is None)
        self.picTitle.setText(title.split("  ", 1)[1] if step < 3 else "RESULT")
        self._frames = self._frame_list(step)
        self._frame %= len(self._frames)
        interval = PROBE_PIC_MS if self._pending else PIC_MS
        if len(self._frames) > 1:
            if not self._pic_timer.isActive() or self._pic_timer.interval() != interval:
                self._pic_timer.start(interval)
        else:
            self._pic_timer.stop()
        self._draw_pic()

    def _frame_list(self, step):
        if self._pending in ("a", "b"):
            return ["block_{}_{}".format(side, self._pending) for side in SIDES]
        return list(STEPS[step][2])

    def _next_frame(self):
        self._frame = (self._frame + 1) % max(1, len(self._frames))
        self._draw_pic()

    def _pixmap(self, name):
        if name not in self._pics:
            pm = QPixmap(os.path.join(IMG_DIR, name + ".png"))
            self._pics[name] = None if pm.isNull() else pm
        return self._pics[name]

    def _draw_pic(self):
        name = self._frames[self._frame]
        pm = self._pixmap(name)
        if pm is None:
            self.pic.setText("PICTURE PENDING\n{}.png".format(name))
        else:
            self.pic.setPixmap(pm.scaled(max(self.pic.width(), 300), max(self.pic.height(), 200),
                                         Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, ev):
        super(UserTab, self).resizeEvent(ev)
        self._show()

    def showEvent(self, ev):
        super(UserTab, self).showEvent(ev)
        if self._pending is None:
            self._vars = read_var()
            self._show()

    def _say(self, text):
        self._msg = text
        self._show()

    # ------------------------------------------------------------- actions
    def _ready(self, probe=True):
        if self._stat is None:
            return "LINUXCNC UNAVAILABLE"
        try:
            self._stat.poll()
        except Exception:
            return "LINUXCNC UNAVAILABLE"
        if self._stat.estop:
            return "E-STOP"
        if not self._stat.enabled:
            return "MACHINE OFF"
        if not all(self._stat.homed[:3]):
            return "HOME X Y Z FIRST"
        if self._pending or self._stat.interp_state != linuxcnc.INTERP_IDLE:
            return "MACHINE BUSY"
        if probe and int(self._stat.tool_in_spindle) != PROBE_TOOL:
            return "LOAD THE TOUCH PROBE (T{})".format(PROBE_TOOL)
        if probe and self._stat.probe_val:
            return "THE PROBE IS ALREADY TRIGGERED"
        return ""

    def _mdi(self, *lines):
        if self._cmd is None:
            self._cmd = linuxcnc.command()
        with mdi_mode.restoring(self._stat, self._cmd):
            self._cmd.mode(linuxcnc.MODE_MDI)
            self._cmd.wait_complete(1.0)
            for line in lines[:-1]:
                self._cmd.mdi(line)
                self._cmd.wait_complete(2.0)
            self._cmd.mdi(lines[-1])

    def _apply_restore(self):
        """FIX 2026-12-31: put #3028-#3030 back. Kept and retried until it worked,
        so an E-stop cannot leave Probe Basic in measure-only mode (#3030 = 1)."""
        if not self._restore:
            return
        try:
            self._stat.poll()
            if (self._stat.estop or not self._stat.enabled
                    or self._stat.interp_state != linuxcnc.INTERP_IDLE):
                return
            # FIX 2026-12-31: a timer never takes the machine out of Auto; wait
            if self._stat.task_mode == linuxcnc.MODE_AUTO:
                return
            if not self._sync():
                return              # a stale file could read 0 and lose the restore
            # not 1 any more: the macro never set it, or the operator has since
            if int(round(self._vars.get(P_MODE, 0.0))) == 1:
                self._mdi(*["#{}={:.6f}".format(n, val) for n, val in sorted(self._restore.items())])
                self._cmd.wait_complete(2.0)
                self._sync()
                if any(abs(self._vars.get(n, 0.0) - val) > 1e-4 for n, val in self._restore.items()):
                    return
        except Exception as exc:
            LOG.warning("vise_zero: could not restore probe params: %s", exc)
            return
        self._restore = None
        store_restore(None)
        self._restore_timer.stop()

    def _restore_tick(self):
        """Deferred restore. Only when nothing moves: entering MDI aborts a jog."""
        if self._pending:
            return
        try:
            self._stat.poll()
            now = tuple(round(float(v), 2) for v in self._stat.actual_position[:3])
            still, self._still = now == self._still and bool(self._stat.inpos), now
        except Exception:
            return
        if still:
            self._apply_restore()

    def _sync(self):
        """Re-read the var file, after asking LinuxCNC to write it. True when it did."""
        written = False
        try:
            if self._cmd is None:
                self._cmd = linuxcnc.command()
            written = mdi_mode.sync_params(self._stat, self._cmd)   # FIX 2026-12-31: leaves Auto first
        except Exception as exc:
            LOG.warning("vise_zero: sync failed: %s", exc)
        self._vars = read_var()
        return written

    def _ask(self, title, text):
        box = QMessageBox(QMessageBox.Question, title, text,
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return box.exec_() == QMessageBox.Yes

    def _on_go(self):
        step = self._step()
        why = self._ready(probe=step < 3)
        if why:
            self._say("BLOCKED: " + why)
            return
        try:
            if step == 0:
                self._mdi("o<vise_zero_jaw_z> call")
                self._pending = "jaw"
            elif step in (1, 2):
                self._sync()        # so the values put back afterwards are the current ones
                # a restore still waiting holds the operator's values: keep those
                if not (self._restore and int(round(self._vars.get(P_MODE, 0.0))) == 1):
                    self._restore = {n: self._vars.get(n, 0.0) for n in (P_HINT_X, P_HINT_Y, P_MODE)}
                store_restore(self._restore)
                self._restore_timer.start()
                self._mdi("o<vise_zero_block> call [{}] [{:.3f}] [{:.3f}]".format(
                    step, self.spnX.value() + HINT_MARGIN, self.spnY.value() + HINT_MARGIN))
                self._pending = "a" if step == 1 else "b"
            else:
                self._save()
                return
        except Exception as exc:
            LOG.error("vise_zero: probe start failed: %s", exc)
            self._say("FAILED: {}".format(exc))
            return
        self._frame = 0
        self._say("PROBING ...  FEED HOLD OR ESC STOPS IT")
        self._timer.start()

    def _watch(self):
        try:
            self._stat.poll()
        except Exception:
            return
        if self._stat.interp_state != linuxcnc.INTERP_IDLE:
            return
        self._timer.stop()
        key = self._pending
        self._pending = None
        self._frame = 0
        before = self._step()
        self._apply_restore()
        self._sync()
        if self._step() == before:
            self._say("PROBE DID NOT FINISH - SEE THE LINUXCNC MESSAGE, THEN TRY AGAIN")
            return
        msg = "DONE"
        if key in ("a", "b"):
            msg = "BLOCK CENTER FOUND"
        self._say(msg)

    def _save(self):
        res = result(self._vars)
        if not self._ask("SAVE VISE ZERO", "Save X {:.3f}  Y {:.3f}  Z {:.3f} (machine mm) as\n{}?\n\n"
                         "This replaces the saved point. No work offset is changed.".format(
                             res["x"], res["y"], res["z"], FIXTURE_NAME)):
            return
        # FIX 2026-12-31: re-check after the dialog
        why = self._ready(probe=False)
        if not why and result(self._vars) != res:
            why = "THE PROBED VALUES CHANGED - PRESS IT AGAIN"
        if why:
            self._say("BLOCKED: " + why)
            return
        try:
            self._mdi("#{}={:.6f}".format(FIXTURE, res["x"]), "#{}={:.6f}".format(FIXTURE + 1, res["y"]),
                      "#{}={:.6f}".format(FIXTURE + 2, res["z"]))
            self._cmd.wait_complete(2.0)
        except Exception as exc:
            self._say("SAVE FAILED: {}".format(exc))
            return
        self._sync()
        ok = abs(self._vars.get(FIXTURE, 0.0) - res["x"]) < 1e-4
        self._say("SAVED TO THE FIXTURE.  TEACH POINTS: H67 LEFT, SET G5x" if ok else "SAVE DID NOT STICK - PRESS IT AGAIN")

    def _on_restart(self):
        why = self._ready(probe=False)
        if why:
            self._say("BLOCKED: " + why)
            return
        if self._step() > 0 and not self._ask("START OVER", "Clear the probed values and start at step 1?\n\n"
                                              "The saved fixture is not touched."):
            return
        why = self._ready(probe=False)      # FIX 2026-12-31: re-check after the dialog
        if why:
            self._say("BLOCKED: " + why)
            return
        try:
            self._mdi(*["#{}=0".format(n) for n in (P_JAW_Z, P_X1, P_Y1, P_X2, P_Y2)])
            self._cmd.wait_complete(2.0)
        except Exception as exc:
            self._say("FAILED: {}".format(exc))
            return
        self._sync()
        self._say("")
