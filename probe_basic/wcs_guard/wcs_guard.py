"""
WCS GUARD - a big warning over Probe Basic when the loaded program's work
offset (G54-G59.3) is not the one active on the machine (issue #81).

- On file load (and RELOAD after a re-post) the file is scanned for G54-G59.3
  on a worker thread (wcs_scan.py), so a big file never stalls the screen.
- Re-checked four times a second against linuxcnc.stat: g5x_index (active
  offset), file (loaded program) and interp_state.
- Flashing red (DANGER): no G54-G59 in the program (it runs in whatever is
  active), or an offset it uses is all zeros.
  Steady red (MISMATCH): the program switches to another offset than the
  active one; it asks whether the right one was probed / set.
  Amber (NOTICE): several offsets, the first one is active.
  Every banner lists the offsets with their X Y Z (active one live from
  linuxcnc.stat, the others from linuxcnc.var, re-read every 2 s).
- Hidden while a program or MDI runs. Tap the banner to hide it; it comes back
  on the next file load or offset change.
- M2/M30 always reset LinuxCNC to G54. After the loaded program has run, that
  G54 does not raise MISMATCH (the program sets its own offset again on the
  next run). A new file or a re-post re-arms it. (REVERT: IGNORE M30 G54)
- Flashing red SCREEN AND G-CODE DISAGREE: an E-stop or drive fault near the end of
  a G55 job leaves the DRO on G55 while MDI, probing and the next G-code use G54
  (LinuxCNC has already read the M30). Selecting an offset clears it.
  (REVERT: STALE WCS)

Started by user_tabs/shop_hub (REVERT: WCS GUARD). Off: [DISPLAY]WCS_GUARD = 0.
Docs: docs/PROBE_BASIC_UI.md#wcs-guard
"""

import importlib.util
import os
import threading

from qtpy.QtCore import QEvent, QObject, Qt, QTimer, Signal
from qtpy.QtWidgets import QApplication, QFrame, QLabel, QMainWindow, QVBoxLayout

try:
    from qtpyvcp.utilities import logger
    LOG = logger.getLogger(__name__)
except Exception:                                   # offscreen preview / tests
    import logging
    LOG = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("wcs_scan", os.path.join(HERE, "wcs_scan.py"))
wcs_scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wcs_scan)

POLL_MS = 250
VAR_EVERY = 8                                       # re-read linuxcnc.var every 8 polls (2 s)
FLASH_MS = 600
INTERP_IDLE = 1                                     # linuxcnc.INTERP_IDLE
MODE_AUTO = 2                                       # linuxcnc.MODE_AUTO

STYLE = {
    wcs_scan.DANGER: dict(bg=("#c00000", "#ff1f1f"), fg="#ffffff", title=58, detail=28, h=0.30),
    wcs_scan.MISMATCH: dict(bg=("#c00000", "#c00000"), fg="#ffffff", title=48, detail=26, h=0.26),
    wcs_scan.NOTICE: dict(bg=("#e0a000", "#e0a000"), fg="#000000", title=34, detail=22, h=0.17),
}


class Banner(QFrame):
    """The warning itself: title, detail line and a hint; emits clicked when tapped."""

    clicked = Signal()

    def __init__(self, parent):
        super(Banner, self).__init__(parent)
        self.setObjectName("wcsGuardBanner")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 10, 18, 8)
        lay.setSpacing(2)
        self.title = QLabel()
        self.detail = QLabel()
        self.hint = QLabel("TAP TO HIDE UNTIL THE FILE, THE OFFSET OR THIS WARNING CHANGES")
        for lbl in (self.title, self.detail, self.hint):
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setWordWrap(True)
            lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            lay.addWidget(lbl)
        self.level = None
        self._flash = 0
        self.hide()

    def show_verdict(self, level, title, detail):
        if (level, title, detail) == (self.level, self.title.text(), self.detail.text()):
            return
        self.level = level
        self.title.setText(title)
        self.detail.setText(detail)
        self._paint()

    def flash(self):
        self._flash ^= 1
        self._paint()

    def _paint(self):
        s = STYLE[self.level]
        bg = s["bg"][self._flash]
        self.setStyleSheet(
            "#wcsGuardBanner { background: %s; border: 4px solid #000000; }"
            "QLabel { color: %s; font-family: BebasKai; background: transparent; }" % (bg, s["fg"]))
        self.title.setStyleSheet("font-size: %dpx; font-weight: bold;" % s["title"])
        self.detail.setStyleSheet("font-size: %dpx;" % s["detail"])
        self.hint.setStyleSheet("font-size: 18px;")

    def mousePressEvent(self, event):
        self.clicked.emit()
        event.accept()


class WcsGuard(QObject):
    """Watches linuxcnc.stat and keeps the banner in step with it."""

    def __init__(self, window, stat, scan=None, poll_ms=POLL_MS, var_path=None):
        super(WcsGuard, self).__init__(window)
        self.window = window
        self.stat = stat
        self.var_path = var_path
        self._var = {}
        self._var_count = 0
        self.scan = scan or wcs_scan.scan_file
        self.banner = Banner(window)
        self.banner.clicked.connect(self._dismiss)
        window.installEventFilter(self)

        self._file_key = None       # (path, mtime) of the loaded program
        self._used = None           # offsets the program uses, None until scanned
        self._result = None         # (file_key, used) handed back by the worker
        self._lock = threading.Lock()
        self._stale = 0             # polls in a row with the interpreter on another offset (REVERT: STALE WCS)
        self._state = None          # (file_key, active) the banner was last judged for
        self._dismissed = None
        self._ran_key = None        # file_key of the program that last ran in Auto (REVERT: IGNORE M30 G54)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(poll_ms)
        self.flasher = QTimer(self)
        self.flasher.timeout.connect(self._flash)
        self.flasher.start(FLASH_MS)

    # ---- polling -------------------------------------------------------
    def tick(self):
        try:
            self.stat.poll()
            path = self.stat.file or ""
            active = int(self.stat.g5x_index)
            live = tuple(float(v) for v in self.stat.g5x_offset[:3])
            busy = int(self.stat.interp_state) != INTERP_IDLE
            auto = int(self.stat.task_mode) == MODE_AUTO
            interp = _interp_wcs(self.stat.gcodes)
        except Exception as exc:
            LOG.debug("wcs_guard: stat poll failed: %s", exc)
            return

        key = self._key_for(path)
        if key != self._file_key:
            self._file_key = key
            self._used = None
            if key is not None:
                self._start_scan(key)
        with self._lock:
            if self._result is not None and self._result[0] == self._file_key:
                self._used = self._result[1]
                self._result = None

        if self.var_path and self._var_count % VAR_EVERY == 0:
            self._var = wcs_scan.offsets_from_var(self.var_path)
        self._var_count += 1
        offsets = dict(self._var)
        offsets[active] = live

        v = None
        if self._file_key is not None and self._used is not None:
            v = wcs_scan.verdict(self._used, active, offsets)
        # START REVERT: IGNORE M30 G54 - the program ran, and M2/M30 put LinuxCNC in G54
        if busy and auto and self._file_key is not None:
            self._ran_key = self._file_key
        if (v is not None and v[0] == wcs_scan.MISMATCH and active == 1
                and self._ran_key is not None and self._ran_key == self._file_key):
            v = None
        # END REVERT: IGNORE M30 G54

        # START REVERT: STALE WCS (2026-12-31)
        self._stale = self._stale + 1 if (not busy and interp and interp != active) else 0
        if self._stale >= 4:                        # 1 s, so a normal change never shows it
            shown, used = _wcs_name(active), _wcs_name(interp)
            v = (wcs_scan.DANGER, "SCREEN SHOWS %s, G-CODE USES %s" % (shown, used),
                 "Left over from an E-stop or fault. Type %s in MDI (or the one you want) before "
                 "you move, probe or set zero." % shown)
        # END REVERT: STALE WCS

        # A tap hides the banner until anything in it changes: the file, the
        # active offset, or the warning itself (e.g. an offset re-probed).
        state = (self._file_key, active, v)
        if state != self._state:
            self._state = state
            if self._dismissed != state:
                self._dismissed = None
        if v is None or busy or self._dismissed == state:
            self.banner.hide()
            return
        self.banner.show_verdict(*v)
        self._place()
        self.banner.show()
        self.banner.raise_()

    @staticmethod
    def _key_for(path):
        if not path or not os.path.isfile(path):
            return None
        try:
            return (path, os.path.getmtime(path))
        except OSError:
            return None

    def _start_scan(self, key):
        def work():
            try:
                used = self.scan(key[0])
            except Exception as exc:
                LOG.warning("wcs_guard: cannot scan %s: %s", key[0], exc)
                used = None
            with self._lock:
                self._result = (key, used)
        threading.Thread(target=work, name="wcs_guard_scan", daemon=True).start()

    # ---- banner --------------------------------------------------------
    def _dismiss(self):
        self._dismissed = self._state
        self.banner.hide()

    def _flash(self):
        if self.banner.isVisible() and self.banner.level == wcs_scan.DANGER:
            self.banner.flash()

    def _place(self):
        w, h = self.window.width(), self.window.height()
        bw = int(w * 0.62)
        bh = max(int(h * STYLE[self.banner.level]["h"]), self.banner.sizeHint().height())
        self.banner.setGeometry((w - bw) // 2, int(h * 0.18), bw, bh)

    def eventFilter(self, obj, event):
        if obj is self.window and event.type() == QEvent.Resize and self.banner.isVisible():
            self._place()
        return False


def _interp_wcs(gcodes):
    """1..9 for the G54..G59.3 the interpreter has active (stat.gcodes: 540, 550, ... 591), or 0."""
    for g in gcodes:
        if g in _G5X:
            return _G5X.index(g) + 1
    return 0


_G5X = (540, 550, 560, 570, 580, 590, 591, 592, 593)


def _wcs_name(index):
    g = _G5X[index - 1]
    return "G%d.%d" % divmod(g, 10) if g % 10 else "G%d" % (g // 10)


def _main_window(widget):
    win = widget.window() if widget is not None else None
    if isinstance(win, QMainWindow):
        return win
    for top in QApplication.topLevelWidgets():
        if isinstance(top, QMainWindow):
            return top
    return win


def install(widget):
    """Start the guard on the main window that holds `widget`; returns it, or None."""
    try:
        import linuxcnc
        ini = linuxcnc.ini(os.environ["INI_FILE_NAME"])
        if (ini.find("DISPLAY", "WCS_GUARD") or "1").strip() == "0":
            LOG.info("wcs_guard: off ([DISPLAY]WCS_GUARD = 0)")
            return None
        win = _main_window(widget)
        if win is None:
            LOG.warning("wcs_guard: main window not found")
            return None
        ini_dir = os.path.dirname(os.environ["INI_FILE_NAME"])
        var = ini.find("RS274NGC", "PARAMETER_FILE") or "linuxcnc.var"
        return WcsGuard(win, linuxcnc.stat(), var_path=os.path.join(ini_dir, var))
    except Exception as exc:
        LOG.warning("wcs_guard: not started: %s", exc)
        return None
