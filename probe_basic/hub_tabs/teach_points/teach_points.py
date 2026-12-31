"""
TEACH POINTS - every taught position on the mill on one page.

One line per point: name and value. Tap a line and the bar at the bottom shows
the code it lives in (a #param in linuxcnc.var, an INI key or a macro
constant), how to teach it, and the buttons for that point:

GO TO XY  Tap once, it turns to CONFIRM for 3 s, tap again. Runs
          o<teach_go_xy>: G53 Z0 (top of travel) first, then a G53 rapid in X
          and Y only.
GO TO Z   Only once X and Y are at the point. Asks first, then feeds Z
          (o<teach_go_z>, G53 G1 F1000). For a work zero (work offsets and
          fixtures) the loaded tool's length is added, so the tool TIP goes to
          Z0. Never above machine Z0 or below the Z soft minimum. Refused
          while the touch probe (T99 / #3014) is loaded.
TEACH HERE  Points with teach_here (JOB PARK): stores the current machine X Y,
          after asking. Refused below Y 5 or outside the soft limits.
SAVE/SET  Fixtures only: SAVE copies the active work offset into the fixture,
          SET copies the fixture into the active work offset. Both ask first.

All of them are refused unless the machine is on, X Y Z are homed and LinuxCNC
is idle.

The list itself is points.py in this folder, which also generates
docs/TEACH_POINTS.md, so the tab and the doc cannot drift apart.

Values come from linuxcnc.var on disk. LinuxCNC only writes that file when the
interpreter syncs: on a mode change (Manual / MDI / Auto), on abort or E-stop,
and on exit. REFRESH asks LinuxCNC to sync first (only when it is idle), then
re-reads the file. The active work offset is read live.
"""

import importlib.util
import os
import sys

import linuxcnc

from qtpy import uic
from qtpy.QtCore import Qt, QTimer
from qtpy.QtGui import QFontDatabase
from qtpy.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                            QSizePolicy, QVBoxLayout, QWidget)

from qtpyvcp.utilities import logger

_PY_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       os.pardir, os.pardir, "python"))
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)
import mdi_mode  # noqa: E402

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"
POLL_MS = 2000
CONFIRM_MS = 3000

_spec = importlib.util.spec_from_file_location("teach_points_data", os.path.join(HERE, "points.py"))
points = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(points)

# Three columns that fill the page: rows stretch to share the height.
COLUMNS = (("MACHINE", "TOOL CHANGE (G53 MM)", "FIXTURES (G53 MM)"),
           ("PROBE (T99)", "LASER SETTER (G53 MM)", "VISE STOP"),
           ("WORK OFFSETS (G53 MM)",))
NAME_W, CELL_W = 130, 112          # px; same in every panel so values line up
DIM = "#babdb6"
NOTE = "VALUES FROM LINUXCNC.VAR.  JUST TAUGHT SOMETHING?  PRESS REFRESH."
HINT = "TAP A POINT FOR ITS CODE, HOW TO TEACH IT, AND ITS GO TO BUTTONS"
Z_FEED = 1000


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
        self._rows = []          # Row frames; each has .point .name .cells .wide
        self._sel = None         # selected Row
        self._armed = False      # GO TO XY waiting for its confirm tap
        self._armed_target = None
        self._pending = None     # (kind, point, target) while an MDI runs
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
        self._watch_timer = QTimer(self)     # watches a running MDI
        self._watch_timer.setInterval(200)
        self._watch_timer.timeout.connect(self._watch)

    # ------------------------------------------------------------------ UI
    def _label(self, text, name, wrap=False):
        lbl = QLabel(text)
        lbl.setObjectName(name)
        lbl.setWordWrap(wrap)
        return lbl

    def _row(self, p, last):
        row = Row(self._select)
        row.setMinimumHeight(34)
        row.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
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
            outer.addWidget(self._row(p, p is pts[-1]), 1)
        return panel

    def _button(self, text, slot):
        btn = QPushButton(text)
        btn.setObjectName("btnAct")
        btn.setFocusPolicy(Qt.NoFocus)
        btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        btn.clicked.connect(lambda *_: slot())
        btn.hide()
        return btn

    def _build_ui(self):
        root = self.layout()
        cols = QHBoxLayout()
        cols.setSpacing(8)
        groups = dict(points.groups())
        for titles in COLUMNS:
            col = QVBoxLayout()
            col.setSpacing(8)
            for title in titles:
                if title in groups:      # stretch by row count: same row height in a column
                    col.addWidget(self._panel(title, groups[title]), len(groups[title]))
            cols.addLayout(col, 1)
        root.addLayout(cols, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        detail = QFrame()
        detail.setObjectName("detail")
        detail.setFixedHeight(64)
        dl = QHBoxLayout(detail)
        dl.setContentsMargins(12, 6, 8, 6)
        dl.setSpacing(8)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.lblTitle = self._label("", "detailTitle")
        self.lblTitle.setTextFormat(Qt.RichText)
        self.lblStatus = self._label("", "detailBody")
        text.addWidget(self.lblTitle)
        text.addWidget(self.lblStatus)
        dl.addLayout(text, 1)
        self.btnXY = self._button("GO TO XY", self._on_xy)
        self.btnZ = self._button("GO TO Z", self._on_z)
        self.btnSave = self._button("SAVE", self._on_save)
        self.btnSet = self._button("SET", self._on_set)
        self.btnTeach = self._button("TEACH HERE", self._on_teach)
        for btn in (self.btnTeach, self.btnXY, self.btnZ, self.btnSave, self.btnSet):
            dl.addWidget(btn)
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
        if row is not self._sel:
            self._disarm()
            if self._sel is not None:
                self._restyle(self._sel, "sel", False)
        self._sel = row
        if row is not None:
            self._restyle(row, "sel", True)
        if not keep_msg:
            self._msg = ""
        self._show_detail()

    def _wcs_name(self):
        n = int(round(self._ctx.v(5220)))
        return points.WCS[n - 1] if 1 <= n <= 9 else "G54"

    def _show_detail(self):
        row = self._sel
        p = row.point if row is not None else {}
        if row is None:
            self.lblTitle.setText(HINT)
            body = NOTE
            missing = sum(1 for r in self._rows if points.state(r.point, self._ctx) == "missing")
            if missing:
                body = "{} POINT{} NOT TAUGHT (AMBER).  ".format(
                    missing, "" if missing == 1 else "S") + body
        else:
            self.lblTitle.setText(
                "{}&nbsp;&nbsp;&nbsp;<span style=\"color:#8ae234; font-family:'DejaVu Sans Mono'; "
                "font-size:11pt\">{}</span>".format(
                    p.get("label", p["name"]), p["codes"].replace("<", "&lt;")))
            body = p["teach"]
            if "detail" in p:
                body += ".  " + p["detail"](self._ctx)
        self._restyle(self.lblStatus, "msg", bool(self._msg))
        self.lblStatus.setText(self._msg or body)
        self.btnXY.setVisible("goto" in p and p["goto"](self._ctx) is not None)
        self.btnZ.setVisible("z" in p and p["z"](self._ctx) is not None)
        self.btnTeach.setVisible("teach_here" in p)
        self.btnSave.setVisible("fixture" in p)
        self.btnSet.setVisible("fixture" in p and bool(p["taught"](self._ctx)))
        self.btnSave.setText("SAVE FROM " + self._wcs_name())
        self.btnSet.setText("SET " + self._wcs_name())

    def _set_msg(self, text):
        self._msg = text
        self._show_detail()

    # ------------------------------------------------------------ actions
    def _ready(self):
        """Why nothing can be commanded now, or '' when it can."""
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
        return ""

    def _limit(self, axis, key):
        return points._num(self._ctx.ini("AXIS_" + axis, key, None))

    def _tool(self):
        """(tool number, length from the tool table) of the tool in the spindle."""
        tn = int(self._stat.tool_in_spindle)
        if tn > 0:
            for entry in self._stat.tool_table:
                if int(entry.id) == tn:
                    return tn, float(entry.zoffset)
        return tn, 0.0

    def _ask(self, title, text):
        box = QMessageBox(QMessageBox.Question, title, text,
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return box.exec_() == QMessageBox.Yes

    def _issue(self, mdi, kind, point, target, text):
        try:
            if self._cmd is None:
                self._cmd = linuxcnc.command()
            with mdi_mode.restoring(self._stat, self._cmd):
                self._cmd.mode(linuxcnc.MODE_MDI)
                self._cmd.wait_complete(1.0)
                self._cmd.mdi(mdi)
        except Exception as exc:
            LOG.error("teach_points: %s failed: %s", mdi, exc)
            self._set_msg("FAILED: {}".format(exc))
            return
        self._pending = (kind, point, target)
        self._set_msg(text)
        self._watch_timer.start()

    def _disarm(self):
        self._disarm_timer.stop() if hasattr(self, "_disarm_timer") else None
        if self._armed:
            self._armed = False
            self.btnXY.setText("GO TO XY")
            self._restyle(self.btnXY, "armed", False)

    def _load_live(self, p):
        """FIX 2026-12-31: linuxcnc.var lags an MDI G10. Write it now, and check the
        active work offset against the live one. Returns why not, or ''."""
        if not self._sync():
            return "COULD NOT REFRESH LINUXCNC.VAR - TRY AGAIN"
        self._ctx.reload()
        try:
            self._stat.poll()
            index = int(self._stat.g5x_index)
            live = [float(v) for v in self._stat.g5x_offset[:3]]
        except Exception:
            return "CANNOT READ THE LIVE WORK OFFSET"
        self._ctx.vars[5220] = float(index)
        if "active" in p and p["active"](self._ctx):
            base = 5201 + 20 * index
            if any(abs(self._ctx.v(base + i) - live[i]) > 0.001 for i in range(3)):
                return "{} IN LINUXCNC.VAR DOES NOT MATCH LINUXCNC".format(self._wcs_name())
        return ""

    def _on_xy(self):
        p = self._sel.point
        name = p.get("label", p["name"])
        why = self._ready() or self._load_live(p)
        target = p["goto"](self._ctx)
        if not why and target is None:
            why = "NOT TAUGHT"
        if not why:
            for ax, val in zip("XY", target):
                lo, hi = self._limit(ax, "MIN_LIMIT"), self._limit(ax, "MAX_LIMIT")
                if lo is not None and hi is not None and not lo <= val <= hi:
                    why = "{} {:.3f} IS OUTSIDE THE SOFT LIMITS".format(ax, val)
        if not why and self._armed and target != self._armed_target:
            why = "THE TARGET CHANGED - TAP GO TO XY AGAIN"
        if why:
            self._disarm()
            self._set_msg("GO TO XY: " + why)
            return
        if not self._armed:
            self._armed = True
            self._armed_target = target
            self.btnXY.setText("CONFIRM")
            self._restyle(self.btnXY, "armed", True)
            self._set_msg("TAP CONFIRM: Z UP TO G53 Z0, THEN RAPID TO G53 X {:.3f}  Y {:.3f}".format(*target))
            self._disarm_timer.start(CONFIRM_MS)
            return
        self._disarm()
        self._issue("o<teach_go_xy> call [{:.4f}] [{:.4f}]".format(*target),
                    "xy", p, target, "MOVING TO {} ...".format(name))

    def _z_plan(self, p):
        """Every GO TO Z check against live state. Returns (why not, plan)."""
        name = p.get("label", p["name"])
        why = self._ready() or self._load_live(p)
        z = p["z"](self._ctx)
        if not why and z is None:
            why = "NOT TAUGHT"
        if why:
            return why, None
        what = "spindle nose to machine Z {:.3f}".format(z)
        tool = self._tool()
        # START REVERT: NO GO TO Z WITH THE TOUCH PROBE (2026-11-30). A plain G1 would crash it.
        probe = int(round(self._ctx.v(3014) or 99))
        if tool[0] in (probe, 99):
            return "TOUCH PROBE T{} IS LOADED - Z MOVES ARE BLOCKED".format(tool[0]), None
        # END REVERT: NO GO TO Z WITH THE TOUCH PROBE
        xy = p["goto"](self._ctx) if "goto" in p else None
        pos = [float(v) for v in self._stat.actual_position[:3]]
        if xy is not None and (abs(pos[0] - xy[0]) > 0.05 or abs(pos[1] - xy[1]) > 0.05):
            return "GO TO XY FIRST", None
        if p.get("tip"):
            tn, length = tool
            if tn > 0 and length <= 0:
                why = "T{} HAS NO LENGTH IN THE TOOL TABLE".format(tn)
            z += length
            what = ("tip of T{} (length {:.3f})".format(tn, length) if tn > 0
                    else "bare spindle nose (no tool)") + " to Z0 of {}".format(name)
        if not why:
            lo = self._limit("Z", "MIN_LIMIT")
            if z > 0:
                why = "TARGET IS ABOVE MACHINE Z0 (G53 Z {:.3f})".format(z)
            elif lo is not None and z < lo:
                why = "TARGET IS BELOW THE Z SOFT LIMIT (G53 Z {:.3f})".format(z)
        return why, dict(z=z, what=what, pos=pos, tool=tool)

    def _on_z(self):
        p = self._sel.point
        why, plan = self._z_plan(p)
        if why:
            self._set_msg("GO TO Z: " + why)
            return
        z = plan["z"]
        down = z < plan["pos"][2]
        if not self._ask("GO TO Z", "Feed Z {} to G53 Z {:.3f} at {} mm/min?\n\n{}.\n\n"
                         "Nothing checks what is under the tool.".format(
                             "DOWN" if down else "up", z, Z_FEED, plan["what"].capitalize())):
            self._set_msg("GO TO Z CANCELLED")
            return
        # FIX 2026-12-31: the pendant can jog or start something while the dialog is up
        why, now = self._z_plan(p)
        if not why and (now["tool"] != plan["tool"] or abs(now["z"] - z) > 0.001
                        or any(abs(a - b) > 0.01 for a, b in zip(now["pos"], plan["pos"]))):
            why = "THE POSITION, TOOL OR TARGET CHANGED - PRESS IT AGAIN"
        if why:
            self._set_msg("GO TO Z: " + why)
            return
        self._issue("o<teach_go_z> call [{:.4f}]".format(z), "z", p, z,
                    "FEEDING Z TO G53 {:.3f} ...".format(z))

    def _on_teach(self):
        p = self._sel.point
        why = self._ready()
        px, py, pen = p["teach_here"]
        x, y = self._stat.actual_position[0], self._stat.actual_position[1]
        if not why and y < 5.0:
            why = "Y {:.3f} IS BELOW 5 (THE Y HOME SWITCH WOULD HOLD THE HOME BUS CLOSED)".format(y)
        if not why:
            for ax, val in (("X", x), ("Y", y)):
                lo, hi = self._limit(ax, "MIN_LIMIT"), self._limit(ax, "MAX_LIMIT")
                if lo is not None and hi is not None and not lo <= val <= hi:
                    why = "{} {:.3f} IS OUTSIDE THE SOFT LIMITS".format(ax, val)
        if why:
            self._set_msg("TEACH HERE: " + why)
            return
        if not self._ask("TEACH " + p["name"], "Store machine X {:.3f}  Y {:.3f} as {}?\n\n"
                         "This replaces the taught point.".format(x, y, p["name"])):
            return
        # FIX 2026-12-31: re-check after the dialog
        why = self._ready()
        if not why and (abs(self._stat.actual_position[0] - x) > 0.01
                        or abs(self._stat.actual_position[1] - y) > 0.01):
            why = "THE MACHINE MOVED - PRESS IT AGAIN"
        if why:
            self._set_msg("TEACH HERE: " + why)
            return
        # one block: G-code sets all parameters on a line together
        self._issue("#{}={:.4f} #{}={:.4f} #{}=1".format(px, x, py, y, pen), "teach", p,
                    [(px, round(x, 4)), (py, round(y, 4)), (pen, 1.0)], "TEACHING ...")

    def _inch(self):
        """FIX 2026-12-31: the fixture macros refuse G20 (the params hold mm)."""
        return "NEEDS G21 MM - NOTHING CHANGED" if 200 in self._stat.gcodes else ""

    def _on_save(self):
        p = self._sel.point
        why = self._ready() or self._inch()
        if why:
            self._set_msg("SAVE: " + why)
            return
        why, wcs, vals = self._active_offset()
        if why:
            self._set_msg("SAVE: " + why)
            return
        if not any(abs(v) > 1e-4 for v in vals):
            self._set_msg("SAVE: {} IS NOT SET".format(wcs))
            return
        if not self._ask("SAVE FIXTURE", "Save {} (X {:.3f}  Y {:.3f}  Z {:.3f}) as\n{}?\n\n"
                         "This replaces the saved point.".format(wcs, vals[0], vals[1], vals[2], p["label"])):
            return
        # FIX 2026-12-31: re-check after the dialog
        why = self._ready() or self._inch()
        if not why:
            why, wcs2, vals2 = self._active_offset()
            if not why and (wcs2, vals2) != (wcs, vals):
                why = "THE WORK OFFSET CHANGED - PRESS IT AGAIN"
        if why:
            self._set_msg("SAVE: " + why)
            return
        self._issue("o<teach_fixture_save> call [{}]".format(p["fixture"]), "save", p,
                    [(p["fixture"] + i, v) for i, v in enumerate(vals)], "SAVING ...")

    def _on_set(self):
        p = self._sel.point
        why = self._ready() or self._inch()
        if why:
            self._set_msg("SET: " + why)
            return
        why, wcs, _vals = self._active_offset()
        if why:
            self._set_msg("SET: " + why)
            return
        value = p["value"](self._ctx)
        if not self._ask("SET WORK OFFSET", "Set {} X Y Z to\n{}\n({})?\n\nThis replaces {}.".format(
                wcs, p["label"], value, wcs)):
            return
        # FIX 2026-12-31: re-check after the dialog
        why = self._ready() or self._inch()
        if not why:
            why, wcs2, _vals = self._active_offset()
            if not why and (wcs2 != wcs or p["value"](self._ctx) != value):
                why = "THE WORK OFFSET OR FIXTURE CHANGED - PRESS IT AGAIN"
        if why:
            self._set_msg("SET: " + why)
            return
        want = [self._ctx.v(p["fixture"] + i) for i in range(3)]
        self._issue("o<teach_fixture_apply> call [{}]".format(p["fixture"]), "set", p, want,
                    "SETTING {} ...".format(wcs))

    def _active_offset(self):
        """(why not, "G5x", [x, y, z]) of the active work offset, freshly synced."""
        if not self._sync():
            return "COULD NOT REFRESH LINUXCNC.VAR - TRY AGAIN", "", []
        self._ctx.reload()
        index = self._active_wcs()
        if not index:
            return "CANNOT READ THE ACTIVE WORK OFFSET", "", []
        self._ctx.vars[5220] = float(index)
        base = 5201 + 20 * index
        return "", self._wcs_name(), [self._ctx.v(base + i) for i in range(3)]

    def _watch(self):
        try:
            self._stat.poll()
        except Exception:
            return
        if self._stat.interp_state != linuxcnc.INTERP_IDLE:
            return
        if self._pending[0] not in ("xy", "z") and not mdi_mode.idle(self._stat):
            return
        self._watch_timer.stop()
        kind, p, target = self._pending
        self._pending = None
        pos = self._stat.actual_position
        short = "STOPPED SHORT - SEE THE LINUXCNC MESSAGE"
        if kind == "xy":
            ok = abs(pos[0] - target[0]) < 0.01 and abs(pos[1] - target[1]) < 0.01
            self._set_msg("AT G53 X {:.3f}  Y {:.3f}, Z AT THE TOP".format(*target) if ok else short)
        elif kind == "z":
            self._set_msg("AT G53 Z {:.3f}".format(target) if abs(pos[2] - target) < 0.01 else short)
        else:
            # FIX 2026-12-31: report success only when the result is there
            synced = self._sync()
            self._refresh(force=True)
            if kind == "set":
                ok = all(abs(a - b) < 0.001 for a, b in zip(self._stat.g5x_offset, target))
            else:
                ok = synced and all(abs(self._ctx.v(n) - v) < 0.001 for n, v in target)
            done, failed = {"save": ("SAVED", "NOT SAVED"), "teach": ("TAUGHT", "NOT TAUGHT"),
                            "set": ("WORK OFFSET SET", "WORK OFFSET NOT SET")}[kind]
            self._set_msg(done if ok else failed + " - SEE THE LINUXCNC MESSAGE")

    def _sync(self):
        """Have LinuxCNC write linuxcnc.var now. Only while idle, so it can
        never disturb a running program or MDI macro. True when it was written."""
        if self._stat is None:
            return False
        try:
            if self._cmd is None:
                self._cmd = linuxcnc.command()
        except Exception as exc:
            LOG.warning("teach_points: sync failed: %s", exc)
            return False
        return mdi_mode.sync_params(self._stat, self._cmd)     # FIX 2026-12-31: leaves Auto first

    def _on_refresh(self):
        self._select(None)
        self._sync()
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
        for row in self._rows:
            p = row.point
            st = points.state(p, self._ctx)
            if st == "missing":
                parts, wide = [], "NOT TAUGHT"
            elif st == "empty":
                parts, wide = [], "—"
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
        if not self._msg and not self._armed:
            self._show_detail()
