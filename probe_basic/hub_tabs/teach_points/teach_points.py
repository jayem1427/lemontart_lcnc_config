"""
TEACH POINTS - every taught position on the mill on one page.

Read-only. Shows each point's current value, the code it lives in (a #param
in linuxcnc.var, an INI key or a macro constant) and how to teach it. Nothing
here moves the machine or changes a value.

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

_spec = importlib.util.spec_from_file_location("teach_points_data", os.path.join(HERE, "points.py"))
points = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(points)

LEFT_GROUPS = ("MACHINE", "TOOL CHANGE (G53 MM)", "PROBE (T99)", "LASER SETTER (G53 MM)", "VISE STOP")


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
        self._rows = []          # (point, name label, value label)
        self._mtime = None
        self._build_ui()
        self._refresh(force=True)

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

    # ------------------------------------------------------------------ UI
    def _label(self, text, name, wrap=False):
        lbl = QLabel(text)
        lbl.setObjectName(name)
        lbl.setWordWrap(wrap)
        return lbl

    def _panel(self, title, pts, show_teach):
        panel = QFrame()
        panel.setObjectName("panel")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 6)
        outer.setSpacing(2)
        outer.addWidget(self._label(title, "panelTitle"))
        grid = QGridLayout()
        grid.setContentsMargins(12, 2, 12, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(3)
        heads = ["POINT", "VALUE", "CODE"] + (["HOW TO TEACH"] if show_teach else [])
        for col, text in enumerate(heads):
            grid.addWidget(self._label(text, "colHead"), 0, col)
        for row, p in enumerate(pts, start=1):
            name = self._label(p["name"], "ptName")
            value = self._label("", "ptValue")
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            code = self._label(p["codes"], "ptCode")
            code.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(code, row, 2)
            if show_teach:
                grid.addWidget(self._label(p["teach"], "ptTeach", wrap=True), row, 3)
            self._rows.append((p, name, value))
        grid.setColumnStretch(len(heads) - 1, 1)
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
        left, right = QVBoxLayout(), QVBoxLayout()
        left.setSpacing(6)
        right.setSpacing(6)
        for title, pts in points.groups():
            if title in LEFT_GROUPS:
                left.addWidget(self._panel(title, pts, show_teach=True))
            else:
                right.addWidget(self._panel(
                    title + "  -  TEACH: PROBE SCREEN, SET Z OR G10 L2", pts, show_teach=False))
        left.addStretch(1)
        right.addStretch(1)
        cols.addLayout(left, 13)
        cols.addLayout(right, 8)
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
        for p, name, value in self._rows:
            st = points.state(p, self._ctx)
            if st == "missing":
                missing += 1
            text = p["value"](self._ctx) if st != "empty" else "NOT SET"
            if st == "missing":
                text = "NOT TAUGHT   " + text
            if "active" in p and p["active"](self._ctx):
                st = "active"
                text += "   ACTIVE"
            value.setText(text)
            for w in (name, value):
                if w.property("state") != st:
                    w.setProperty("state", st)
                    w.style().unpolish(w)
                    w.style().polish(w)
        note = "VALUES FROM LINUXCNC.VAR.  JUST TAUGHT SOMETHING?  PRESS REFRESH.  READ ONLY."
        if missing:
            note = "{} POINT{} NOT TAUGHT (AMBER).  ".format(missing, "" if missing == 1 else "S") + note
        self.lblStatus.setText(note)
