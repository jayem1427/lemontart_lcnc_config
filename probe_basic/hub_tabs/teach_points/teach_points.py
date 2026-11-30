"""
TEACH POINTS - every taught position on the mill on one page.

One line per point: name, value, GO XY. Tap a line and the bar at the bottom
shows the code it lives in (a #param in linuxcnc.var, an INI key or a macro
constant) and how to teach it. Nothing here changes a value.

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
from qtpy.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                            QVBoxLayout, QWidget)

from qtpyvcp.utilities import logger

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"
POLL_MS = 2000
CONFIRM_MS = 3000

_spec = importlib.util.spec_from_file_location("teach_points_data", os.path.join(HERE, "points.py"))
points = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(points)

# Three equal columns: machine + tool change | probe + laser + vise stop | work offsets.
COLUMNS = (("MACHINE", "TOOL CHANGE (G53 MM)"),
           ("PROBE (T99)", "LASER SETTER (G53 MM)", "VISE STOP"),
           ("WORK OFFSETS (G53 MM)",))
NAME_W, CELL_W, GO_W, ROW_H = 112, 96, 72, 44     # px; same in every panel so values line up
DIM = "#babdb6"
NOTE = "VALUES FROM LINUXCNC.VAR.  JUST TAUGHT SOMETHING?  PRESS REFRESH."


class Row(QFrame):
    """One point. A tap anywhere on it selects it."""

    def __init__(self, on_click):
        super(Row, self).__init__()
        self.setObjectName("row")
        self._on_click = on_click

    def mousePressEvent(self, ev):
        self._on_click(self)
        super(Row, self).mousePressEvent(ev)


def _cell_html(part):
    """'X 275.231' -> dim label + value. Parts with no label stay plain."""
    head, _, rest = part.partition(" ")
    if rest and head.isalpha():
        return "<span style='color:{}'>{}</span>&nbsp;{}".format(DIM, head, rest)
    return part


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
        self._rows = []          # Row frames; each has .point .name .cells .wide .go
        self._sel = None         # selected Row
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

    def _row(self, p, last):
        row = Row(self._select)
        row.setFixedHeight(ROW_H)
        row.setProperty("last", last)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 0, 10, 0)
        lay.setSpacing(6)
        row.point = p
        row.name = self._label(p["name"], "ptName")
        row.name.setFixedWidth(NAME_W)
        lay.addWidget(row.name)
        row.cells = []
        for _ in range(3):
            cell = self._label("", "ptValue")
            cell.setTextFormat(Qt.RichText)
            cell.setFixedWidth(CELL_W)
            lay.addWidget(cell)
            row.cells.append(cell)
        row.wide = self._label("", "ptValue")      # values that don't split into 3 cells
        row.wide.setTextFormat(Qt.RichText)
        row.wide.hide()
        lay.addWidget(row.wide)
        lay.addStretch(1)
        row.go = None
        if "goto" in p:
            go = QPushButton("GO XY")
            go.setObjectName("btnGo")
            go.setFixedWidth(GO_W)
            go.setFocusPolicy(Qt.NoFocus)
            policy = go.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            go.setSizePolicy(policy)
            go.clicked.connect(lambda *_, r=row: self._on_go(r))
            lay.addWidget(go)
            row.go = go
        self._rows.append(row)
        return row

    def _panel(self, title, pts):
        panel = QFrame()
        panel.setObjectName("panel")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 2)
        outer.setSpacing(0)
        outer.addWidget(self._label(title, "panelTitle"))
        for p in pts:
            outer.addWidget(self._row(p, p is pts[-1]))
        return panel

    def _build_ui(self):
        root = self.layout()
        cols = QHBoxLayout()
        cols.setSpacing(8)
        groups = dict(points.groups())
        for titles in COLUMNS:
            col = QVBoxLayout()
            col.setSpacing(8)
            for title in titles:
                if title in groups:
                    col.addWidget(self._panel(title, groups[title]))
            col.addStretch(1)
            cols.addLayout(col, 1)
        root.addLayout(cols, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        detail = QFrame()
        detail.setObjectName("detail")
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(12, 6, 12, 6)
        dl.setSpacing(2)
        self.lblTitle = self._label("", "detailTitle")
        self.lblTitle.setTextFormat(Qt.RichText)
        self.lblTitle.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lblStatus = self._label("", "detailBody", wrap=True)
        dl.addWidget(self.lblTitle)
        dl.addWidget(self.lblStatus)
        foot.addWidget(detail, 1)
        btn = QPushButton("REFRESH")
        btn.setObjectName("btnRefresh")
        btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        btn.clicked.connect(lambda *_: self._on_refresh())
        foot.addWidget(btn)
        root.addLayout(foot)

    # ------------------------------------------------------------ detail
    def _restyle(self, widget, prop, value):
        if widget.property(prop) != value:
            widget.setProperty(prop, value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _select(self, row, keep_msg=False):
        if self._sel is not None and self._sel is not row:
            self._restyle(self._sel, "sel", False)
        self._sel = row
        if row is not None:
            self._restyle(row, "sel", True)
        if not keep_msg:
            self._msg = ""
        self._show_detail()

    def _show_detail(self):
        row = self._sel
        if row is None:
            self.lblTitle.setText("TAP A POINT FOR ITS CODE AND HOW TO TEACH IT")
            body = NOTE
            missing = sum(1 for r in self._rows if points.state(r.point, self._ctx) == "missing")
            if missing:
                body = "{} POINT{} NOT TAUGHT (AMBER).  ".format(
                    missing, "" if missing == 1 else "S") + body
        else:
            p = row.point
            self.lblTitle.setText(
                "{}&nbsp;&nbsp;&nbsp;<span style=\"color:#8ae234; font-family:'DejaVu Sans Mono'; "
                "font-size:11pt\">{}</span>".format(p["name"], p["codes"].replace("<", "&lt;")))
            body = p["teach"]
            if "detail" in p:
                body += ".  " + p["detail"](self._ctx)
        self._restyle(self.lblStatus, "msg", bool(self._msg))
        self.lblStatus.setText(self._msg or body)

    def _on_refresh(self):
        self._select(None)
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

    def _on_go(self, row):
        p, btn = row.point, row.go
        self._select(row, keep_msg=True)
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
        self._show_detail()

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
        for row in self._rows:
            p = row.point
            st = points.state(p, self._ctx)
            if row.go is not None and row.go is not self._armed:
                row.go.setVisible(p["goto"](self._ctx) is not None)
            if st == "missing":
                parts, wide = [], "NOT TAUGHT"
            elif st == "empty":
                parts, wide = [], "\u2014"
            else:
                parts = [t for t in p["value"](self._ctx).split("  ") if t.strip()]
                wide = ""
                if len(parts) > 3 or any(len(t) > 9 for t in parts):
                    parts, wide = [], "&nbsp;&nbsp;".join(_cell_html(t) for t in parts)
                if "active" in p and p["active"](self._ctx):
                    st = "active"      # the active work offset is green
            for i, cell in enumerate(row.cells):
                cell.setVisible(not wide)
                cell.setText(_cell_html(parts[i]) if i < len(parts) else "")
            row.wide.setVisible(bool(wide))
            row.wide.setText(wide)
            for w in [row.name, row.wide] + row.cells:
                self._restyle(w, "state", st)
        if not self._msg:
            self._show_detail()
