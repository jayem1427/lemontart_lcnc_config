"""Offscreen stand-ins for LinuxCNC, HAL, QtPyVCP and the drives.

Used only by scripts/render_readme_screens.py. Nothing here touches a machine:
every subprocess call is refused, and every file write inside the repo is
redirected to a temp folder (so linuxcnc.var, coolant_tools.ini and the tuning
presets are never changed).
"""
from __future__ import annotations

import builtins
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import types
from typing import Callable, Dict, List, Optional

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
PB_DIR = os.path.join(REPO, "probe_basic")
PY_DIR = os.path.join(PB_DIR, "python")
INI_PATH = os.path.join(REPO, "ethercat_mill.ini")

LOG = logging.getLogger("render_stubs")

# Everything the stubs refused or redirected, for the end-of-run report.
EVENTS: List[str] = []


def _event(text: str) -> None:
    if text not in EVENTS:
        EVENTS.append(text)
    LOG.info(text)


# ---------------------------------------------------------------------------
# Guards: no subprocesses, no writes into the repo
# ---------------------------------------------------------------------------

_WRITE_SINK = tempfile.mkdtemp(prefix="pb_render_writes_")
_ALLOWED_WRITE_DIRS: List[str] = []
_real_open = builtins.open
_real_makedirs = os.makedirs


def allow_writes_under(path: str) -> None:
    """Let real writes through below *path* (the screenshot output folder)."""
    _ALLOWED_WRITE_DIRS.append(os.path.abspath(path))


def _redirect(path) -> str:
    """Map a write target inside the repo to the temp sink; others unchanged."""
    try:
        full = os.path.abspath(os.fspath(path))
    except TypeError:
        return path
    if not full.startswith(REPO + os.sep):
        return path
    if any(full.startswith(d + os.sep) or full == d for d in _ALLOWED_WRITE_DIRS):
        return path
    rel = os.path.relpath(full, REPO)
    target = os.path.join(_WRITE_SINK, rel)
    _real_makedirs(os.path.dirname(target), exist_ok=True)
    _event(f"write redirected: {rel}")
    return target


def _guarded_open(file, mode="r", *args, **kwargs):
    if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+"):
        file = _redirect(file)
    return _real_open(file, mode, *args, **kwargs)


def _wrap_two(fn):
    def inner(src, dst, *a, **k):
        return fn(src, _redirect(dst), *a, **k)
    return inner


def _wrap_one(fn, label):
    def inner(path, *a, **k):
        try:
            full = os.path.abspath(os.fspath(path))
        except TypeError:
            return fn(path, *a, **k)
        if full.startswith(REPO + os.sep) and not any(
            full.startswith(d + os.sep) for d in _ALLOWED_WRITE_DIRS
        ):
            _event(f"{label} blocked: {os.path.relpath(full, REPO)}")
            return None
        return fn(path, *a, **k)
    return inner


class _BlockedPopen(subprocess.Popen):
    def __init__(self, args, *a, **k):  # noqa: D401
        _event(f"subprocess blocked: {args if isinstance(args, str) else ' '.join(map(str, args))}")
        raise FileNotFoundError(f"blocked by render stubs: {args}")


# `halcmd getp/gets <pin>` answers (read-only; every other command is refused).
HALCMD_VALUES: Dict[str, str] = {
    "mult2.16.in1": "0.01",          # coolant.hal: FLOW OVERRIDE 100 %
    "laser-beam-broken": "FALSE",    # beam clear, nothing in the setter
}


def _halcmd_answer(args) -> Optional[str]:
    argv = args.split() if isinstance(args, str) else [str(a) for a in args]
    if len(argv) == 3 and os.path.basename(argv[0]) == "halcmd" and argv[1] in ("getp", "gets"):
        if argv[2] in HALCMD_VALUES:
            return HALCMD_VALUES[argv[2]] + "\n"
    return None


_real_check_output = subprocess.check_output
_real_run = subprocess.run


def _check_output(args, *a, **k):
    ans = _halcmd_answer(args)
    if ans is None:
        return _real_check_output(args, *a, **k)  # reaches _BlockedPopen
    return ans if k.get("text") or k.get("universal_newlines") or k.get("encoding") else ans.encode()


def _run(args, *a, **k):
    ans = _halcmd_answer(args)
    if ans is None:
        return _real_run(args, *a, **k)
    text = k.get("text") or k.get("universal_newlines") or k.get("encoding")
    return subprocess.CompletedProcess(args, 0, ans if text else ans.encode(), "" if text else b"")


def _blocked_system(cmd):
    _event(f"os.system blocked: {cmd}")
    return 127


def install_guards() -> None:
    builtins.open = _guarded_open
    io.open = _guarded_open
    os.replace = _wrap_two(os.replace)
    os.rename = _wrap_two(os.rename)
    shutil.copy = _wrap_two(shutil.copy)
    shutil.copy2 = _wrap_two(shutil.copy2)
    shutil.copyfile = _wrap_two(shutil.copyfile)
    shutil.move = _wrap_two(shutil.move)
    os.makedirs = lambda path, *a, **k: _real_makedirs(_redirect(path), *a, **k)
    os.remove = _wrap_one(os.remove, "delete")
    os.unlink = _wrap_one(os.unlink, "delete")
    shutil.rmtree = _wrap_one(shutil.rmtree, "rmtree")
    subprocess.Popen = _BlockedPopen
    subprocess.check_output = _check_output
    subprocess.run = _run
    subprocess.check_call = lambda args, *a, **k: _BlockedPopen(args)
    subprocess.call = lambda args, *a, **k: _BlockedPopen(args)
    os.system = _blocked_system
    os.popen = lambda cmd, *a, **k: _blocked_system(cmd) and None


# ---------------------------------------------------------------------------
# Machine state (what LinuxCNC would report): on, homed, idle, T3 loaded
# ---------------------------------------------------------------------------

def _home_positions() -> List[float]:
    """[JOINT_n]HOME from the real INI (machine parked where REF ALL leaves it)."""
    ini = FakeIni(INI_PATH)
    return [float(ini.find(f"JOINT_{n}", "HOME") or 0.0) for n in range(4)]


def _read_tool_table() -> List[types.SimpleNamespace]:
    tools = []
    with _real_open(os.path.join(PB_DIR, "tool.tbl"), encoding="utf-8") as fh:
        for line in fh:
            body = line.split(";")[0].split()
            if not body or not body[0].startswith("T"):
                continue
            t = types.SimpleNamespace(id=int(body[0][1:]), pocketno=0, diameter=0.0,
                                      zoffset=0.0, xoffset=0.0, comment=line.split(";", 1)[-1].strip())
            for word in body[1:]:
                if word[0] == "P":
                    t.pocketno = int(word[1:])
                elif word[0] == "D":
                    t.diameter = float(word[1:])
                elif word[0] == "Z":
                    t.zoffset = float(word[1:])
            tools.append(t)
    return tools


MACHINE = {
    "tool": 3,  # T3 1/4" 3FL endmill from probe_basic/tool.tbl
}


class FakeIni:
    """linuxcnc.ini over the real ethercat_mill.ini (read only)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._data: Dict[str, Dict[str, List[str]]] = {}
        section = None
        with _real_open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    continue
                if line.startswith("[") and "]" in line:
                    section = line[1:line.index("]")]
                    self._data.setdefault(section, {})
                elif "=" in line and section:
                    key, val = line.split("=", 1)
                    self._data[section].setdefault(key.strip(), []).append(val.strip())

    def find(self, section: str, key: str) -> Optional[str]:
        vals = self._data.get(section, {}).get(key)
        return vals[0] if vals else None

    def findall(self, section: str, key: str) -> List[str]:
        return list(self._data.get(section, {}).get(key, []))


class _Joint(dict):
    pass


class FakeStat:
    """linuxcnc.stat: machine ON, homed, idle in MANUAL, MACHINE['tool'] loaded."""

    _UNKNOWN_LOGGED: set = set()

    def __init__(self) -> None:
        lc = sys.modules["linuxcnc"]
        home = _home_positions()
        pos = tuple(home[:3]) + (home[3], 0.0, 0.0, 0.0, 0.0, 0.0)
        tools = _read_tool_table()
        self.task_state = lc.STATE_ON
        self.state = lc.RCS_DONE
        self.estop = 0
        self.enabled = True
        self.task_mode = lc.MODE_MANUAL
        self.interp_state = lc.INTERP_IDLE
        self.homed = (1, 1, 1, 1, 0, 0, 0, 0, 0)
        self.joints = 4
        self.axis_mask = 0b1111
        self.actual_position = pos
        self.position = pos
        self.joint_actual_position = pos
        self.joint_position = pos
        self.g5x_offset = (0.0,) * 9
        self.g92_offset = (0.0,) * 9
        self.tool_offset = (0.0,) * 9
        self.g5x_index = 1
        self.tool_in_spindle = MACHINE["tool"]
        self.pocket_prepped = -1
        self.tool_table = tools
        self.probe_val = 0
        self.probed_position = (0.0,) * 9
        self.probe_tripped = False
        self.aout = (0.0,) * 64
        self.ain = (0.0,) * 64
        self.din = (0,) * 64
        self.dout = (0,) * 64
        self.mist = 0
        self.flood = 0
        self.spindle = ({"speed": 0.0, "enabled": 0, "direction": 0, "override": 1.0},)
        self.feedrate = 1.0
        self.rapidrate = 1.0
        self.current_vel = 0.0
        self.current_line = 0
        self.motion_line = 0
        self.motion_type = 0
        self.file = ""
        self.paused = False
        self.queue = 0
        self.inpos = True
        self.ini_filename = INI_PATH
        self.gcodes = (0,) * 17
        self.mcodes = (0,) * 10
        self.settings = (0.0, 0.0, 0.0)
        self.linear_units = 1.0
        self.program_units = 2
        self.joint = tuple(
            _Joint(homed=1, enabled=1, fault=0, ferror_current=0.0,
                   ferror_highmark=0.0, input=pos[i], output=pos[i],
                   min_position_limit=0.0, max_position_limit=0.0)
            for i in range(9)
        )
        ini = FakeIni(INI_PATH)
        self.axis = tuple(
            {"min_position_limit": float(ini.find(f"AXIS_{a}", "MIN_LIMIT") or 0),
             "max_position_limit": float(ini.find(f"AXIS_{a}", "MAX_LIMIT") or 0),
             "velocity": 0.0}
            for a in "XYZABCUVW"
        )
        self.hooks: List[Callable[["FakeStat"], None]] = []

    def poll(self) -> None:
        for hook in STAT_HOOKS:
            hook(self)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name not in FakeStat._UNKNOWN_LOGGED:
            FakeStat._UNKNOWN_LOGGED.add(name)
            _event(f"linuxcnc.stat.{name} not stubbed (returned 0)")
        return 0


# Callables run on every stat.poll(); the render script uses them to replay logs.
STAT_HOOKS: List[Callable[[FakeStat], None]] = []
COMMANDS: List[str] = []


class FakeCommand:
    """linuxcnc.command: records calls, sends nothing."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            COMMANDS.append(f"{name}{args}")
            _event(f"linuxcnc.command.{name} not sent")
            return 1 if name == "wait_complete" else None
        return call


def _make_linuxcnc() -> types.ModuleType:
    lc = types.ModuleType("linuxcnc")
    consts = dict(
        STATE_ESTOP=1, STATE_ESTOP_RESET=2, STATE_OFF=3, STATE_ON=4,
        MODE_MANUAL=1, MODE_AUTO=2, MODE_MDI=3,
        INTERP_IDLE=1, INTERP_READING=2, INTERP_PAUSED=3, INTERP_WAITING=4,
        RCS_DONE=1, RCS_EXEC=2, RCS_ERROR=3,
        AUTO_RUN=0, AUTO_STEP=1, AUTO_RESUME=2, AUTO_PAUSE=3,
        NML_ERROR=1, NML_TEXT=2, NML_DISPLAY=3,
        OPERATOR_ERROR=11, OPERATOR_TEXT=12, OPERATOR_DISPLAY=13,
        TRAJ_MODE_FREE=1, TRAJ_MODE_COORD=2, TRAJ_MODE_TELEOP=3,
    )
    for k, v in consts.items():
        setattr(lc, k, v)
    lc.stat = FakeStat
    lc.command = FakeCommand
    lc.ini = FakeIni
    lc.error_channel = lambda: types.SimpleNamespace(poll=lambda: None)
    lc.error = RuntimeError
    return lc


def _make_hal() -> types.ModuleType:
    hal = types.ModuleType("hal")
    hal.HAL_BIT, hal.HAL_FLOAT, hal.HAL_S32, hal.HAL_U32 = 1, 2, 3, 4
    hal.HAL_IN, hal.HAL_OUT, hal.HAL_IO = 16, 32, 48
    hal.HAL_RO, hal.HAL_RW = 64, 192
    hal.HAL_S = hal.HAL_S32

    class component(dict):  # noqa: N801
        def __init__(self, name):
            super().__init__()
            self.name = name
            _event(f"hal.component({name!r}) stubbed")

        def newpin(self, name, *a):
            self[name] = 0
            return self

        def ready(self):
            pass

        def exit(self):
            pass

    def get_value(name):
        raise RuntimeError(f"no HAL here: {name}")

    hal.component = component
    hal.component_exists = lambda name: False
    hal.get_value = get_value
    hal.set_p = lambda *a: _event(f"hal.set_p blocked {a}")
    return hal


def _make_qtpyvcp() -> None:
    root = types.ModuleType("qtpyvcp")
    root.__path__ = []
    util = types.ModuleType("qtpyvcp.utilities")
    util.__path__ = []
    logger = types.ModuleType("qtpyvcp.utilities.logger")
    logger.getLogger = lambda name=None: logging.getLogger(name or "qtpyvcp")
    util.logger = logger
    root.utilities = util
    sys.modules.update({
        "qtpyvcp": root,
        "qtpyvcp.utilities": util,
        "qtpyvcp.utilities.logger": logger,
    })


def install_modules() -> None:
    os.environ.setdefault("QT_API", "pyqt5")
    os.environ["INI_FILE_NAME"] = INI_PATH
    sys.modules["linuxcnc"] = _make_linuxcnc()
    sys.modules["hal"] = _make_hal()
    _make_qtpyvcp()
    if PY_DIR not in sys.path:
        sys.path.insert(0, PY_DIR)


# ---------------------------------------------------------------------------
# Drives: SDO uploads answered from a saved preset; HAL pins from a replay
# ---------------------------------------------------------------------------

# Preset the drive "holds" per axis: the gains on the drives on 2026-11-28.
DRIVE_PRESETS = {
    "X": "one_click_20261127_233624",  # 150 Hz / 360 rad/s / 3 ms
    "Y": "one_click_20261127_233343",  # 37.5 / 90 / 3
}

# pin name -> callable returning the current value (NaN if absent)
HAL_PINS: Dict[str, Callable[[], float]] = {}


def install_drive_stubs() -> None:
    """Patch a6_servo_tune at the EtherCAT/HAL boundary. Import tabs after this."""
    import a6_servo_tune as st

    raw_by_slave: Dict[int, Dict[tuple, int]] = {}
    for axis, name in DRIVE_PRESETS.items():
        preset = st.load_preset(axis, name)
        slave = st.AXES[axis]["slave"]
        table = raw_by_slave.setdefault(slave, {})
        for defn in st.PARAM_DEFS:
            key = defn["key"]
            if key in preset.params.values:
                index, sub = defn["sdo"]
                table[(index, sub)] = st._display_to_raw(defn, preset.params.values[key], axis)

    def upload(slave, index, sub):
        try:
            return raw_by_slave[slave][(index, sub)]
        except KeyError:
            raise RuntimeError(f"no stubbed SDO slave {slave} 0x{index:04x}:{sub}") from None

    def download(slave, index, sub, raw, *a, **k):
        _event(f"SDO write blocked: slave {slave} 0x{index:04x}:{sub}")
        raise RuntimeError("SDO writes are blocked in the offscreen render")

    def getp(pin):
        fn = HAL_PINS.get(pin)
        return float("nan") if fn is None else float(fn())

    def setp(pin, value):
        _event(f"halcmd setp blocked: {pin}")
        raise RuntimeError("HAL writes are blocked in the offscreen render")

    st.ethercat_upload_u16 = upload
    st.ethercat_upload_u32 = upload
    st.ethercat_download_u16 = download
    st.ethercat_download_u32 = download
    st.hal_getp = getp
    st.hal_getp_s32 = getp
    st.hal_setp = setp


def install_all() -> None:
    install_guards()
    install_modules()
    install_drive_stubs()
