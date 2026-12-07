"""What a first run on hardware leans on: refusing to share the bus with
LinuxCNC's master, and the bus check that cannot enable a drive."""

from __future__ import annotations

import os
import sys

import pytest
from rt_helpers import a6_config, axis_of, cmd_of, smooth_move

from ringdown.bus import rt
from ringdown.contracts import PdoEntry


# ---------------------------------------------------------------------------
# another EtherCAT master on the machine
# ---------------------------------------------------------------------------


def _fake_root(tmp_path, modules=(), dev=False, nic_driver=None, nic="enp0s31f6"):
    """A pretend /sys and /dev (the core looks under $RINGDOWN_SYSROOT)."""
    (tmp_path / "sys" / "module").mkdir(parents=True)
    (tmp_path / "dev").mkdir()
    for name in modules:
        (tmp_path / "sys" / "module" / name).mkdir()
    if dev:
        (tmp_path / "dev" / "EtherCAT0").write_text("")
    if nic_driver:
        device = tmp_path / "sys" / "class" / "net" / nic / "device"
        device.mkdir(parents=True)
        target = tmp_path / "sys" / "bus" / "pci" / "drivers" / nic_driver
        target.mkdir(parents=True)
        os.symlink(target, device / "driver")
    return str(tmp_path)


# the IgH master is a Linux kernel module, and so is the test for it
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the IgH master only exists on Linux")


def test_no_conflict_on_a_clean_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, modules=("e1000e", "snd")))
    bus = rt.RtBus()
    assert bus.master_conflict("enp0s31f6") == ""
    assert bus.master_conflict("") == ""


@linux_only
def test_native_igh_driver_is_named_with_the_fix(tmp_path, monkeypatch):
    """The Lemontart mill: ec_master + ec_e1000e loaded, /dev/EtherCAT0 present."""
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, modules=("ec_master", "ec_e1000e"), dev=True))
    bus = rt.RtBus()
    msg = bus.master_conflict("enp0s31f6")
    assert "ec_master is loaded" in msg and "ec_e1000e holds the network card" in msg
    assert "/dev/EtherCAT0 exists" in msg
    assert "sudo systemctl stop ethercat" in msg
    assert "sudo modprobe e1000e" in msg  # how to get the card back if it stays missing
    assert "sudo systemctl start ethercat" in msg  # and how to go back to LinuxCNC
    assert "not listed as a network interface" in msg


@linux_only
def test_generic_igh_driver_and_stale_device_node(tmp_path, monkeypatch):
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, modules=("ec_master", "ec_generic")))
    msg = rt.RtBus().master_conflict("eth0")
    assert "ec_generic is loaded" in msg and "modprobe" not in msg
    assert "sudo systemctl stop ethercat" in msg


@linux_only
def test_interface_bound_to_an_ec_driver(tmp_path, monkeypatch):
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, nic_driver="ec_igb", nic="enp3s0"))
    bus = rt.RtBus()
    assert "ec_igb holds the network card" in bus.master_conflict("enp3s0")
    assert bus.master_conflict("enp4s0") == ""


@linux_only
def test_scan_and_open_refuse_before_touching_the_card(tmp_path, monkeypatch):
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, modules=("ec_master", "ec_e1000e"), dev=True))
    bus = rt.RtBus(rt_priority=0, lock_memory=False)
    with pytest.raises(rt.MotionRefused, match="sudo systemctl stop ethercat"):
        bus.scan("enp0s31f6")
    with pytest.raises(rt.MotionRefused, match="Another EtherCAT master"):
        bus.open("enp0s31f6", [a6_config(0)])
    assert not bus.is_open
    # the core itself refuses too, for callers that skip the Python check
    monkeypatch.setattr(bus, "_refuse_other_master", lambda ifname: None)
    with pytest.raises(rt.RtBusError, match="Another EtherCAT master"):
        bus.scan("enp0s31f6")
    with pytest.raises(rt.RtBusError, match="Another EtherCAT master"):
        bus.open("enp0s31f6", [a6_config(0)])


def test_the_simulator_ignores_another_master(tmp_path, monkeypatch, make_bus):
    monkeypatch.setenv("RINGDOWN_SYSROOT", _fake_root(tmp_path, modules=("ec_master", "ec_e1000e"), dev=True))
    bus = make_bus(1)
    assert bus.snapshot().in_op and bus.master_conflict("sim://a6x1") == ""


# ---------------------------------------------------------------------------
# no-enable mode and the bus check
# ---------------------------------------------------------------------------


def test_no_enable_bus_refuses_every_enable(make_bus):
    bus = make_bus(2, options={"no_enable": 1})
    assert bus.snapshot_extra()["no_enable"] is True
    for sl in (0, 1):
        with pytest.raises(rt.MotionRefused, match="bus check: drives cannot be enabled"):
            bus.enable(sl)
    snap = bus.snapshot()
    assert snap.in_op and not any(a.enabled for a in snap.axes)
    assert all(v["controlword"] == 0x0006 for v in bus.snapshot_extra()["axes"].values())
    with pytest.raises(rt.RtBusError, match="not enabled"):
        bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)})
    bus.capture(0.05)  # reading is fine
    assert bus.sdo_read(0, 0x1018, 1, 4) == (0x00400000).to_bytes(4, "little")


def test_bus_check_passes_on_a_healthy_bus_and_never_enables():
    said = []
    report = rt.bus_check(
        "sim://a6x4", [a6_config(i) for i in range(4)], seconds=0.4, progress=said.append,
        rt_priority=0, lock_memory=False,
    )
    assert report.ok and report.problems == []
    assert report.in_op and report.wkc == report.wkc_expected and report.wkc_errors == 0
    assert report.cycles > 300 and report.limit_debounce_cycles == 5
    assert [s.position for s in report.slaves] == [0, 1, 2, 3]
    for s in report.slaves:
        assert s.pdo_readback_ok and s.modes_display == 8
        assert s.state in ("ready to switch on", "switch on disabled")
        assert s.statusword & 0x6F != 0x27
    text = report.text()
    assert "PASS" in text and "no drive enabled" in text and "PDO mapping read back OK" in text
    assert said[0].startswith("opening") and said[-1] == "closing"


def test_bus_check_reports_a_mapping_the_drive_did_not_take(monkeypatch):
    """The read-back compares entry by entry, not just sizes."""
    real = rt._read_pdo_mapping

    def swapped(bus, position, assign, pdo):
        got = real(bus, position, assign, pdo)
        if position == 1 and pdo == 0x1A00:
            got[2], got[3] = got[3], got[2]  # same total size, different order
        return got

    monkeypatch.setattr(rt, "_read_pdo_mapping", swapped)
    report = rt.bus_check("sim://a6x2", [a6_config(0), a6_config(1)], seconds=0.2, rt_priority=0, lock_memory=False)
    assert not report.ok
    assert report.slaves[0].pdo_readback_ok and not report.slaves[1].pdo_readback_ok
    assert any("slave 1: PDO mapping not confirmed" in p and "0x1A00" in p for p in report.problems)
    assert "FAIL" in report.text()


def test_bus_check_closes_the_bus_and_reports_open_failures():
    bad = a6_config(0)
    bad.tx_pdos = bad.tx_pdos + [PdoEntry(0x5555, 1, 16, "")]  # the drive rejects this object
    with pytest.raises(rt.RtBusError):
        rt.bus_check("sim://a6x1", [bad], seconds=0.1, rt_priority=0, lock_memory=False)
    # nothing is left open: the same simulator can be opened again at once
    report = rt.bus_check("sim://a6x1", [a6_config(0)], seconds=0.1, rt_priority=0, lock_memory=False)
    assert report.ok


def test_bus_check_command_line(capsys):
    assert rt._main(["check", "sim://a6x2", "--seconds", "0.2", "--no-rt"]) == 0
    out = capsys.readouterr().out
    assert "Bus check on sim://a6x2: PASS" in out and "slave 1:" in out
    assert rt._main(["scan", "sim://a6x2"]) == 0
    assert "vendor 0x00400000" in capsys.readouterr().out
    assert rt._main(["conflict"]) in (0, 1)
