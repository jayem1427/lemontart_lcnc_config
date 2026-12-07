"""Drive profiles: matching, scaling round trips, SDO read/write."""

from __future__ import annotations

import pytest

from ringdown.contracts import PDO_ROLES_RX, PDO_ROLES_TX, SlaveInfo
from ringdown.drives import all_profiles, get_profile, match, match_slave
from ringdown.drives.a6ec import PRODUCT_CODE, PROFILE as A6, VENDOR_ID
from ringdown.drives.base import AXIS_UNIT
from ringdown.drives.generic_cia402 import PROFILE as GENERIC

CPU = 13107.2


def test_registry_matches_a6_and_falls_back_to_generic():
    assert match(VENDOR_ID, PRODUCT_CODE).id == "a6ec"
    assert match(VENDOR_ID, 0x999).id == "generic-cia402"
    assert match(0x1234, PRODUCT_CODE).id == "generic-cia402"
    info = SlaveInfo(0, "x", VENDOR_ID, PRODUCT_CODE, 1, 1, True, "PREOP")
    assert match_slave(info) is A6 and info.profile_id == "a6ec"
    assert get_profile("nope") is GENERIC
    assert {p.id for p in all_profiles()} >= {"a6ec", "generic-cia402"}


@pytest.mark.parametrize("profile", all_profiles(), ids=lambda p: p.id)
def test_profile_is_well_formed(profile):
    keys = [p.key for p in profile.params]
    assert len(set(keys)) == len(keys)
    assert all(e.role in PDO_ROLES_RX + ("",) for e in profile.rx_pdos)
    assert all(e.role in PDO_ROLES_TX + ("",) for e in profile.tx_pdos)
    rx_roles = {e.role for e in profile.rx_pdos}
    tx_roles = {e.role for e in profile.tx_pdos}
    assert {"controlword", "target_position"} <= rx_roles
    assert {"statusword", "position_actual", "digital_inputs"} <= tx_roles
    # Safety rule: loop gains are never written at start-up.
    gain_objects = set()
    if profile.tuning is not None:
        for key in profile.tuning.as_dict().values():
            defn = profile.param_by_key[key]  # every mapped role exists
            gain_objects.add((defn.index, defn.sub))
    for index, sub, _unused, _data in profile.startup_sdos:
        assert (index, sub) not in gain_objects
    for row in profile.schema("mm"):
        assert {"key", "label", "unit", "group", "index", "sub", "size", "signed", "scale",
                "min", "max", "writable", "requires_disable", "help"} <= set(row)


@pytest.mark.parametrize("defn", A6.params, ids=lambda d: d.key)
def test_a6_scaling_round_trip(defn):
    lo = defn.to_raw(defn.min, CPU)
    hi = defn.to_raw(defn.max, CPU)
    assert lo <= hi
    for raw in {lo, hi, (lo + hi) // 2, min(hi, lo + 1), min(hi, lo + 7)}:
        assert defn.to_raw(defn.to_display(raw, CPU), CPU) == raw
    assert defn.sdo.decode(defn.sdo.encode(hi)) == hi
    assert len(defn.sdo.encode(lo)) == defn.size


def test_a6_known_scalings():
    by = A6.param_by_key
    assert (by["speed_gain_hz"].index, by["speed_gain_hz"].sub) == (0x2001, 0x02)
    assert by["speed_gain_hz"].to_raw(150.0, CPU) == 1500  # 0.1 Hz
    assert by["pos_gain_rad_s"].to_raw(36.0, CPU) == 360  # 0.1 rad/s
    assert by["integral_ms"].to_raw(3.0, CPU) == 300  # 0.01 ms
    assert by["notch3_freq_hz"].to_raw(8000, CPU) == 8000
    fe = by["following_error"]
    assert fe.scale == AXIS_UNIT and fe.size == 4 and fe.index == 0x6065
    assert fe.to_raw(0.5, CPU) == 6554  # the mill's production window
    assert fe.to_display(6554, CPU) == pytest.approx(0.5, abs=1e-4)
    assert fe.to_raw(10.0, 364.088888889) == 3641  # A axis, degrees
    assert by["speed_gain_hz"].to_raw(1e9, CPU) == 20000  # clamped to max
    assert not by["speed_fb_filter"].writable
    assert A6.stores_writes_in_eeprom and A6.startup_sdos == ()
    assert A6.di_states(0b10010) == [False, True, False, False, True]


def test_read_write_through_bus(rig):
    r = rig("X")
    values, failed = A6.read_params(r.bus, 0, CPU)
    assert not failed and values["speed_gain_hz"] == 20.0 and values["following_error"] == pytest.approx(0.5, abs=1e-4)
    result = A6.write_params(
        r.bus, 0, {"speed_gain_hz": 37.5, "speed_fb_filter": 3, "bogus": 1}, CPU
    )
    assert result["written"] == ["speed_gain_hz"]
    assert sorted(result["skipped"]) == ["bogus", "speed_fb_filter"]  # read-only / unknown
    assert r.bus.raw(0, 0x2001, 0x02) == 375
    assert A6.read_torque_limit_pct(r.bus, 0) == 300.0

    r.bus.fail_sdo_reads.add((0x2001, 0x01))
    values, failed = A6.read_params(r.bus, 0, CPU)
    assert "pos_gain_rad_s" in failed and "pos_gain_rad_s" not in values

    r.bus.fail_sdo_writes_from = 0
    result = A6.write_params(r.bus, 0, {"integral_ms": 10.0}, CPU, retries=2)
    assert result["written"] == [] and result["failed"][0][0] == "integral_ms"


def test_generic_profile_has_no_gain_map():
    assert not GENERIC.has_gain_map()
    assert {"following_error", "max_torque_pct"} <= set(GENERIC.param_by_key)
    assert GENERIC.match(1, 2) == 1 < A6.match(VENDOR_ID, PRODUCT_CODE)
