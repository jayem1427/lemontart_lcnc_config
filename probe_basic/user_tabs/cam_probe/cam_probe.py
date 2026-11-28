"""
CAMERA PROBE - draw around a part on the camera picture, the touch probe
finds it, one press sets the work offset.

The camera only aims the probe.  Accuracy comes from the probe hits, so the
drawn outline may be a few millimetres off.

Files in this folder:
  camera_model.py   pixel <-> machine maths and calibration        (tested)
  probe_plan.py     outline -> probe moves, hits -> work offset    (tested)
  cam_sequencer.py  runs the hits one at a time and checks each    (tested)
  cam_machine.py    linuxcnc stat / MDI adapter
  cam_capture.py    webcam thread, needs python3-opencv
  view_math.py      widget <-> image pixels                        (tested)
Motion is only ever done by probe_basic/subroutines/cam_probe_xy.ngc and
cam_probe_z.ngc, plus one G53 G0 X Y for MOVE HERE at the viewing height.
Settings and the camera calibration live in probe_basic/cam_probe.json.
Docs: docs/CAMERA_PROBING.md
"""

import json
import math
import os
import sys
import time

from qtpy import uic
from qtpy.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from qtpy.QtGui import QColor, QFontDatabase, QImage, QPainter, QPen
from qtpy.QtWidgets import (QButtonGroup, QComboBox, QDoubleSpinBox, QFrame, QGridLayout,
                            QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget,
                            QVBoxLayout, QWidget)

from qtpyvcp.utilities import logger

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import cam_capture                      # noqa: E402
import cam_machine                      # noqa: E402
import cam_sequencer as sq              # noqa: E402
import camera_model as cm               # noqa: E402
import probe_plan as pp                 # noqa: E402
import view_math as vm                  # noqa: E402

PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"
CONFIG_DIR = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
VAR_FILE = os.path.join(CONFIG_DIR, "linuxcnc.var")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "probe_basic", "cam_probe.json")
P_PROBE_TOOL, P_CAL_OFFSET = 3014, 3032
POLL_MS = 100
WCS_NAMES = ["G54", "G55", "G56", "G57", "G58", "G59", "G59.1", "G59.2", "G59.3"]
Z_MIN_NOSE = -202.0                     # 1.2 mm above the Z soft limit
TABLE_MARGIN = 0.3                      # stylus tip never goes closer to the table than this
ARM_SECONDS = 600.0                     # a stylus tap proves the probe is alive for this long

MODE_RECT, MODE_CIRCLE, MODE_MOVE, MODE_CAL = "rect", "circle", "move", "cal"

# settings the operator can change on the tab: key, label, min, max, step
FIELDS = (("clearance", "START OUTSIDE EDGE", 3.0, 30.0, 1.0),
          ("overtravel", "SEARCH PAST EDGE", 2.0, 30.0, 1.0),
          ("depth", "DEPTH BELOW TOP", 0.5, 20.0, 0.5),
          ("travel_clear", "TRAVEL ABOVE TOP", 5.0, 100.0, 5.0))


def load_settings(path=SETTINGS_FILE):
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        pass
    settings = dict(sq.DEFAULTS)
    settings.update(data.get("settings", {}))
    settings["limits"] = tuple(tuple(x) for x in settings["limits"])
    return settings, data.get("camera"), data.get("last_surface_z")


def save_settings(settings, camera, last_surface_z, path=SETTINGS_FILE):
    data = dict(settings=settings, camera=camera, last_surface_z=last_surface_z)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


class CameraView(QWidget):
    """Shows the newest frame with overlays.  Reports clicks and drags in image pixels."""

    clicked = Signal(float, float)
    dragged = Signal(float, float, float, float)

    def __init__(self, parent=None):
        super(CameraView, self).__init__(parent)
        self.setObjectName("camView")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(640, 360)
        self._image = None
        self._keep = None               # numpy buffer behind the QImage
        self.image_wh = (1920, 1080)
        self.message = "NO CAMERA"
        self.cross = None               # pixel of the crosshair
        self.polys = []                 # (list of pixel points, colour name, closed)
        self.marks = []                 # (pixel point, colour name)
        self._press = None
        self._drag_to = None
        self.drag_shape = MODE_RECT

    def set_frame(self, rgb):
        h, w = rgb.shape[:2]
        self._keep = rgb
        self._image = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
        self.image_wh = (w, h)
        self.update()

    def _wh(self):
        return (self.width(), self.height())

    def _pix(self, event):
        return vm.to_pixel((event.x(), event.y()), self.image_wh, self._wh())

    def mousePressEvent(self, event):
        self._press = self._pix(event)
        self._drag_to = None

    def mouseMoveEvent(self, event):
        if self._press is not None:
            self._drag_to = self._pix(event) or self._drag_to
            self.update()

    def mouseReleaseEvent(self, event):
        a, b = self._press, self._pix(event) or self._drag_to
        self._press = self._drag_to = None
        self.update()
        if a is None:
            return
        if b is None or (abs(a[0] - b[0]) < 8 and abs(a[1] - b[1]) < 8):
            self.clicked.emit(a[0], a[1])
        else:
            self.dragged.emit(a[0], a[1], b[0], b[1])

    def _w(self, p):
        x, y = vm.to_widget(p, self.image_wh, self._wh())
        return QPointF(x, y)

    def paintEvent(self, event):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing, True)
        qp.fillRect(self.rect(), QColor("#1e2122"))
        scale, x0, y0 = vm.fit(self.image_wh, self._wh())
        if self._image is not None:
            qp.drawImage(QRectF(x0, y0, self.image_wh[0] * scale, self.image_wh[1] * scale), self._image)
        else:
            qp.setPen(QColor("#fcaf3e"))
            qp.drawText(self.rect(), Qt.AlignCenter, self.message)
        if self.cross is not None:
            c = self._w(self.cross)
            qp.setPen(QPen(QColor("#fce94f"), 1))
            qp.drawLine(QPointF(c.x() - 30, c.y()), QPointF(c.x() + 30, c.y()))
            qp.drawLine(QPointF(c.x(), c.y() - 30), QPointF(c.x(), c.y() + 30))
        for pts, colour, closed in self.polys:
            qp.setPen(QPen(QColor(colour), 2))
            w = [self._w(p) for p in pts]
            for i in range(len(w) - (0 if closed else 1)):
                qp.drawLine(w[i], w[(i + 1) % len(w)])
        for p, colour in self.marks:
            c = self._w(p)
            qp.setPen(QPen(QColor(colour), 2))
            qp.drawEllipse(c, 5.0, 5.0)
        if self._press is not None and self._drag_to is not None:
            qp.setPen(QPen(QColor("#fcaf3e"), 2, Qt.DashLine))
            a, b = self._w(self._press), self._w(self._drag_to)
            if self.drag_shape == MODE_CIRCLE:
                r = ((a.x() - b.x()) ** 2 + (a.y() - b.y()) ** 2) ** 0.5
                qp.drawEllipse(a, r, r)
            else:
                qp.drawRect(QRectF(a, b))
        qp.end()


class UserTab(QWidget):
    def __init__(self, parent=None):
        super(UserTab, self).__init__(parent)
        uic.loadUi(os.path.join(HERE, "cam_probe.ui"), self)
        self.setObjectName("CAMPROBE")
        if os.path.exists(PB_FONT_PATH):
            QFontDatabase.addApplicationFont(PB_FONT_PATH)
        try:
            with open(os.path.join(HERE, "cam_probe.qss"), "r", encoding="utf-8") as fh:
                self.setStyleSheet(fh.read())
        except OSError as exc:
            LOG.warning("cam_probe: no stylesheet: %s", exc)
        self.setAttribute(Qt.WA_StyledBackground, True)

        self.settings, cam, self.last_surface_z = load_settings()
        self.model = None
        if cam:
            try:
                self.model = cm.CameraModel(cam)
            except Exception as exc:
                LOG.warning("cam_probe: stored calibration unusable: %s", exc)
        try:
            self.machine = cam_machine.Machine()
        except Exception as exc:
            LOG.warning("cam_probe: no linuxcnc: %s", exc)
            self.machine = None
        self.seq = None
        self.snap = {}
        self.shape = None               # dict(kind, pixels, pose_xy, pose_z)
        self.result = None
        self.mode = MODE_RECT
        self.cal_target = None          # dict(xy, surface_z)
        self.cal_shots = []
        self._cal_checking = False
        self._table_job = False
        self._probe_ok_at = None        # when the probe input was last seen working
        self._clock = time.monotonic
        self._last_stamp = 0.0
        self._frozen = False

        self.capture = cam_capture.Capture(self.settings.get("camera_device", 0))
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(POLL_MS)

    # ---- layout --------------------------------------------------------------
    def _panel(self):
        panel = QFrame()
        panel.setObjectName("panel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        return panel, lay

    def _button(self, text, slot=None, toggle=False, name=None):
        btn = QPushButton(text)
        btn.setFocusPolicy(Qt.NoFocus)
        if toggle:
            btn.setCheckable(True)
            btn.setObjectName("toggle")
        if name:
            btn.setObjectName(name)
        if slot is not None:
            btn.clicked.connect(slot)
        return btn

    def _label(self, text, name="fieldLabel"):
        lbl = QLabel(text)
        lbl.setObjectName(name)
        return lbl

    def _build(self):
        row = QHBoxLayout()
        row.setSpacing(8)
        self.rootLayout.addLayout(row)

        self.view = CameraView()
        self.view.clicked.connect(self._on_click)
        self.view.dragged.connect(self._on_drag)
        row.addWidget(self.view, 1)

        side = QVBoxLayout()
        side.setSpacing(6)
        row.addLayout(side)

        # page switch
        top = QHBoxLayout()
        self.btnPageProbe = self._button("PROBE", toggle=True)
        self.btnPageCal = self._button("CALIBRATE", toggle=True)
        self.btnFreeze = self._button("FREEZE", self._on_freeze, toggle=True)
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        for i, b in enumerate((self.btnPageProbe, self.btnPageCal)):
            grp.addButton(b, i)
            top.addWidget(b)
        top.addWidget(self.btnFreeze)
        self.btnPageProbe.setChecked(True)
        grp.buttonClicked.connect(self._on_page)
        self._page_group = grp
        side.addLayout(top)

        self.lblStatus = self._label("", "lblStatus")
        self.lblStatus.setWordWrap(True)
        self.lblStatus.setFixedWidth(500)
        self.lblStatus.setMinimumHeight(48)
        side.addWidget(self.lblStatus)

        self.pages = QStackedWidget()
        self.pages.setFixedWidth(500)
        side.addWidget(self.pages, 1)
        self.pages.addWidget(self._build_probe_page())
        self.pages.addWidget(self._build_cal_page())

    def _build_probe_page(self):
        panel, lay = self._panel()

        modes = QHBoxLayout()
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons = {}
        for i, (mode, text) in enumerate(((MODE_RECT, "RECTANGLE"), (MODE_CIRCLE, "CIRCLE"),
                                          (MODE_MOVE, "MOVE HERE"))):
            b = self._button(text, toggle=True)
            self._mode_group.addButton(b, i)
            self._mode_buttons[i] = mode
            modes.addWidget(b)
            if mode == MODE_RECT:
                b.setChecked(True)
        self._mode_group.buttonClicked.connect(self._on_mode)
        lay.addLayout(modes)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self.cmbWcs = QComboBox()
        self.cmbWcs.addItems(WCS_NAMES)
        self.cmbWcs.setCurrentIndex(int(self.settings["wcs"]) - 1)
        self.cmbOrigin = QComboBox()
        self.cmbOrigin.addItems([o.upper() for o in pp.ORIGINS])
        self.cmbOrigin.setCurrentIndex(pp.ORIGINS.index(self.settings["origin"]))
        grid.addWidget(self._label("WORK OFFSET"), 0, 0)
        grid.addWidget(self.cmbWcs, 0, 1)
        grid.addWidget(self._label("ORIGIN"), 0, 2)
        grid.addWidget(self.cmbOrigin, 0, 3)
        self.spins = {}
        for i, (key, text, lo, hi, step) in enumerate(FIELDS):
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setSingleStep(step)
            sp.setDecimals(1)
            sp.setSuffix(" MM")
            sp.setValue(float(self.settings[key]))
            self.spins[key] = sp
            grid.addWidget(self._label(text), 1 + i // 2, (i % 2) * 2)
            grid.addWidget(sp, 1 + i // 2, (i % 2) * 2 + 1)
        lay.addLayout(grid)

        opts = QHBoxLayout()
        self.btnTouchZ = self._button("TOUCH TOP FOR Z", toggle=True)
        self.btnTouchZ.setChecked(True)
        self.btnSetZ = self._button("SET Z", toggle=True)
        self.btnSetZ.setChecked(bool(self.settings["set_z"]))
        self.btnSetRot = self._button("SET ROTATION", toggle=True)
        self.btnSetRot.setChecked(bool(self.settings["set_rotation"]))
        for b in (self.btnTouchZ, self.btnSetZ, self.btnSetRot):
            opts.addWidget(b)
        lay.addLayout(opts)

        teach = QHBoxLayout()
        self.btnTable = self._button("SET TABLE", self._on_set_table)
        self.btnViewZ = self._button("SET VIEW HEIGHT", self._on_set_view_z)
        self.btnClear = self._button("CLEAR", self._on_clear)
        for b in (self.btnTable, self.btnViewZ, self.btnClear):
            teach.addWidget(b)
        lay.addLayout(teach)

        self.lblResult = self._label("", "value")
        self.lblResult.setWordWrap(True)
        self.lblResult.setMinimumHeight(96)
        self.lblResult.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self.lblResult, 1)

        run = QHBoxLayout()
        self.btnProbe = self._button("PROBE", self._on_probe, name="btnProbe")
        self.btnStop = self._button("STOP", self._on_stop, name="btnStop")
        run.addWidget(self.btnProbe, 2)
        run.addWidget(self.btnStop, 1)
        lay.addLayout(run)
        self.btnSet = self._button("SET WORK OFFSET", self._on_set_wcs, name="btnSet")
        self.btnSet.setEnabled(False)
        lay.addWidget(self.btnSet)
        return panel

    def _build_cal_page(self):
        panel, lay = self._panel()
        text = ("1  PUT A POINTED TOOL OR THE PROBE TIP ON A SMALL MARK, PRESS MARK IS UNDER THE TOOL.\n"
                "2  RAISE Z UNTIL THE MARK IS SHARP. JOG X AND Y SO THE MARK SITS IN A DIFFERENT PART "
                "OF THE PICTURE, CLICK THE MARK. DO THIS 4 OR MORE TIMES, WELL SPREAD OUT.\n"
                "3  RAISE Z 20 MM OR MORE AND DO STEP 2 AGAIN.\n"
                "4  PRESS SOLVE AND SAVE. THEN CLICK THE MARK ONCE MORE TO CHECK.")
        help_lbl = self._label(text, "help")
        help_lbl.setWordWrap(True)
        lay.addWidget(help_lbl)
        self.btnMark = self._button("MARK IS UNDER THE TOOL", self._on_cal_mark)
        lay.addWidget(self.btnMark)
        row = QHBoxLayout()
        self.btnCalUndo = self._button("UNDO CLICK", self._on_cal_undo)
        self.btnCalClear = self._button("START OVER", self._on_cal_clear)
        row.addWidget(self.btnCalUndo)
        row.addWidget(self.btnCalClear)
        lay.addLayout(row)
        self.lblCal = self._label("", "value")
        self.lblCal.setWordWrap(True)
        self.lblCal.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self.lblCal, 1)
        self.btnCalSolve = self._button("SOLVE AND SAVE", self._on_cal_solve, name="btnSet")
        lay.addWidget(self.btnCalSolve)
        return panel

    # ---- helpers -------------------------------------------------------------
    def _status(self, text, state=""):
        self.lblStatus.setText(text.upper())
        if self.lblStatus.property("state") != state:
            self.lblStatus.setProperty("state", state)
            self.lblStatus.style().unpolish(self.lblStatus)
            self.lblStatus.style().polish(self.lblStatus)

    def _busy(self):
        return self.seq is not None and self.seq.state == sq.RUNNING

    def _save(self):
        try:
            save_settings(self.settings, self.model.d if self.model else None, self.last_surface_z)
        except OSError as exc:
            self._status("could not save settings: %s" % exc, "bad")

    def _read_fields(self):
        for key, sp in self.spins.items():
            self.settings[key] = float(sp.value())
        self.settings["wcs"] = self.cmbWcs.currentIndex() + 1
        self.settings["origin"] = pp.ORIGINS[self.cmbOrigin.currentIndex()]
        self.settings["set_z"] = bool(self.btnSetZ.isChecked())
        self.settings["set_rotation"] = bool(self.btnSetRot.isChecked())
        self.settings["probe_tool"] = int(cam_machine.read_var(VAR_FILE, P_PROBE_TOOL, 99))

    def _surface_guess(self):
        if self.last_surface_z is not None:
            return self.last_surface_z
        return self.settings.get("floor_z")

    def _watch_probe(self):
        """A probe that never trips (flat battery, unplugged, wrong input) would drive
        the stylus into the part.  So the input has to be seen ON with the probe
        loaded - a finger tap on the stylus - before any job, and again after
        ARM_SECONDS or a tool change.  Every real hit renews it."""
        snap = self.snap
        if snap.get("tool") != self.settings.get("probe_tool", 99):
            self._probe_ok_at = None
        elif snap.get("probe_val") or snap.get("probe_tripped") and self._busy():
            self._probe_ok_at = self._clock()

    def _probe_alive(self):
        if self._probe_ok_at is not None and self._clock() - self._probe_ok_at < ARM_SECONDS:
            return True
        self._status("tap the probe stylus with a finger first, to show it is working", "bad")
        return False

    def _pose(self):
        pos = self.snap.get("pos", (0.0, 0.0, 0.0))
        return (pos[0], pos[1]), pos[2]

    def _to_machine(self, pixel, pose_xy, pose_z, surface_z):
        return self.model.pixel_to_machine(pixel, pose_xy, pose_z, surface_z)

    def _shape_machine(self, surface_z):
        """The drawn shape in machine XY for a given part-top height."""
        s = self.shape
        pts = [self._to_machine(p, s["pose_xy"], s["pose_z"], surface_z) for p in s["pixels"]]
        if s["kind"] == MODE_RECT:
            return pts
        radius = float(((pts[0][0] - pts[1][0]) ** 2 + (pts[0][1] - pts[1][1]) ** 2) ** 0.5)
        return pts[0], radius

    # ---- periodic ------------------------------------------------------------
    def _tick(self):
        if not self.isVisible():
            if self.capture._run and not self._busy():
                self.capture.stop()
            if not self._busy():
                return
        elif not self.capture._run:
            self.capture.start()
        if self.machine is not None:
            try:
                self.snap = self.machine.poll()
            except Exception as exc:
                self.snap = {}
                self._status("linuxcnc not answering: %s" % exc, "bad")
            self._watch_probe()
        if self._busy():
            state = self.seq.tick()
            done, total = self.seq.progress()
            if state == sq.RUNNING:
                self._status("probing %d of %d" % (min(done + 1, total), total))
            else:
                self._finish_job()
        if not self._frozen:
            frame, stamp = self.capture.latest()
            if frame is not None and stamp != self._last_stamp:
                self._last_stamp = stamp
                self.view.set_frame(frame)
            elif frame is None:
                self.view.message = (self.capture.error or "WAITING FOR CAMERA").upper()
        self._update_overlays()
        self._update_buttons()

    def _update_buttons(self):
        busy = self._busy()
        ready = self.model is not None and self.shape is not None and not busy
        self.btnProbe.setEnabled(bool(ready))
        self.btnSet.setEnabled(bool(self.result and self.result.get("g10") and not busy))
        for b in (self.btnTable, self.btnViewZ, self.btnMark, self.btnCalSolve):
            b.setEnabled(not busy)

    def _update_overlays(self):
        v = self.view
        v.polys, v.marks = [], []
        v.cross = tuple(self.model.d["p0"]) if (self.model and self.model.kind == "head") else None
        if self.mode == MODE_CAL:
            v.marks = [(s["pixel"], "#fcaf3e") for s in self.cal_shots]
            return
        if self.model is None or not self.snap:
            return
        pose_xy, pose_z = self._pose()
        try:
            surf = self.result["surface_z"] if self.result else self._surface_guess()
            if surf is None:
                return
            back = lambda xy: tuple(self.model.machine_to_pixel(xy, pose_xy, pose_z, surf))
            if self.shape is not None and self.result is None:
                if self.shape["kind"] == MODE_RECT:
                    v.polys.append(([back(p) for p in self._shape_machine(surf)], "#fcaf3e", True))
                else:
                    c, r = self._shape_machine(surf)
                    ring = [(c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)))
                            for a in range(0, 360, 10)]
                    v.polys.append(([back(p) for p in ring], "#fcaf3e", True))
            if self.seq is not None:
                for m in self.seq.moves:
                    v.polys.append(([back(m.start), back(m.end)], "#729fcf", False))
                v.marks += [(back(t), "#ef2929") for t in self.seq.trips]
            if self.result and "corners" in self.result:
                v.polys.append(([back(p) for p in self.result["corners"]], "#8ae234", True))
            if self.result and self.result.get("origin_xy") is not None:
                v.marks.append((back(self.result["origin_xy"]), "#8ae234"))
        except Exception as exc:              # drawing must never take the tab down
            LOG.debug("cam_probe overlay: %s", exc)
        v.update()

    # ---- page / mode ---------------------------------------------------------
    def _on_page(self, button):
        index = self._page_group.id(button)
        if self._busy():
            self.btnPageProbe.setChecked(True)
            return
        self.pages.setCurrentIndex(index)
        self.mode = MODE_CAL if index == 1 else self._mode_buttons[max(self._mode_group.checkedId(), 0)]
        if index == 1:
            self._cal_text()

    def _on_mode(self, button):
        self.mode = self._mode_buttons[self._mode_group.id(button)]
        self.view.drag_shape = self.mode

    def _on_freeze(self):
        self._frozen = bool(self.btnFreeze.isChecked())

    def _on_clear(self):
        if self._busy():
            return
        self.shape, self.result, self.seq = None, None, None
        self.lblResult.setText("")
        self._status("draw around the part")

    # ---- mouse on the picture ---------------------------------------------------
    def _need_model(self):
        if self.model is None:
            self._status("calibrate the camera first", "bad")
            return False
        if self.model.kind == "head" and self._surface_guess() is None:
            self._status("teach the table height first (set table)", "bad")
            return False
        if not self.snap:
            self._status("no machine position", "bad")
            return False
        return True

    def _on_click(self, px, py):
        if self._busy():
            return
        if self.mode == MODE_CAL:
            return self._cal_click(px, py)
        if self.mode == MODE_MOVE:
            return self._move_here(px, py)
        self._status("drag a box around the part" if self.mode == MODE_RECT
                     else "drag from the centre of the round part to its rim")

    def _on_drag(self, ax, ay, bx, by):
        if self._busy() or self.mode not in (MODE_RECT, MODE_CIRCLE) or not self._need_model():
            return
        pose_xy, pose_z = self._pose()
        pixels = vm.rect_corners((ax, ay), (bx, by)) if self.mode == MODE_RECT else [(ax, ay), (bx, by)]
        self.shape = dict(kind=self.mode, pixels=pixels, pose_xy=pose_xy, pose_z=pose_z)
        self.result, self.seq = None, None
        self.lblResult.setText("")
        self._status("press probe", "ok")

    def _move_here(self, px, py):
        if not self._need_model():
            return
        snap = self.snap
        if snap.get("estop") or not snap.get("enabled") or not snap.get("idle") \
                or not all(snap.get("homed", (0, 0, 0))[:3]):
            return self._status("machine must be on, homed and idle to move", "bad")
        pose_xy, pose_z = self._pose()
        if pose_z < self.settings["view_z"] - 0.5:
            return self._status("raise z to the view height first: move here only works up there", "bad")
        target = self._to_machine((px, py), pose_xy, pose_z, self._surface_guess())
        spindle = self.model.spindle_xy_to_center(target, self.model.d["p0"], pose_z, self._surface_guess())
        for k, name in ((0, "x"), (1, "y")):
            lo, hi = self.settings["limits"][k]
            if not lo + 1 <= spindle[k] <= hi - 1:
                return self._status("that point is outside %s travel" % name, "bad")
        self.machine.mdi("G53 G0 X%.3f Y%.3f" % (spindle[0], spindle[1]))
        self._status("moving the camera over that point")

    # ---- probing -------------------------------------------------------------
    def _new_seq(self):
        self._read_fields()
        self._save()
        return sq.Sequencer(self.machine, self.settings,
                            cal_offset=cam_machine.read_var(VAR_FILE, P_CAL_OFFSET, 0.0))

    def _on_probe(self):
        if self._busy() or self.shape is None or not self._need_model() or not self._probe_alive():
            return
        touch = bool(self.btnTouchZ.isChecked())
        if not touch and self.last_surface_z is None:
            return self._status("no part height yet: turn touch top for z on", "bad")
        kind = self.shape["kind"]

        def middle(surface_z):
            shape = self._shape_machine(surface_z)
            if kind == MODE_RECT:
                return (sum(p[0] for p in shape) / 4.0, sum(p[1] for p in shape) / 4.0)
            return shape[0]

        job = dict(shape="rect" if kind == MODE_RECT else "circle", outline=self._shape_machine,
                   z_point=middle if touch else None, surface_z=self.last_surface_z)
        self.result = None
        self.seq = self._new_seq()
        try:
            self.seq.start(job)
        except sq.JobError as exc:
            self.seq = None
            self._status(str(exc), "bad")

    def _on_set_table(self):
        if self._busy() or not self.snap or not self._probe_alive():
            return
        pose_xy, _ = self._pose()
        self.seq = self._new_seq()
        self._table_job = True
        try:
            self.seq.start(dict(shape="z_only", z_point=lambda z: pose_xy,
                                z_floor_tip=Z_MIN_NOSE - self.snap.get("tool_length", 0.0)))
        except sq.JobError as exc:
            self.seq, self._table_job = None, False
            self._status(str(exc), "bad")

    def _on_stop(self):
        if self._busy():
            self.seq.stop("stopped")
            self._finish_job()
        elif self.machine is not None:
            self.machine.abort()

    def _finish_job(self):
        seq = self.seq
        table = self._table_job
        self._table_job = False
        if seq.state != sq.DONE:
            self._status(seq.message or "probing failed", "bad")
            return
        r = seq.result
        if table:
            self.settings["floor_z"] = round(r["surface_z"] + TABLE_MARGIN, 4)
            self.last_surface_z = None
            self.seq = None
            self._save()
            return self._status("table is at machine z %.3f" % r["surface_z"], "ok")
        self.result = r
        if r["z_touched"]:
            self.last_surface_z = r["surface_z"]
            self._save()
        lines = []
        if "size" in r:
            lines.append("SIZE  %.3f x %.3f     ANGLE  %.3f" % (r["size"][0], r["size"][1], r["angle_deg"]))
            lines.append("SQUARE WITHIN  %.2f DEG" % r["squareness_deg"])
        else:
            lines.append("DIAMETER  %.3f     ROUND WITHIN  %.3f" % (r["diameter"], r["residual"]))
        lines.append("ORIGIN  X %.3f   Y %.3f   (MACHINE)" % (r["origin_xy"][0], r["origin_xy"][1]))
        lines.append("TOP  Z %.3f%s" % (r["surface_z"], "" if r["z_touched"] else "   (NOT TOUCHED)"))
        lines.append(r["g10"])
        self.lblResult.setText("\n".join(lines))
        self._status("check the green outline, then set work offset", "ok")

    def _on_set_wcs(self):
        if self._busy() or not self.result or not self.result.get("g10"):
            return
        snap = self.snap
        if snap.get("estop") or not snap.get("enabled") or not snap.get("idle"):
            return self._status("machine must be on and idle to set the offset", "bad")
        self.machine.mdi(self.result["g10"])
        self._status("%s set" % WCS_NAMES[self.settings["wcs"] - 1], "ok")
        self.btnSet.setEnabled(False)
        self.result = dict(self.result, g10=None)

    def _on_set_view_z(self):
        if not self.snap:
            return
        self.settings["view_z"] = round(self._pose()[1], 3)
        self._save()
        self._status("view height is machine z %.1f" % self.settings["view_z"], "ok")

    # ---- calibration -----------------------------------------------------------
    def _cal_text(self, extra=""):
        lines = []
        if self.model is not None:
            d = self.model.d
            lines.append("SAVED: OFFSET X %.2f Y %.2f   LENS %.0f MM UP   FIT %.2f MM" % (
                d["c"][0], d["c"][1], d["D1"], max(d["rms_mm"])))
        if self.cal_target is None:
            lines.append("NO MARK YET")
        else:
            lines.append("MARK AT X %.3f  Y %.3f" % tuple(self.cal_target["xy"]))
            groups = vm.cluster_heights([s["head_z"] for s in self.cal_shots]) if self.cal_shots else []
            for z, idx in groups:
                lines.append("Z %.1f :  %d CLICKS" % (z, len(idx)))
        if extra:
            lines.append(extra)
        self.lblCal.setText("\n".join(lines))

    def _on_cal_mark(self):
        snap = self.snap
        if not snap or not all(snap.get("homed", (0, 0, 0))[:3]):
            return self._status("home the machine first", "bad")
        if snap.get("tool_length", 0.0) <= 1.0:
            return self._status("the tool in the spindle needs a length in the tool table", "bad")
        pose_xy, pose_z = self._pose()
        self.cal_target = dict(xy=pose_xy, surface_z=pose_z - snap["tool_length"])
        self.cal_shots, self._cal_checking = [], False
        self._cal_text()
        self._status("mark stored. raise z, then click the mark in the picture", "ok")

    def _cal_click(self, px, py):
        if self.cal_target is None:
            return self._status("press mark is under the tool first", "bad")
        pose_xy, pose_z = self._pose()
        if not self._cal_checking:
            self.cal_shots.append(dict(spindle_xy=pose_xy, head_z=pose_z, pixel=(px, py)))
            return self._cal_text()
        # after SOLVE AND SAVE a click is a check, not a new calibration point
        try:
            got = self._to_machine((px, py), pose_xy, pose_z, self.cal_target["surface_z"])
        except cm.CalibrationError as exc:
            return self._status(str(exc), "bad")
        err = math.hypot(got[0] - self.cal_target["xy"][0], got[1] - self.cal_target["xy"][1])
        self._cal_text("CHECK: THIS CLICK LANDS %.2f MM FROM THE MARK" % err)
        self._status("under 1 mm is good" if err < 1.0 else "over 1 mm: start over and click more carefully",
                     "ok" if err < 1.0 else "bad")

    def _on_cal_undo(self):
        if self.cal_shots:
            self.cal_shots.pop()
        self._cal_text()

    def _on_cal_clear(self):
        self.cal_target, self.cal_shots, self._cal_checking = None, [], False
        self._cal_text()

    def _on_cal_solve(self):
        if self.cal_target is None or not self.cal_shots:
            return self._status("nothing to solve yet", "bad")
        groups = vm.cluster_heights([s["head_z"] for s in self.cal_shots])
        shots = []
        for z, idx in groups:
            shots += [dict(self.cal_shots[i], head_z=z) for i in idx]
        try:
            model = cm.fit_head_camera(self.cal_target["xy"], self.cal_target["surface_z"], shots)
        except cm.CalibrationError as exc:
            return self._status(str(exc), "bad")
        self.model = model
        self.cal_shots, self._cal_checking = [], True
        self._save()
        self._cal_text("SAVED. CLICK THE MARK AGAIN TO CHECK IT.")
        self._status("camera calibrated: %.3f mm per pixel" % model.mm_per_pixel(
            shots[0]["head_z"], self.cal_target["surface_z"]), "ok")
