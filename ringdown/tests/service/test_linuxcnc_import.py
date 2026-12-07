"""LinuxCNC INI import: the Lemontart mill's real config, and small synthetic
configs for the cases it does not cover."""

from __future__ import annotations

import os
import textwrap

import pytest

from ringdown.linuxcnc_import import import_ini
from ringdown.service import RingdownService, ServiceError, foreign_slave, validate_setup

MILL_INI = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "ethercat_mill.ini")
)
needs_mill = pytest.mark.skipif(not os.path.isfile(MILL_INI), reason="mill config not present")


@needs_mill
def test_mill_config_imports_axes_scale_and_limits():
    result = import_ini(MILL_INI)
    setup = result.setup
    assert [a.name for a in setup.axes] == ["X", "Y", "Z", "A"]
    assert [a.slave for a in setup.axes] == [0, 1, 2, 3]
    x, y, z, a = setup.axes
    assert x.counts_per_unit == pytest.approx(13107.2) and x.unit == "mm"
    assert a.counts_per_unit == pytest.approx(364.0889, abs=1e-3) and a.unit == "deg"
    assert z.vertical and not x.vertical and not y.vertical
    assert setup.cycle_us == 1000 and setup.source == MILL_INI
    assert x.ferr_trip == pytest.approx(0.5, abs=0.01)  # the drive's 0x6065, not FERROR = 1270

    # X limit: DI5 of its own drive, active low, both ends
    assert [(li.bit, li.active_high, li.side) for li in x.limit_inputs] == [(4, False, "both")]
    assert foreign_slave(x.limit_inputs[0]) is None
    # Y limit is wired to the X drive's DI1
    assert [(li.bit, foreign_slave(li)) for li in y.limit_inputs] == [(0, 0)]
    assert z.limit_inputs == []  # the mill has no Z limit input

    for axis in setup.axes:  # tuning never needs more than a small window
        assert 0 < axis.travel_neg <= 50 and 0 < axis.travel_pos <= 50
        assert axis.max_vel > 0 and axis.max_accel > 0 and axis.max_jerk > 0
    validate_setup(setup)  # importable as is
    assert result.warnings, "the import says what it could not verify"


@needs_mill
def test_service_import_keeps_the_interface_and_does_not_save(tmp_path):
    svc = RingdownService(home=str(tmp_path))
    svc.put_setup(svc.get_setup().__class__(interface="enp3s0"))
    setup = svc.import_linuxcnc(MILL_INI)
    assert setup.interface == "enp3s0" and len(setup.axes) == 4
    assert svc.get_setup().axes == []  # the UI reviews it, then saves with put_setup
    assert svc.last_import_warnings


def _write(tmp_path, ini: str, hal: str = "") -> str:
    path = tmp_path / "machine.ini"
    path.write_text(textwrap.dedent(ini))
    if hal:
        (tmp_path / "machine.hal").write_text(textwrap.dedent(hal))
    return str(path)


def test_ini_only_inch_machine_with_negative_scale(tmp_path):
    path = _write(
        tmp_path,
        """
        [KINS]
        JOINTS = 2
        [TRAJ]
        COORDINATES = X Z
        LINEAR_UNITS = inch
        [JOINT_0]
        TYPE = LINEAR
        SCALE = -254000
        MAX_VELOCITY = 2.0
        MAX_ACCELERATION = 20.0
        MIN_LIMIT = -1
        MAX_LIMIT = 8
        [JOINT_1]
        TYPE = LINEAR
        SCALE = 254000
        MAX_VELOCITY = 1.0
        MAX_ACCELERATION = 10.0
        """,
    )
    result = import_ini(path)
    x, z = result.setup.axes
    assert (x.name, z.name) == ("X", "Z") and (x.slave, z.slave) == (0, 1)
    assert x.direction == -1 and z.direction == 1
    assert x.counts_per_unit == pytest.approx(10000.0)  # 254000 counts/inch
    assert x.max_vel == pytest.approx(50.8) and x.max_accel == pytest.approx(508.0)
    assert z.vertical
    text = " ".join(result.warnings)
    assert "inches" in text and "no HAL files read" in text


def test_missing_scale_is_called_out(tmp_path):
    path = _write(
        tmp_path,
        """
        [KINS]
        JOINTS = 1
        [TRAJ]
        COORDINATES = X
        [JOINT_0]
        TYPE = LINEAR
        MAX_VELOCITY = 100
        MAX_ACCELERATION = 1000
        """,
    )
    result = import_ini(path)
    assert any("counts per unit NOT found" in w for w in result.warnings)


def test_gantry_joints_get_unique_names(tmp_path):
    path = _write(
        tmp_path,
        """
        [KINS]
        JOINTS = 3
        [TRAJ]
        COORDINATES = X Y Y
        [JOINT_0]
        SCALE = 1000
        [JOINT_1]
        SCALE = 1000
        [JOINT_2]
        SCALE = 1000
        """,
    )
    assert [a.name for a in import_ini(path).setup.axes] == ["X", "Y", "Y2"]


def test_bad_files_are_clean_errors(tmp_path):
    empty = tmp_path / "empty.ini"
    empty.write_text("[EMC]\nMACHINE = nothing\n")
    with pytest.raises(ValueError, match="no joints"):
        import_ini(str(empty))
    svc = RingdownService(home=str(tmp_path / "h"))
    with pytest.raises(ServiceError, match="could not import"):
        svc.import_linuxcnc(str(empty))
    with pytest.raises(ServiceError, match="could not import"):
        svc.import_linuxcnc(str(tmp_path / "missing.ini"))
