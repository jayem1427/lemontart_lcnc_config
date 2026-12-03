#!/usr/bin/env python3
"""Render the README screenshots from the real Probe Basic tab code, offscreen.

    QT_QPA_PLATFORM=offscreen python3 scripts/render_readme_screens.py

Needs PyQt5, pyqtgraph, numpy and qtpy, and no LinuxCNC: scripts/_render_stubs.py
stands in for linuxcnc, hal, qtpyvcp and the drives. Plots are fed from logged
data in logs/ (see PAGES below). Writes PNGs to docs/assets/readme/.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import importlib.util
import json
import logging
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _render_stubs as rs  # noqa: E402

rs.install_all()

from qtpy.QtCore import Qt  # noqa: E402
from qtpy.QtGui import QColor, QFont, QFontDatabase, QPalette  # noqa: E402
from qtpy.QtWidgets import (  # noqa: E402
    QApplication, QLayout, QMessageBox, QVBoxLayout, QWidget,
)

REPO = rs.REPO
OUT_DIR = os.path.join(REPO, "docs", "assets", "readme")
TAB_W, TAB_H = 1645, 619          # tab area on the mill's screen
HUB_H = TAB_H - 40                # a hub page loses the hub's own tab bar
PB_FONT = "BebasKai"
FONT_CANDIDATES = [
    os.path.join(HERE, "fonts", "BebasKai.ttf"),  # vendored, SIL OFL (fonts/OFL.txt)
    "/usr/share/fonts/truetype/BebasKai.ttf",   # where Probe Basic installs it
    os.path.expanduser("~/.local/share/fonts/BebasKai.ttf"),
]

GLYPH_FALLBACK = ["DejaVu Sans", "Segoe UI Symbol", "Segoe UI", "Arial"]

ONE_CLICK_X = os.path.join(REPO, "logs", "tuning", "one_click", "20261127_233356_X")
SIGNAL_LOG = os.path.join(
    REPO, "logs", "signals", "20261125_025312_Reducer_-_1_Setup_H67.ngc.csv.gz")

# Dialogs the tab code tried to open (QMessageBox is answered, never shown).
DIALOGS: list = []


def _record_dialog(kind):
    def box(parent, title, text, *a, **k):
        DIALOGS.append(f"{kind}: {title}: {text.splitlines()[0] if text else ''}")
        return QMessageBox.No if kind == "question" else QMessageBox.Ok
    return staticmethod(box)


for _kind in ("information", "warning", "critical", "question"):
    setattr(QMessageBox, _kind, _record_dialog(_kind))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_tab(kind: str, name: str):
    """Import probe_basic/<kind>/<name>/<name>.py the way Probe Basic does."""
    path = os.path.join(REPO, "probe_basic", kind, name, name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def host_for(tab: QWidget, height: int) -> QWidget:
    """A fixed-size dark host, like the tab area: an oversized tab gets clipped."""
    host = QWidget()
    pal = host.palette()
    pal.setColor(QPalette.Window, QColor("#2e3436"))
    host.setPalette(pal)
    host.setAutoFillBackground(True)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSizeConstraint(QLayout.SetNoConstraint)
    lay.addWidget(tab)
    host.setFixedSize(TAB_W, height)
    host.show()
    settle()
    return host


def settle(rounds: int = 5) -> None:
    app = QApplication.instance()
    for _ in range(rounds):
        app.processEvents()


def read_ferr_csv(path: str):
    """(fs_hz, [mm]) from a one-click capture (header '# axis=X fs_hz=1000 ...')."""
    with open(path, encoding="utf-8") as fh:
        meta = dict(kv.split("=", 1) for kv in fh.readline().lstrip("# ").split() if "=" in kv)
        fh.readline()  # column name
        values = [float(line) for line in fh if line.strip()]
    return float(meta.get("fs_hz", 1000)), values


class ReplayRtStream:
    """Stands in for rt_capture.RtStream (halsampler on sampler.0) with a logged capture."""

    def __init__(self, seconds: float = 20.0, fs_hz=None):
        self.fs_hz = REPLAY["fs"]
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def healthy(self):
        return self.running

    def snapshot(self, axis: str, seconds: float = 10.0):
        import rt_capture
        n = int(seconds * self.fs_hz)
        cap = rt_capture.AxisCapture(axis=axis, fs_hz=self.fs_hz)
        cap.ferr_counts = list(REPLAY["counts"][-n:])
        return cap


REPLAY = {"fs": 1000.0, "counts": []}


# ---------------------------------------------------------------------------
# Servo Tuning
# ---------------------------------------------------------------------------

def servo_tab(replay_csv: str = None, stop_at_peak: bool = False):
    """Servo tab with X's logged FERR fed through its own 1 kHz poll.

    stop_at_peak ends the replay 0.1 s after the largest error, so the 0.2 s
    strip chart shows the move instead of the standstill at the end.
    """
    import a6_servo_tune as st
    mod = load_tab("user_tabs", "servo_tuner")
    mod.RtStream = ReplayRtStream
    mod.sampler_available = lambda: True
    tab = mod.UserTab()
    host = host_for(tab, TAB_H)
    if replay_csv:
        fs, mm = read_ferr_csv(replay_csv)
        scale = float(st.AXES["X"]["scale"])
        counts = [round(v * scale) for v in mm]
        if stop_at_peak:
            peak = max(range(len(counts)), key=lambda i: abs(counts[i]))
            counts = counts[:peak + int(0.1 * fs)]
        REPLAY.update(fs=fs, counts=counts)
        pin = st.drive_ferr_counts_halpin("X")
        tab.log_button.click()                       # START PLOT
        tab._ferr_timer.setInterval(10 ** 9)         # time stands still; we feed the samples
        for c in counts:
            rs.HAL_PINS[pin] = (lambda v=c: v)
            tab._poll_ferr()
        settle()
    return mod, tab, host


def page_tuning_ferr():
    _, tab, host = servo_tab(os.path.join(ONE_CLICK_X, "17_verify.csv"), stop_at_peak=True)
    return host


def page_tuning_fft():
    """Real ANALYZE spectrum; the verdict chip and text are put back to their pre-ANALYZE state."""
    _, tab, host = servo_tab(os.path.join(ONE_CLICK_X, "17_verify.csv"))
    status = (tab.status_label.text(), tab.status_label.property("state"))
    hint = tab.resonance_label.text()
    tab.analyze_resonance_button.click()
    tab._set_status(*status)
    tab.resonance_label.setText(hint)
    settle()
    return host


def page_tuning_one_click():
    """X one-click on 2026-11-27 just finished: the result is rebuilt from its journal."""
    import a6_auto_tune as at
    _, tab, host = servo_tab(os.path.join(ONE_CLICK_X, "17_verify.csv"), stop_at_peak=True)
    with open(os.path.join(ONE_CLICK_X, "journal.json"), encoding="utf-8") as fh:
        journal = json.load(fh)
    final = [e for e in journal["events"] if e.get("kind") == "result"][-1]
    data = final["data"]
    status = final["message"].rsplit(":", 1)[-1].strip()
    csv_path = next(e["data"]["csv"] for e in journal["events"]
                    if isinstance(e.get("data"), dict) and "csv" in e["data"])
    result = at.OneClickResult(
        axis=journal["axis"], status=status, reason=data["reason"],
        journal_dir=os.path.dirname(csv_path),
        baseline_values=data["baseline_values"], final_values=data["final_values"],
        baseline_score=data["baseline_score"], final_score=data["final_score"],
        improvement_pct=data["improvement_pct"], preset_name=data.get("preset"),
        measurements=data.get("measurements", 0),
    )
    tab._set_one_click_running(True)
    tab.ocFinished.emit(result)
    settle()
    return host


def page_tuning_inertia():
    # No real inertia capture exists (docs/INERTIA_TUNING.md): the page is shown idle.
    _, tab, host = servo_tab()
    tab.btn_mode_inertia.click()
    settle()
    return host


# ---------------------------------------------------------------------------
# Logging (signal_monitor) fed from a logged program run
# ---------------------------------------------------------------------------

def _signal_rows():
    with gzip.open(SIGNAL_LOG, "rt", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def page_logging():
    import a6_servo_tune as st
    import hal_signal_logger as hsl
    lc = sys.modules["linuxcnc"]
    rows = _signal_rows()
    cfg = hsl.load_config(hsl.default_config_path())
    buf = cfg.live_buffer
    # Show the busiest stretch of the program: the buffer-long window with the
    # largest X+Y drive FERR energy.
    energy = [float(r["x_ferr_drive"] or 0) ** 2 + float(r["y_ferr_drive"] or 0) ** 2 for r in rows]
    best, run = 0, sum(energy[:buf])
    best_sum = run
    for i in range(buf, len(rows)):
        run += energy[i] - energy[i - buf]
        if run > best_sum:
            best, best_sum = i - buf + 1, run
    window = rows[best:best + buf]

    current = {}

    def on_poll(stat):
        row = current.get("row")
        if row is None:
            return
        stat.task_mode = lc.MODE_AUTO
        stat.interp_state = lc.INTERP_READING
        stat.file = "/home/jon/linuxcnc/nc_files/Reducer - 1 Setup H67.ngc"
        stat.current_line = int(float(row["line"] or 0))
        stat.current_vel = float(row["feed"] or 0) / 60.0
        pos = [float(row[f"{a}_pos"] or 0) for a in "xyza"]
        stat.joint_actual_position = tuple(pos) + (0.0,) * 5
        for j, a in enumerate("xyza"):
            stat.joint[j]["ferror_current"] = float(row[f"{a}_ferr"] or 0)

    rs.STAT_HOOKS.append(on_poll)

    def feed(row):
        current["row"] = row
        for axis in "XYZA":
            a = axis.lower()
            slave = st.AXES[axis]["slave"]
            scale = float(st.AXES[axis]["scale"])
            rs.HAL_PINS[st.drive_ferr_counts_halpin(axis)] = (lambda v=float(row[f"{a}_ferr_drive"] or 0) * scale: round(v))
            rs.HAL_PINS[f"lcec.0.{slave}.torque-fb"] = (lambda v=float(row[f"{a}_torque"] or 0): round(v * 10))
            rs.HAL_PINS[f"lcec.0.{slave}.vel-fb"] = (lambda v=float(row[f"{a}_vel"] or 0) * scale / 60.0: round(v))
        for ch in cfg.channels:
            if ch.id in row:
                rs.HAL_PINS[ch.pin] = (lambda v=float(row[ch.id] or 0) / (ch.scale or 1.0): v)

    mod = load_tab("user_tabs", "signal_monitor")
    tab = mod.UserTab()
    host = host_for(tab, TAB_H)
    feed(window[0])
    tab._tick()                                  # armed logger sees the program start
    tab.timer.stop()                             # time stands still; we feed the samples
    t0 = tab.logger._t0
    for row in window:
        feed(row)
        tab.logger._sample(t0 + float(row["t"]))
    tab._sync_controls()
    if not tab.axis_buttons["Y"].isChecked():
        tab.axis_buttons["Y"].click()            # show X and Y drive FERR
    if tab.plot_widget is not None:
        tab.plot_widget.refresh()
    settle()
    tab.timer.stop()
    rs.STAT_HOOKS.remove(on_poll)
    return host


# ---------------------------------------------------------------------------
# The other tabs: machine idle, homed, T3 loaded
# ---------------------------------------------------------------------------

def simple_page(kind, name, height=TAB_H):
    def page():
        mod = load_tab(kind, name)
        tab = mod.UserTab()
        host = host_for(tab, height)
        focus = QApplication.focusWidget()
        if focus is not None:
            focus.clearFocus()
        settle()
        return host
    return page


PAGES = {
    "tuning_ferr": page_tuning_ferr,
    "tuning_fft": page_tuning_fft,
    "tuning_one_click": page_tuning_one_click,
    "tuning_inertia": page_tuning_inertia,
    "tab_vise_zero": simple_page("user_tabs", "vise_zero"),
    "tab_vise_stop": simple_page("user_tabs", "vise_stop"),
    "tab_mql": simple_page("user_tabs", "mql_control"),
    "tab_logging": page_logging,
    "tab_laser_setter": simple_page("user_tabs", "laser_setter"),
    "tab_teach_points": simple_page("hub_tabs", "teach_points", HUB_H),
}

# Dialogs the real code opens on these pages (the screenshot shows the tab behind it).
EXPECTED_DIALOGS = {"tuning_one_click": ("information: One-click tune X",)}


def find_font(path):
    for p in ([path] if path else []) + FONT_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font", help="BebasKai .ttf (default: scripts/fonts/BebasKai.ttf)")
    ap.add_argument("--out", default=OUT_DIR, help="output folder (default docs/assets/readme)")
    ap.add_argument("--only", nargs="*", choices=sorted(PAGES), help="render just these")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR)

    out = os.path.abspath(args.out)
    rs.allow_writes_under(out)
    os.makedirs(out, exist_ok=True)
    app = QApplication(sys.argv[:1])

    font = find_font(args.font)
    if font is None:
        print("BebasKai font not found; pass --font /path/to/BebasKai.ttf", file=sys.stderr)
        return 2
    families = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(font))
    if not families:
        print(f"{font} could not be loaded", file=sys.stderr)
        return 2
    # The vendored dharmatype file registers as "Bebas Kai"; the QSS asks for
    # "BebasKai". Map one to the other, then fall back for glyphs it lacks
    # (arrows, Greek) the way fontconfig does on the mill.
    QFont.insertSubstitutions(PB_FONT, [f for f in families if f != PB_FONT] + GLYPH_FALLBACK)

    failed = []
    for name in args.only or PAGES:
        DIALOGS.clear()
        try:
            host = PAGES[name]()
        except Exception as exc:  # report and keep going
            logging.exception("page %s failed", name)
            failed.append(f"{name}: {exc}")
            continue
        unexpected = [d for d in DIALOGS
                      if not d.startswith(EXPECTED_DIALOGS.get(name, ("\0",)))]
        tab = host.layout().itemAt(0).widget()
        if tab.width() > host.width() or tab.height() > host.height():
            print(f"  note {name}: tab wants {tab.width()}x{tab.height()}, "
                  f"screen gives {host.width()}x{host.height()} (clipped as on the mill)")
        path = os.path.join(out, name + ".png")
        host.grab().save(path)
        print(f"wrote {os.path.relpath(path, REPO)}")
        for d in DIALOGS:
            print(f"  dialog {'(expected) ' if d not in unexpected else ''}{d}")
        if unexpected:
            failed.append(f"{name}: unexpected dialog")
        host.close()
        host.deleteLater()
        settle()
    if rs.EVENTS:
        print("stubbed / blocked:")
        for e in rs.EVENTS:
            print("  " + e)
    if failed:
        print("FAILED: " + "; ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
