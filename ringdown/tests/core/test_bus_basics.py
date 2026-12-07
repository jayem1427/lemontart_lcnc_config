"""Discovery, open/close, SDO, drive state. All against sim://."""

from __future__ import annotations

import inspect
import struct
import threading

import numpy as np
import pytest
from rt_helpers import a6_config, axis_of, cmd_of, rd16, settle, smooth_move, stiffen, wr16, wr32

from ringdown import contracts
from ringdown.bus import rt
from ringdown.contracts import PdoEntry, SlaveConfig


def test_implements_the_motion_bus_contract():
    """Every MotionBus method exists on RtBus with the contract's parameter names."""
    for name, proto in inspect.getmembers(contracts.MotionBus, inspect.isfunction):
        if name.startswith("_"):
            continue
        impl = getattr(rt.RtBus, name, None)
        assert impl is not None, f"RtBus.{name} missing"
        want = list(inspect.signature(proto).parameters)
        have = list(inspect.signature(impl).parameters)
        assert have[: len(want)] == want, f"RtBus.{name}{have} does not match the contract {want}"
    for name in ("done", "wait", "abort"):
        assert callable(getattr(rt.RtPlayHandle, name))


def test_library_reports_version_and_ethercat_support():
    bus = rt.RtBus()
    assert bus.version().startswith("ringdown_rt ")
    assert isinstance(bus.has_ethercat(), bool)


def test_list_interfaces_has_simulators():
    names = {i.name: i for i in rt.RtBus().list_interfaces()}
    assert "sim://a6x4" in names and names["sim://a6x4"].is_sim
    assert all(i.description for i in names.values())
    assert "lo" not in names


def test_scan_simulator_does_not_need_open():
    slaves = rt.RtBus().scan("sim://a6x4")
    assert [s.position for s in slaves] == [0, 1, 2, 3]
    for s in slaves:
        assert (s.vendor_id, s.product_code) == (0x00400000, 0x00000715)
        assert s.has_dc and s.state == "PREOP" and s.name
    assert len({s.serial for s in slaves}) == 4
    assert len(rt.RtBus().scan("sim://a6x7")) == 7


def test_scan_unknown_simulator_raises():
    with pytest.raises(rt.RtBusError):
        rt.RtBus().scan("sim://nothing")


def test_open_reaches_op_and_close_releases(make_bus):
    bus = make_bus(4)
    s = bus.snapshot()
    assert s.open and s.in_op and s.sim and s.wkc_ok and s.cycle_us == 1000
    assert [a.position for a in s.axes] == [0, 1, 2, 3]
    assert not s.stop_latched and s.stop_reason == ""
    assert all(not a.enabled and not a.fault and not a.busy for a in s.axes)
    with pytest.raises(rt.RtBusError):
        bus.open("sim://a6x4", [a6_config(0)])  # already open
    bus.close()
    assert not bus.snapshot().open
    with pytest.raises(rt.RtBusError):
        bus.enable(0)
    bus.close()  # twice is fine
    bus.open("sim://a6x2?fast=1", [a6_config(1)])  # reopen, a subset of the bus
    assert [a.position for a in bus.snapshot().axes] == [1]
    bus.enable(1)
    with pytest.raises(rt.RtBusError):
        bus.enable(0)  # on the bus but not configured


def test_open_refuses_bad_configs():
    bus = rt.RtBus(rt_priority=0, lock_memory=False)
    no_pos = a6_config(0)
    no_pos.tx_pdos = [e for e in no_pos.tx_pdos if e.role != "position_actual"]
    with pytest.raises(rt.RtBusError, match="position_actual"):
        bus.open("sim://a6x1", [no_pos])
    unknown = a6_config(0)
    unknown.rx_pdos.append(PdoEntry(0x7777, 0, 16, ""))
    with pytest.raises(rt.RtBusError, match="does not exist"):
        bus.open("sim://a6x1", [unknown])
    with pytest.raises(ValueError):
        bus.open("sim://a6x1", [SlaveConfig(0, [PdoEntry(0x6040, 0, 16, "statusword")], [])])
    with pytest.raises(rt.RtBusError):
        bus.open("sim://a6x1", [a6_config(3)])  # position not on the bus
    with pytest.raises(rt.RtBusError, match="cycle_us"):
        bus.open("sim://a6x1", [a6_config(0)], cycle_us=50)
    assert not bus.is_open


def test_gains_are_refused_as_startup_sdos():
    """Safety rule: loop gains never go in as startup SDOs on an A6-EC."""
    bus = rt.RtBus(rt_priority=0, lock_memory=False)
    cfg = a6_config(0, startup_sdos=[(0x2001, 0x02, 0, struct.pack("<H", 1500))])
    with pytest.raises(rt.RtBusError, match="never written at startup"):
        bus.open("sim://a6x1", [cfg])
    assert not bus.is_open


def test_startup_sdos_are_applied_and_csp_is_set_without_pdo(make_bus):
    cfg = a6_config(
        0,
        mode_in_pdo=False,
        startup_sdos=[
            (0x6065, 0, 0, struct.pack("<I", 6554)),
            (0x6066, 0, 0, struct.pack("<H", 250)),
            (0x6072, 0, 0, struct.pack("<H", 800)),
            (0x2001, 0x11, 0, struct.pack("<H", 3)),  # the approved exception
        ],
    )
    bus = make_bus(1, configs=[cfg])
    assert struct.unpack("<I", bus.sdo_read(0, 0x6065, 0, 4))[0] == 6554
    assert rd16(bus, 0, 0x6066, 0) == 250
    assert rd16(bus, 0, 0x6072, 0) == 800
    assert rd16(bus, 0, 0x2001, 0x11) == 3
    assert bus.sdo_read(0, 0x6060, 0, 1) == b"\x08"  # written by SDO since it is not mapped
    assert bus.sdo_read(0, 0x6061, 0, 1) == b"\x08"
    bus.enable(0)
    assert axis_of(bus, 0).enabled


def test_sdo_round_trip_and_errors(bus):
    wr16(bus, 1, 0x2001, 0x02, 1234)
    assert rd16(bus, 1, 0x2001, 0x02) == 1234
    assert rd16(bus, 0, 0x2001, 0x02) == 200  # other drive untouched (default 20.0 Hz)
    wr32(bus, 2, 0x6065, 0, 0x12345)
    assert struct.unpack("<I", bus.sdo_read(2, 0x6065, 0, 4))[0] == 0x12345
    assert bus.sdo_read(0, 0x1018, 1, 4) == struct.pack("<I", 0x00400000)
    assert len(bus.sdo_read(0, 0x6041, 0, 8)) == 2  # size is what the drive returns
    with pytest.raises(rt.SdoError, match="does not exist"):
        bus.sdo_read(0, 0x5555, 0, 4)
    with pytest.raises(rt.SdoError, match="read only"):
        bus.sdo_write(0, 0x6041, 0, b"\x00\x00")
    with pytest.raises(rt.SdoError, match="length"):
        bus.sdo_write(0, 0x2001, 0x02, b"\x00\x00\x00\x00")
    with pytest.raises(rt.SdoError, match="range"):
        wr16(bus, 0, 0x2001, 0x02, 0)
    with pytest.raises(rt.RtBusError):
        bus.sdo_read(9, 0x6041, 0, 2)
    assert not bus.snapshot().stop_latched


def test_sdo_while_moving_from_another_thread(bus):
    """SDO traffic and snapshots from other threads while a move plays."""
    bus.enable(0)
    stiffen(bus, 0)
    errors = []
    stop = threading.Event()

    def sdo_worker():
        try:
            k = 0
            while not stop.is_set():
                wr16(bus, 1, 0x2001, 0x04, 300 + k % 50)
                assert 300 <= rd16(bus, 1, 0x2001, 0x04) < 350
                k += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def snap_worker():
        try:
            while not stop.is_set():
                bus.snapshot()
                bus.heartbeat()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=sdo_worker), threading.Thread(target=snap_worker)]
    for t in threads:
        t.start()
    try:
        for _ in range(5):
            x0 = cmd_of(bus, 0)
            cap = bus.play({0: smooth_move(x0, 40000, 0.3)}, pre_s=0.05, post_s=0.1).wait(20)
            assert not cap.aborted and len(cap.t) == 50 + 301 + 100
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert not errors


def test_enable_latches_command_to_position_and_disable(bus):
    # put the (disabled) axis somewhere else: the command must follow it
    bus.sim_set_param(1, "position", 54321.0)
    settle(bus, 0.05)
    a = axis_of(bus, 1)
    assert not a.enabled and abs(a.pos_counts - 54321) <= 2
    assert abs(a.cmd_counts - a.pos_counts) <= 1  # tracking while off
    bus.enable(1)
    a = axis_of(bus, 1)
    assert a.enabled and not a.fault and (a.statusword & 0x6F) == 0x27
    assert abs(a.cmd_counts - 54321) <= 2
    cap = bus.capture(0.3, slaves=[1])
    assert np.all(cap.cmd[1] == cap.cmd[1][0])  # held, never rewritten from feedback
    assert np.abs(cap.ferr[1]).max() < 50  # no jump on enable
    assert np.abs(cap.pos[1] - 54321).max() < 50
    bus.disable(1)
    a = axis_of(bus, 1)
    assert not a.enabled and (a.statusword & 0x6F) != 0x27
    bus.enable(1)
    bus.enable(1)  # enabling an enabled drive is a no-op
    assert axis_of(bus, 1).enabled


def test_enable_on_gravity_axis_holds_position(bus):
    """Sim axis 2 is vertical: brake while off, gravity load when on."""
    assert bus.sim_get_param(2, "gravity") > 0
    before = axis_of(bus, 2).pos_counts
    bus.enable(2)
    cap = bus.capture(1.0, slaves=[2])
    # soft factory gains: it sags a little (< 0.6 mm on a 10 mm screw) while the integrator loads up
    assert np.abs(cap.pos[2] - before).max() < 8000
    assert abs(cap.pos[2][-1] - cap.cmd[2][-1]) < 200
    assert np.all(cap.cmd[2] == cap.cmd[2][0])
    holding = cap.torque[2][-200:].mean()  # 0.1 % rated
    assert 100 < holding < 200  # the 15 % gravity load


def test_drive_not_in_csp_is_not_enabled(make_bus):
    """With 0x6061 mapped, a drive that is not in CSP is never given 'enable operation'."""
    cfg = a6_config(0, mode_in_pdo=False)
    bus = make_bus(1, configs=[cfg])
    bus.sdo_write(0, 0x6060, 0, b"\x01")  # someone switches it to profile position
    settle(bus, 0.02)
    with pytest.raises(rt.BusTimeout, match="CSP"):
        bus.enable(0, timeout=0.3)
    a = axis_of(bus, 0)
    assert not a.enabled and (a.statusword & 0x6F) != 0x27
    bus.sdo_write(0, 0x6060, 0, b"\x08")
    bus.enable(0)
    assert axis_of(bus, 0).enabled


def test_fault_reset_and_no_jump_after_fault(bus):
    bus.enable(0)
    wr32(bus, 0, 0x6065, 0, 300)  # tiny following-error window, 0x6066 = 0 ms
    x0 = cmd_of(bus, 0)
    cap = bus.play({0: smooth_move(x0, 400000, 0.3)}, pre_s=0.02, post_s=0.2).wait(20)
    assert cap.aborted and "fault" in cap.abort_reason
    s = bus.snapshot()
    a = axis_of(bus, 0)
    assert s.stop_latched and "fault" in s.stop_reason
    assert a.fault and not a.enabled and (a.statusword & 0x0008)
    # the drive is off: the command follows the position again (no stale target)
    assert abs(a.cmd_counts - a.pos_counts) <= 1
    with pytest.raises(rt.RtBusError):
        bus.enable(0)
    bus.fault_reset(0)
    assert not axis_of(bus, 0).fault
    with pytest.raises(rt.StopLatched):
        bus.enable(0)  # still latched
    bus.clear_stop()
    wr32(bus, 0, 0x6065, 0, 393216)
    bus.enable(0)
    cap = bus.capture(0.2, slaves=[0])
    assert np.abs(cap.ferr[0]).max() < 50
    assert axis_of(bus, 0).enabled


def test_quick_stop_disables_and_latches(bus):
    bus.enable(3)
    bus.quick_stop(3)
    settle(bus, 0.1)
    s = bus.snapshot()
    assert s.stop_latched and "quick stop" in s.stop_reason
    assert not axis_of(bus, 3).enabled
    bus.clear_stop()
    bus.enable(3)
    assert axis_of(bus, 3).enabled


def test_snapshot_extra_reports_realtime_setup(bus):
    extra = bus.snapshot_extra()
    assert extra["rt_scheduled"] is False  # tests ask for priority 0
    assert "real-time priority not requested" in extra["rt_note"]
    assert extra["wkc"] == extra["wkc_expected"] == 12
