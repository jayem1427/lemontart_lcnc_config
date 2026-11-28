"""Finds and loads the tabs the MORE hub hosts.  No Qt in here.

A hosted tab is laid out exactly like a Probe Basic user tab:

    probe_basic/hub_tabs/<name>/<name>.py     with   class UserTab(QWidget)

so moving a tab between user_tabs/ (its own top-level tab) and hub_tabs/
(a button inside MORE) is one `git mv`, no code change.
"""

import importlib.util
import os
import sys
import traceback

ORDER_FILE = "order.txt"


def discover(hub_dir):
    """[(name, path to <name>.py)] for every well-formed folder, in display order.

    Folders without their matching .py are skipped, not fatal: a branch switch
    leaves `__pycache__`-only folders behind, and that must not stop startup.
    order.txt (one folder name per line, optional) sets the button order;
    anything not listed follows alphabetically.
    """
    found = {}
    try:
        names = sorted(os.listdir(hub_dir))
    except OSError:
        return []
    for name in names:
        path = os.path.join(hub_dir, name, name + ".py")
        if not name.startswith((".", "_")) and os.path.isfile(path):
            found[name] = path
    order = []
    try:
        with open(os.path.join(hub_dir, ORDER_FILE), "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#")[0].strip()
                if line in found and line not in order:
                    order.append(line)
    except OSError:
        pass
    order += [n for n in sorted(found) if n not in order]
    return [(n, found[n]) for n in order]


def title_for(name, widget=None):
    """Button text: the tab's windowTitle if it has one, else the folder name."""
    text = ""
    if widget is not None:
        try:
            text = widget.windowTitle() or ""
        except Exception:
            text = ""
    return (text or name.replace("_", " ")).upper()


def load(name, path):
    """Import one tab and build its UserTab.  Returns (widget, None) or (None, error text).

    Never raises: a broken tab must cost its own page, not Probe Basic.
    """
    module_name = "hub_tab." + name
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module.UserTab(), None
    except Exception:
        sys.modules.pop(module_name, None)
        return None, traceback.format_exc()
