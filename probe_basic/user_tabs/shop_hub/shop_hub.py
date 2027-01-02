"""
MORE - one Probe Basic tab that holds several custom tabs.

Probe Basic's tab bar is full.  Instead of one top-level tab per feature, any
tab folder placed in probe_basic/hub_tabs/ shows up here as a button along
the top.  The existing tabs in user_tabs/ are not touched.

- A hosted tab is built the first time it is shown, so it costs nothing at
  startup.
- If a hosted tab fails to load, its page shows the error.  Probe Basic and
  the other tabs keep working.  (A broken tab in user_tabs/ stops Probe Basic
  from starting.)
- The last page you used is remembered in probe_basic/hub_tabs/.last

Docs: docs/PROBE_BASIC_UI.md#more-tabs-the-more-hub
"""

import importlib.util
import os

from qtpy import uic
from qtpy.QtCore import Qt, QTimer
from qtpy.QtGui import QFontDatabase
from qtpy.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QPushButton, QStackedWidget,
                            QTabWidget, QWidget)

from qtpyvcp.utilities import logger

LOG = logger.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
PB_FONT_PATH = "/usr/share/fonts/truetype/BebasKai.ttf"
HUB_DIR = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "hub_tabs"))
LAST_FILE = os.path.join(HUB_DIR, ".last")

_spec = importlib.util.spec_from_file_location("shop_hub_loader", os.path.join(HERE, "hub_loader.py"))
hub_loader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hub_loader)

# START REVERT: PREVIEW TOOLS (2027-01-01). 3D preview on the newer planner build.
try:
    _spec = importlib.util.spec_from_file_location("shop_hub_preview_tools",
                                                   os.path.join(HERE, "preview_tools.py"))
    _preview_tools = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_preview_tools)
    if _preview_tools.install():
        LOG.info("shop_hub: 3D preview tool lookup adapted to this LinuxCNC build")
except Exception as exc:            # the preview must never stop Probe Basic from starting
    LOG.warning("shop_hub: preview tool patch failed: %s", exc)
# END REVERT: PREVIEW TOOLS


class UserTab(QWidget):
    def __init__(self, parent=None):
        super(UserTab, self).__init__(parent)
        uic.loadUi(os.path.join(HERE, "shop_hub.ui"), self)
        self.setObjectName("TEACH_POINTS")   # tab text: "TEACH POINTS"
        if os.path.exists(PB_FONT_PATH):
            QFontDatabase.addApplicationFont(PB_FONT_PATH)
        try:
            with open(os.path.join(HERE, "shop_hub.qss"), "r", encoding="utf-8") as fh:
                self.setStyleSheet(fh.read())
        except OSError as exc:
            LOG.warning("shop_hub: no stylesheet: %s", exc)
        self.setAttribute(Qt.WA_StyledBackground, True)

        self.tabs = hub_loader.discover(HUB_DIR)      # [(name, path)]
        self.pages = {}                               # name -> index in the stack
        self.buttons = {}

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.rootLayout.addLayout(bar)
        self.stack = QStackedWidget()
        self.rootLayout.addWidget(self.stack, 1)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for i, (name, _path) in enumerate(self.tabs):
            btn = QPushButton(hub_loader.title_for(name))
            btn.setObjectName("hubButton")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)
            self.group.addButton(btn, i)
            self.buttons[name] = btn
            bar.addWidget(btn)
        bar.addStretch(1)
        self.group.buttonClicked.connect(self._on_button)

        self.blank = self._message(
            "NOTHING HERE YET\n\nPUT A TAB FOLDER IN probe_basic/hub_tabs/ AND RESTART"
            if not self.tabs else "")
        self.stack.addWidget(self.blank)

        self._opened = False
        # START REVERT: HIDE_TABS - runs once the event loop starts, after every tab is added
        QTimer.singleShot(0, self._hide_tabs)
        # END REVERT: HIDE_TABS
        # START REVERT: PARK BUTTON LABEL (2026-12-23, issue #80)
        QTimer.singleShot(0, self._rename_park_button)
        # END REVERT: PARK BUTTON LABEL
        # START REVERT: WCS GUARD (issue #81) - work offset mismatch banner, probe_basic/wcs_guard/
        QTimer.singleShot(0, self._start_wcs_guard)
        # END REVERT: WCS GUARD
        # START REVERT: REMOTE LOAD (2026-12-24) - scripts/pb_load.py, probe_basic/remote_load/
        QTimer.singleShot(0, self._start_remote_load)
        # END REVERT: REMOTE LOAD
        # START REVERT: HOME PROMPT (2026-12-27) - YES/NO "home the machine?" at machine on, probe_basic/home_prompt/
        QTimer.singleShot(0, self._start_home_prompt)
        # END REVERT: HOME PROMPT
        # START REVERT: PARK AFTER HOME (issue #83) - probe_basic/park_after_home/
        QTimer.singleShot(0, self._start_park_after_home)
        # END REVERT: PARK AFTER HOME
        # START REVERT: SCREEN LOAD (2027-01-01) - lighter redraw and its test, probe_basic/screen_load/
        QTimer.singleShot(3000, self._start_screen_load)
        # END REVERT: SCREEN LOAD

    # START REVERT: SCREEN LOAD (2027-01-01)
    def _start_screen_load(self):
        """Load probe_basic/screen_load/screen_load.py. Does nothing with the settings as shipped."""
        try:
            path = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "screen_load", "screen_load.py"))
            spec = importlib.util.spec_from_file_location("screen_load", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._screen_load = mod.install(self)
        except Exception as exc:
            LOG.warning("SCREEN LOAD: not started: %s", exc)
    # END REVERT: SCREEN LOAD

    # START REVERT: HOME PROMPT (2026-12-27)
    def _start_home_prompt(self):
        """Load probe_basic/home_prompt/home_prompt.py: asks to home when the machine comes on unhomed."""
        try:
            path = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "home_prompt", "home_prompt.py"))
            spec = importlib.util.spec_from_file_location("home_prompt", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._home_prompt = mod.install(self)
        except Exception as exc:
            LOG.warning("HOME PROMPT: not started: %s", exc)
    # END REVERT: HOME PROMPT

    # START REVERT: PARK AFTER HOME (issue #83)
    def _start_park_after_home(self):
        """Load probe_basic/park_after_home/park_after_home.py. Off unless [DISPLAY]PARK_AFTER_HOME = 1."""
        try:
            path = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "park_after_home", "park_after_home.py"))
            spec = importlib.util.spec_from_file_location("park_after_home", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._park_after_home = mod.install(self)
        except Exception as exc:
            LOG.warning("PARK AFTER HOME: not started: %s", exc)
    # END REVERT: PARK AFTER HOME

    # START REVERT: REMOTE LOAD (2026-12-24)
    def _start_remote_load(self):
        """Load probe_basic/remote_load/remote_load.py: lets scripts/pb_load.py load programs."""
        try:
            path = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "remote_load", "remote_load.py"))
            spec = importlib.util.spec_from_file_location("remote_load", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._remote_load = mod.install(self)
        except Exception as exc:
            LOG.warning("REMOTE LOAD: not started: %s", exc)
    # END REVERT: REMOTE LOAD

    # START REVERT: WCS GUARD (issue #81)
    def _start_wcs_guard(self):
        """Load probe_basic/wcs_guard/wcs_guard.py and start it on the main window."""
        try:
            path = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "wcs_guard", "wcs_guard.py"))
            spec = importlib.util.spec_from_file_location("wcs_guard", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._wcs_guard = mod.install(self)
        except Exception as exc:
            LOG.warning("WCS GUARD: not started: %s", exc)
    # END REVERT: WCS GUARD

    # START REVERT: HIDE_TABS
    def _hide_tabs(self):
        """Hide the main tabs named in [DISPLAY]HIDE_TABS (comma list of tab texts).

        Hidden, not deleted: the tab is still built, it just has no button.
        Remove a name from the INI and restart to get it back.
        """
        try:
            import linuxcnc
            raw = linuxcnc.ini(os.environ["INI_FILE_NAME"]).find("DISPLAY", "HIDE_TABS") or ""
        except Exception as exc:
            LOG.warning("HIDE_TABS: cannot read the INI: %s", exc)
            return
        wanted = {" ".join(t.split()).upper() for t in raw.split(",") if t.strip()}
        if not wanted:
            return
        tw = self.parentWidget()
        while tw is not None and not isinstance(tw, QTabWidget):
            tw = tw.parentWidget()
        if tw is None:
            LOG.warning("HIDE_TABS: main tab widget not found")
            return
        hidden = set()
        for i in range(tw.count()):
            text = " ".join(tw.tabText(i).split()).upper()
            if text in wanted:
                tw.setTabVisible(i, False)
                hidden.add(text)
        if wanted - hidden:
            LOG.warning("HIDE_TABS: no tab named %s", ", ".join(sorted(wanted - hidden)))
    # END REVERT: HIDE_TABS

    # START REVERT: PARK BUTTON LABEL (2026-12-23, issue #80)
    def _rename_park_button(self):
        """Probe Basic's GO TO G30 button runs go_to_g30.ngc, which now parks.

        The label lives in Probe Basic's own probe_basic.ui (system package), so
        it is changed here at startup instead of editing that file.
        """
        try:
            from qtpy.QtWidgets import QApplication, QAbstractButton
            found = 0
            for top in QApplication.topLevelWidgets():
                for btn in top.findChildren(QAbstractButton, "go_to_g30_button"):
                    btn.setText("PARK")
                    btn.setToolTip("Spindle and coolant off, Z to the top, then X Y to JOB PARK")
                    found += 1
            if not found:
                LOG.warning("PARK label: go_to_g30_button not found")
        except Exception as exc:
            LOG.warning("PARK label: %s", exc)
    # END REVERT: PARK BUTTON LABEL

    def showEvent(self, event):
        """Build the remembered page the first time MORE itself is opened, not at startup."""
        super(UserTab, self).showEvent(event)
        if self._opened or not self.tabs:
            return
        self._opened = True
        names = [n for n, _ in self.tabs]
        last = self._read_last()
        self.show_tab(last if last in names else names[0], remember=False)

    def _message(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("hubMessage")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return lbl

    def _read_last(self):
        try:
            with open(LAST_FILE, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    def _on_button(self, button):
        index = self.group.id(button)
        if 0 <= index < len(self.tabs):
            self.show_tab(self.tabs[index][0])

    def show_tab(self, name, remember=True):
        """Show a hosted tab, building it on first use."""
        paths = dict(self.tabs)
        if name not in paths:
            return
        if name not in self.pages:
            widget, error = hub_loader.load(name, paths[name])
            if widget is None:
                LOG.error("shop_hub: %s failed to load:\n%s", name, error)
                widget = self._message("%s DID NOT LOAD\n\n%s" % (name.upper(), error))
            else:
                self.buttons[name].setText(hub_loader.title_for(name, widget))
                # hosted tabs are drawn for the full 1645x619 page; let them shrink to fit
                try:
                    widget.setMaximumSize(16777215, 16777215)
                except Exception:
                    pass
            self.pages[name] = self.stack.addWidget(widget)
        self.buttons[name].setChecked(True)
        self.stack.setCurrentIndex(self.pages[name])
        if remember:
            try:
                with open(LAST_FILE, "w", encoding="utf-8") as fh:
                    fh.write(name + "\n")
            except OSError:
                pass
