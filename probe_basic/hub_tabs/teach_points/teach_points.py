"""
TEACH POINTS - every taught position on the mill on one page.

Shows each point's current value, the code it lives in (a #param in
linuxcnc.var, an INI key or a macro constant) and how to teach it. Nothing here
changes a value.

GO XY (points with an XY spot): tap once, the button turns to CONFIRM for 3 s,
tap again to move. It runs o<teach_go_xy>: G53 Z0 (top of travel) first, then a
G53 rapid in X and Y only. Z is never sent down. Refused unless the machine is
on, X Y Z are homed, LinuxCNC is idle and the target is inside the soft limits.

The list itself is points.py in this folder, which also generates
docs/TEACH_POINTS.md, so the tab and the doc cannot drift apart.

Values come from linuxcnc.var on disk. LinuxCNC only writes that file when the
interpreter syncs: on a mode change (Manual / MDI / Auto), on abort or E-stop,
and on exit. So a value taught by an MDI macro can be a mode change behind.
REFRESH asks LinuxCNC to sync first (only when it is idle), then re-reads the
file. The active work offset is read live.
"""

import importlib.util
import os

import linuxcnc

from qtpy import uic
from qtpy.QtCore import Qt, QTimer
from qtpy.QtGui import QFontDatabase
from qtpy.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                            QScrollArea, QVBoxLayout, QWidget)

from qtpyvcp.utilities import logger

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"
POLL_MS = 2000
CONFIRM_MS = 3000

_spec = importlib.util.spec_from_file_location("teach_points_data", os.path.join(HERE, "points.py"))
points = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(points)

# Three columns: machine + tool change | probe + laser + vise stop | work offsets.
COLUMNS = (("MACHINE", "TOOL CHANGE (G53 MM)"),
           ("PROBE (T99)", "LASER SETTER (G53 MM)", "VISE STOP"),
           ("WORK OFFSETS (G53 MM)",))
COLUMN_STRETCH = (30, 33, 22)
WCS_NOTE = "GREEN = ACTIVE.  TEACH: PROBE SCREEN, SET Z OR G10 L2.  GO XY GOES TO X0 Y0 OF THAT OFFSET"


class UserTab(QWidget):
    def __init__(self, parent=None):
        super(UserTab, self).__init__(parent)
        uic.loadUi(os.path.join(HERE, "teach_points.ui"), self)
        self.setObjectName("TEACH")
        if os.path.exists(PB_FONT_PATH):
            QFontDatabase.addApplicationFont(PB_FONT_PATH)
        try:
            with open(os.path.join(HERE, "teach_points.qss"), "r", encoding="utf-8") as fh:
                self.setStyleSheet(fh.read())
        except OSError as exc:
            LOG.warning("teach_points: no stylesheet: %s", exc)
        self.setAttribute(Qt.WA_StyledBackground, True)

        try:
            self._stat = linuxcnc.stat()
        except Exception as exc:
            LOG.warning("teach_points: no linuxcnc stat: %s", exc)
            self._stat = None
        self._cmd = None
        self._ctx = points.Context()
        self._rows = []          # (point, name label, value label, GO button or None)
        self._armed = None       # GO button waiting for its confirm tap
        self._moving = None      # point name while its GO XY runs
        self._msg = ""
        self._mtime = None
        self._build_ui()
        self._refresh(force=True)

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

        self._disarm_timer = QTimer(self)
        self._disarm_timer.setSingleShot(True)
        self._disarm_timer.timeout.connect(self._disarm)
        self._move_timer = QTimer(self)      # watches a running GO XY
        self._move_timer.setInterval(200)
        self._move_timer.timeout.connect(self._watch_move)

    # ------------------------------------------------------------------ UI
    def _label(self, text, name, wrap=False):
        lbl = QLabel(text)
        lbl.setObjectName(name)
        lbl.setWordWrap(wrap)
        return lbl

    def _panel(self, title, pts, note=None):
        """One group. Per point: NAME  VALUE  [GO XY], and under it, small,
        the code it lives in and how to teach it (when there is a note
        for the whole group instead, the second line is left out)."""
        panel = QFrame()
        panel.setObjectName("panel")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 6)
        outer.setSpacing(2)
        outer.addWidget(self._label(title, "panelTitle"))
        if note:
            outer.addWidget(self._label(note, "panelNote", wrap=True))
        grid = QGridLayout()
        grid.setContentsMargins(12, 4, 10, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(1)
        row = 0
        for p in pts:
            name = self._label(p["name"], "ptName")
            value = self._label("", "ptValue", wrap=True)
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            go = None
            if "goto" in p:
                go = QPushButton("GO XY")
                go.setObjectName("btnGo")
                go.setFocusPolicy(Qt.NoFocus)
                go.clicked.connect(lambda *_, pt=p, b=go: self._on_go(pt, b))
                grid.addWidget(go, row, 2, Qt.AlignRight)
            self._rows.append((p, name, value, go))
            row += 1
            if not note:
                meta = self._label("{}   ·   {}".format(p["codes"], p["teach"]), "ptMeta", wrap=True)
                meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
                grid.addWidget(meta, row, 0, 1, 3)
                grid.setRowMinimumHeight(row, 0)
                row += 1
                if p is not pts[-1]:
                    grid.setRowMinimumHeight(row, 6)
                    row += 1
        grid.setColumnStretch(1, 1)
        outer.addLayout(grid)
        return panel

    def _build_ui(self):
        root = self.layout()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("scrollBody")
        cols = QHBoxLayout(body)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(8)
        groups = dict(points.groups())
        for titles, stretch in zip(COLUMNS, COLUMN_STRETCH):
            col = QVBoxLayout()
            col.setSpacing(6)
            for title in titles:
                if title in groups:
                    note = WCS_NOTE if title.startswith("WORK OFFSETS") else None
                    col.addWidget(self._panel(title, groups[title], note))
            col.addStretch(1)
            cols.addLayout(col, stretch)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        self.lblStatus = self._label("", "lblStatus")
        foot.addWidget(self.lblStatus, 1)
        btn = QPushButton("REFRESH")
        btn.clicked.connect(lambda *_: self._on_refresh())
        foot.addWidget(btn)
        root.addLayout(foot)

    def _on_refresh(self):
        self._msg = ""
        """Have LinuxCNC write linuxcnc.var now (interpreter sync), then re-read it.

        Sync is what LinuxCNC itself does on every mode change. It is only asked
        for while the interpreter is idle, so it can never disturb a running
        program or MDI macro.
        """
        if self._stat is not None:
            try:
                self._stat.poll()
                if self._stat.interp_state == linuxcnc.INTERP_IDLE and not self._stat.estop:
                    if self._cmd is None:
                        self._cmd = linuxcnc.command()
                    self._cmd.task_plan_synch()
                    self._cmd.wait_complete(1.0)
            except Exception as exc:
                LOG.warning("teach_points: sync failed: %s", exc)
        self._refresh(force=True)

    # --------------------------------------------------------------- GO XY
    def _blocked(self, target):
        """Why GO XY can't run now, or '' when it can."""
        if target is None:
            return "NOT TAUGHT"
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
        if self._moving or self._stat.interp_state != linuxcnc.INTERP_IDLE:
            return "MACHINE BUSY"
        for ax, val in zip("XY", target):
            lo = points._num(self._ctx.ini("AXIS_" + ax, "MIN_LIMIT", None))
            hi = points._num(self._ctx.ini("AXIS_" + ax, "MAX_LIMIT", None))
            if lo is not None and hi is not None and not lo <= val <= hi:
                return "{} {:.3f} IS OUTSIDE THE SOFT LIMITS".format(ax, val)
        return ""

    def _disarm(self):
        if self._armed is not None:
            self._armed.setText("GO XY")
            self._armed.setProperty("armed", False)
            self._armed.style().unpolish(self._armed)
            self._armed.style().polish(self._armed)
        self._armed = None

    def _on_go(self, p, btn):
        target = p["goto"](self._ctx)
        why = self._blocked(target)
        if why:
            self._disarm()
            self._set_msg("GO XY {}: {}".format(p["name"], why))
            return
        if self._armed is not btn:
            self._disarm()
            self._armed = btn
            btn.setText("CONFIRM")
            btn.setProperty("armed", True)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            self._set_msg("TAP CONFIRM TO RAPID TO {}: Z UP TO G53 Z0, THEN G53 X {:.3f}  Y {:.3f}".format(
                p["name"], target[0], target[1]))
            self._disarm_timer.start(CONFIRM_MS)
            return
        self._disarm_timer.stop()
        self._disarm()
        try:
            if self._cmd is None:
                self._cmd = linuxcnc.command()
            self._cmd.mode(linuxcnc.MODE_MDI)
            self._cmd.wait_complete(1.0)
            self._cmd.mdi("o<teach_go_xy> call [{:.4f}] [{:.4f}]".format(target[0], target[1]))
        except Exception as exc:
            LOG.error("teach_points: GO XY failed: %s", exc)
            self._set_msg("GO XY FAILED: {}".format(exc))
            return
        self._moving = p["name"]
        self._move_target = target
        self._set_msg("MOVING TO {} ...".format(p["name"]))
        self._move_timer.start()

    def _watch_move(self):
        try:
            self._stat.poll()
        except Exception:
            return
        if self._stat.interp_state != linuxcnc.INTERP_IDLE:
            return
        self._move_timer.stop()
        name, (x, y) = self._moving, self._move_target
        self._moving = None
        pos = self._stat.actual_position
        if abs(pos[0] - x) < 0.01 and abs(pos[1] - y) < 0.01:
            self._set_msg("AT {}  (G53 X {:.3f}  Y {:.3f}, Z AT TOP)".format(name, x, y))
        else:
            self._set_msg("GO XY {} STOPPED SHORT - SEE THE LINUXCNC MESSAGE".format(name))

    def _set_msg(self, text):
        self._msg = text
        self.lblStatus.setText(text)

    # ------------------------------------------------------------- values
    def _active_wcs(self):
        """1-9 from LinuxCNC live, or None (then the var file's #5220 is used)."""
        if self._stat is None:
            return None
        try:
            self._stat.poll()
            return int(self._stat.g5x_index)
        except Exception:
            return None

    def _refresh(self, force=False):
        if not force and not self.isVisible():
            return
        try:
            mtime = os.path.getmtime(points.VAR_FILE)
        except OSError:
            mtime = None
        if force or mtime != self._mtime:
            self._mtime = mtime
            self._ctx.reload()
        live = self._active_wcs()
        if live:
            self._ctx.vars[5220] = float(live)
        missing = 0
        for p, name, value, go in self._rows:
            if go is not None and go is not self._armed:
                go.setEnabled(p["goto"](self._ctx) is not None)
            st = points.state(p, self._ctx)
            if st == "missing":
                missing += 1
            text = p["value"](self._ctx) if st != "empty" else "NOT SET"
            if st == "missing":
                text = "NOT TAUGHT   " + text
            if "active" in p and p["active"](self._ctx):
                st = "active"      # shown in green; the panel note says so
            # wrap only between X/Y/Z pairs, never inside one
            value.setText("\u2002".join(part.replace(" ", "\u00a0")
                                         for part in text.split("  ") if part.strip()))
            for w in (name, value):
                if w.property("state") != st:
                    w.setProperty("state", st)
                    w.style().unpolish(w)
                    w.style().polish(w)
        if self._msg:
            return
        note = "VALUES FROM LINUXCNC.VAR.  JUST TAUGHT SOMETHING?  PRESS REFRESH.  GO XY: Z TO THE TOP, THEN X Y."
        if missing:
            note = "{} POINT{} NOT TAUGHT (AMBER).  ".format(missing, "" if missing == 1 else "S") + note
        self.lblStatus.setText(note)
