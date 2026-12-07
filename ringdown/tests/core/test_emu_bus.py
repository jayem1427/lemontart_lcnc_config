"""The hardware path, without hardware.

Everything here runs the real EtherCAT transport (``rd_soem.c`` and SOEM
itself) against four emulated CiA402 drives: slave detection, EEPROM reads,
CoE SDOs, the PDO remap, sync managers and FMMUs, distributed clocks, the AL
state machine and cyclic process data. ``sim://`` skips all of that. See
``core/tests/emu/rd_esc_emu.c`` for what the emulated drives check.
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest
from emu_helpers import (
    AL_INIT,
    AL_OP,
    AL_PREOP,
    CIA_OE,
    DROP_MBX_REPLY,
    DROP_MBX_REQUEST,
    DROP_PD,
    EMU_IF,
    EMU_LIB,
    Emu,
)
from rt_helpers import a6_config, axis_of, cmd_of, sleep_hb, smooth_move

from ringdown.bus import rt
from ringdown.contracts import LimitInput

pytestmark = pytest.mark.skipif(
    not EMU_LIB.exists(), reason=f"{EMU_LIB.name} is not built (Linux build with SOEM: ringdown/core/build.sh)"
)


@pytest.fixture
def emu():
    lib = rt.load_library(EMU_LIB)
    e = Emu(lib)
    e.reset(4)
    return e


@pytest.fixture
def open_emu(emu):
    made = []

    def _open(n: int = 4, configs=None, **kw):
        kw.setdefault("rt_priority", 0)
        kw.setdefault("lock_memory", False)
        bus = rt.RtBus(EMU_LIB, **kw)
        made.append(bus)
        bus.open(EMU_IF, configs or [a6_config(i) for i in range(n)])
        return bus

    yield _open
    for bus in made:
        bus.close()


def test_scan_identifies_the_drives_and_leaves_them_in_init(emu):
    bus = rt.RtBus(EMU_LIB)
    found = bus.scan(EMU_IF)
    assert [s.position for s in found] == [0, 1, 2, 3]
    for s in found:
        assert (s.vendor_id, s.product_code) == (0x00400000, 0x00000715)
        assert s.name == "A6-EC (emulated)" and s.has_dc and s.state == "PREOP"
    st = emu.stats()
    assert not st.socket_open
    assert list(st.al_state[:4]) == [AL_INIT] * 4  # a scan never leaves a drive above INIT
    assert st.pd_frames == 0  # and never sends process data


def test_bring_up_reaches_op_with_the_requested_mapping_and_sync0(emu, open_emu):
    bus = open_emu()
    snap, extra = bus.snapshot(), bus.snapshot_extra()
    assert snap.in_op and snap.wkc_ok and not snap.sim
    assert extra["wkc"] == extra["wkc_expected"] == 12  # 4 drives x (outputs 2 + inputs 1)
    assert extra["dc_active"]
    st = emu.stats()
    assert list(st.al_state[:4]) == [AL_OP] * 4 and list(st.al_code[:4]) == [0] * 4
    assert list(st.sync0_active[:4]) == [1] * 4
    assert list(st.sync0_cycle_ns[:4]) == [1_000_000] * 4
    assert list(st.sync0_shift_ns[:4]) == [300_000] * 4  # SYNC0 300 us after the cycle boundary
    # the drives powered up with a different mapping: this is the remap, read back over CoE
    cfg = a6_config(0)
    for assign, pdo, want in ((0x1C12, 0x1600, cfg.rx_pdos), (0x1C13, 0x1A00, cfg.tx_pdos)):
        got = rt._read_pdo_mapping(bus, 2, assign, pdo)
        assert got == [(e.index << 16) | (e.subindex << 8) | e.bits for e in want]
    # process data really flows through that mapping
    for i, a in enumerate(snap.axes):
        assert a.pos_counts == 1000 * (i + 1) and a.statusword == 0x0231 and not a.enabled
    assert all(v["modes_display"] == 8 for v in extra["axes"].values())
    emu.set("di", 0b10010, slave=3)
    sleep_hb(bus, 0.05)
    assert axis_of(bus, 3).di_word == 0b10010 and axis_of(bus, 0).di_word == 0
    # SDOs in OP: expedited, normal (a string), and an abort with its reason
    assert bus.sdo_read(1, 0x1018, 2, 4) == (0x715).to_bytes(4, "little")
    assert bus.sdo_read(1, 0x1008, 0, 64) == b"A6-EC (emulated)"
    bus.sdo_write(1, 0x2001, 0x01, (480).to_bytes(2, "little"))
    assert bus.sdo_read(1, 0x2001, 0x01, 2) == (480).to_bytes(2, "little")
    with pytest.raises(rt.SdoError, match="0x5555"):
        bus.sdo_read(1, 0x5555, 0, 4)
    with pytest.raises(rt.SdoError, match="0x1018"):
        bus.sdo_write(1, 0x1018, 1, (1).to_bytes(4, "little"))  # read only


def test_close_takes_the_drives_down_in_order(emu, open_emu):
    bus = open_emu()
    bus.enable(0)
    assert emu.stats().cia_state[0] == CIA_OE
    bus.close()
    st = emu.stats()
    assert not st.socket_open
    assert list(st.al_state[:4]) == [AL_INIT] * 4
    assert st.cia_state[0] != CIA_OE
    # process data kept flowing until every drive had left OP: no drive saw its watchdog expire
    assert st.wd_trips == 0
    assert list(st.sync0_active[:4]) == [0] * 4


def test_bus_check_on_the_real_path_never_enables(emu):
    report = rt.bus_check(EMU_IF, [a6_config(i) for i in range(4)], seconds=0.5, lib_path=EMU_LIB,
                          rt_priority=0, lock_memory=False)
    assert report.in_op and report.wkc == report.wkc_expected == 12 and report.wkc_errors == 0
    assert report.dc_active
    assert all(s.pdo_readback_ok and s.modes_display == 8 for s in report.slaves)
    # (timing verdicts are not asserted: this test machine is not real-time)
    assert not [p for p in report.problems if "PDO" in p or "operational" in p or "enabled" in p]
    st = emu.stats()
    assert list(st.enables[:4]) == [0] * 4  # no drive was ever in operation enabled
    assert st.wd_trips == 0 and not st.socket_open


def test_enable_and_move_every_target_reaches_the_drive(emu, open_emu):
    bus = open_emu()
    bus.enable(1)
    x0 = cmd_of(bus, 1)
    assert x0 == 2000  # the command was latched to the actual position
    traj = smooth_move(x0, 50000, 0.4)
    cap = bus.play({1: traj}, pre_s=0.02, post_s=0.05).wait(20)
    assert not cap.aborted
    st = emu.stats()
    assert st.target[1] == int(round(traj[-1])) and st.position[1] == st.target[1]
    # the largest step the drive saw is the trajectory's own: no cycle was skipped or sent twice late
    assert st.max_target_step[1] <= int(np.ceil(np.abs(np.diff(traj)).max())) + 1
    assert list(st.enables[:4]) == [0, 1, 0, 0]
    assert abs(cap.pos[1][-1] - traj[-1]) <= 1
    assert bus.snapshot_extra()["wkc_errors"] == 0


def test_a_lost_sdo_reply_costs_the_caller_not_the_cyclic_thread(emu, open_emu):
    """SDO replies are dropped during a move. The caller waits; the cyclic thread does not."""
    bus = open_emu()
    bus.enable(0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 200000, 3.0)
    emu.set("clear_stats", 1)
    handle = bus.play({0: traj}, pre_s=0.02, post_s=0.05)

    waits, cycles_during = [], []
    for k in range(12):
        emu.drop(DROP_MBX_REPLY, 1)  # the drive answers, the frame with the answer is lost
        c0, t0 = bus.snapshot().cycle_count, time.monotonic()
        assert bus.sdo_read(0, 0x1018, 2, 4) == (0x715).to_bytes(4, "little")  # the repeat request got it
        waits.append(time.monotonic() - t0)
        cycles_during.append(bus.snapshot().cycle_count - c0)
        bus.heartbeat()
    cap = handle.wait(30)
    st = emu.stats()

    assert st.sdo_repeats >= 12  # every lost reply was asked for again
    assert min(waits) >= 0.002  # and the caller paid at least the 2 ms frame timeout each time
    # the cyclic thread kept its pace while the caller was waiting
    assert sum(cycles_during) >= 0.8 * sum(waits) / 0.001
    # structural proof: not one mailbox datagram was sent by the thread that sends process data
    assert st.mbx_datagrams > 100 and st.mbx_from_pd_thread == 0
    # the move was untouched
    assert not cap.aborted and not bus.snapshot().stop_latched
    assert bus.snapshot_extra()["wkc_errors"] == 0
    assert st.max_target_step[0] <= int(np.ceil(np.abs(np.diff(traj)).max())) + 1
    assert st.position[0] == int(round(traj[-1]))
    assert st.wd_trips == 0


def test_an_sdo_that_is_never_answered_times_out_in_the_caller_only(emu, open_emu):
    bus = open_emu()
    bus.enable(0)
    traj = smooth_move(cmd_of(bus, 0), 100000, 2.0)
    emu.set("sdo_silent_index", 0x2000)
    emu.set("clear_stats", 1)
    handle = bus.play({0: traj}, pre_s=0.02, post_s=0.05)
    c0, t0 = bus.snapshot().cycle_count, time.monotonic()
    with pytest.raises(rt.SdoError, match="0x2000"):
        bus.sdo_read(0, 0x2000, 0x05, 2)
    waited = time.monotonic() - t0
    cycles = bus.snapshot().cycle_count - c0
    bus.heartbeat()
    assert 0.5 < waited < 3.0  # SOEM's mailbox timeout, paid by the caller
    assert cycles >= 0.8 * waited / 0.001  # the cyclic thread never noticed
    # the bus is still usable afterwards
    emu.set("sdo_silent_index", -1)
    assert bus.sdo_read(0, 0x2000, 0x05, 2) == (100).to_bytes(2, "little")
    cap = handle.wait(30)
    st = emu.stats()
    assert not cap.aborted and st.mbx_from_pd_thread == 0 and st.wd_trips == 0
    assert st.position[0] == int(round(traj[-1]))


def test_a_lost_sdo_request_is_retried(emu, open_emu):
    bus = open_emu()
    emu.drop(DROP_MBX_REQUEST, 1)
    bus.sdo_write(2, 0x2001, 0x02, (333).to_bytes(2, "little"))
    assert bus.sdo_read(2, 0x2001, 0x02, 2) == (333).to_bytes(2, "little")
    assert emu.stats().mbx_from_pd_thread == 0


def test_sdo_from_two_threads_while_moving(emu, open_emu):
    bus = open_emu()
    bus.enable(0)
    traj = smooth_move(cmd_of(bus, 0), 100000, 1.5)
    handle = bus.play({0: traj}, pre_s=0.02, post_s=0.05)
    errors = []

    def worker(slave: int, sub: int) -> None:
        try:
            for k in range(40):
                bus.sdo_write(slave, 0x2001, sub, (k + 1).to_bytes(2, "little"))
                if bus.sdo_read(slave, 0x2001, sub, 2) != (k + 1).to_bytes(2, "little"):
                    errors.append(f"slave {slave} sub {sub}: read back mismatch at {k}")
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(s, 3 + s)) for s in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            bus.heartbeat()
            t.join(0.05)
    cap = handle.wait(30)
    assert errors == []
    assert not cap.aborted and emu.stats().mbx_from_pd_thread == 0


def test_lost_process_frames_latch_a_comms_stop_only_past_the_limit(emu, open_emu):
    bus = open_emu()
    bus.enable(0)
    emu.drop(DROP_PD, 2)  # two in a row: below the limit of three
    sleep_hb(bus, 0.1)
    snap = bus.snapshot()
    assert not snap.stop_latched and bus.snapshot_extra()["wkc_errors"] == 2
    emu.drop(DROP_PD, 6)
    sleep_hb(bus, 0.1)
    snap = bus.snapshot()
    assert snap.stop_latched and "working counter lost" in snap.stop_reason
    with pytest.raises(rt.StopLatched):
        bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)})
    bus.clear_stop()  # frames are back
    assert not bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)}).wait(10).aborted
    assert emu.stats().wd_trips == 0


def test_drive_fault_reaches_the_core_through_the_real_statusword(emu, open_emu):
    bus = open_emu()
    bus.enable(2)
    emu.set("fault", 1, slave=2)
    sleep_hb(bus, 0.05)
    snap = bus.snapshot()
    assert snap.stop_latched and "drive fault slave 2" in snap.stop_reason
    assert axis_of(bus, 2).fault and not axis_of(bus, 2).enabled
    bus.clear_stop()
    bus.fault_reset(2)
    assert not axis_of(bus, 2).fault
    bus.enable(2)
    assert emu.stats().cia_state[2] == CIA_OE


def test_limit_switch_on_another_drive_through_the_real_process_image(emu, open_emu):
    """Y's limit is wired to DI1 of the X drive, as on the Lemontart mill."""
    y_limit = LimitInput(bit=0, side="pos")
    y_limit.source_slave = 0
    # only two of the four drives on the bus are in the setup: the other two must ride along to OP
    bus = open_emu(2, configs=[a6_config(0), a6_config(1, limit_inputs=[y_limit])])
    st = emu.stats()
    assert list(st.al_state[:4]) == [AL_OP] * 4 and list(st.sync0_active[:4]) == [1] * 4
    assert bus.snapshot_extra()["wkc_expected"] == 12
    bus.enable(1)
    y0 = cmd_of(bus, 1)
    assert not bus.play({1: smooth_move(y0, 5000, 0.2)}, pre_s=0, post_s=0.02).wait(10).aborted
    emu.set("di", 0b00001, slave=0)
    sleep_hb(bus, 0.05)
    assert axis_of(bus, 1).limit_active == {"neg": False, "pos": True}
    with pytest.raises(rt.MotionRefused, match=r"limit slave 1 pos \(input bit 0 on slave 0\)"):
        bus.play({1: smooth_move(cmd_of(bus, 1), 5000, 0.2)})
    st = emu.stats()
    assert list(st.enables[:4]) == [0, 1, 0, 0] and list(st.controlword[2:4]) == [0, 0]


# ---------------------------------------------------------------------------
# bring-up failures: each must stop before OP, say why, and leave the card free
# ---------------------------------------------------------------------------


def test_a_drive_that_ignores_the_remap_is_caught_before_op(emu):
    emu.set("ignore_pdo_remap", 1, slave=1)
    bus = rt.RtBus(EMU_LIB, rt_priority=0, lock_memory=False)
    with pytest.raises(rt.RtBusError, match="slave 1 did not take the PDO mapping"):
        bus.open(EMU_IF, [a6_config(i) for i in range(4)])
    st = emu.stats()
    assert not st.socket_open and AL_OP not in list(st.al_state[:4])
    assert list(st.enables[:4]) == [0] * 4


def test_a_drive_that_refuses_safeop_is_named_with_its_al_status_code(emu):
    emu.set("refuse_safeop", 0x0026, slave=2)  # "inconsistent settings"
    bus = rt.RtBus(EMU_LIB, rt_priority=0, lock_memory=False, options={"state_timeout_ms": 1500})
    with pytest.raises(rt.RtBusError, match=r"not every slave reached SAFEOP: slave 2 PREOP\+ERR \(AL 0x0026"):
        bus.open(EMU_IF, [a6_config(i) for i in range(4)])
    st = emu.stats()
    assert not st.socket_open and AL_OP not in list(st.al_state[:4])
    # and the same RtBus can try again once the drive is fixed
    emu.reset(4)
    bus.open(EMU_IF, [a6_config(i) for i in range(4)])
    assert bus.snapshot().in_op
    bus.close()


def test_sync0_is_running_before_safeop_is_requested(emu):
    """The emulated drives refuse SAFEOP without SYNC0 (AL 0x0030), like a drive in DC mode."""
    emu.set("require_sync0", 1)
    bus = rt.RtBus(EMU_LIB, rt_priority=0, lock_memory=False, options={"dc_enable": 0, "state_timeout_ms": 1500})
    with pytest.raises(rt.RtBusError, match=r"SAFEOP.*AL 0x0030"):
        bus.open(EMU_IF, [a6_config(i) for i in range(4)])  # free run: SYNC0 never started
    assert AL_OP not in list(emu.stats().al_state[:4])


def test_a_drive_with_two_fmmus_still_does_sdos_in_op(emu, open_emu):
    """SDOs must not depend on a third FMMU for the mailbox status byte."""
    emu.set("fmmu_count", 2)
    bus = open_emu()
    assert bus.snapshot().in_op
    bus.sdo_write(3, 0x2001, 0x01, (250).to_bytes(2, "little"))
    assert bus.sdo_read(3, 0x2001, 0x01, 2) == (250).to_bytes(2, "little")


def test_gain_objects_are_never_written_at_startup_on_the_real_path(emu):
    cfg = a6_config(0, startup_sdos=[(0x2001, 0x01, 0, (480).to_bytes(2, "little"))])
    bus = rt.RtBus(EMU_LIB, rt_priority=0, lock_memory=False)
    with pytest.raises(rt.RtBusError, match="gains are never written at startup"):
        bus.open(EMU_IF, [cfg])
    assert emu.stats().sdo_requests == 0  # refused before the first SDO went out


def test_missing_drive_is_reported(emu):
    emu.reset(2)
    bus = rt.RtBus(EMU_LIB, rt_priority=0, lock_memory=False)
    with pytest.raises(rt.RtBusError, match="slave 2 is configured but the bus has only 2 slaves"):
        bus.open(EMU_IF, [a6_config(i) for i in range(4)])
    assert not emu.stats().socket_open
