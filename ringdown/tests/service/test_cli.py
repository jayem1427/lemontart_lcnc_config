"""The ``ringdown`` command, on an instant FakeBus."""

from __future__ import annotations

import json
import os

import pytest

from ringdown import cli
from ringdown import service as service_mod
from ringdown.bus.fake import FakeBus
from ringdown.service import RingdownService

MILL_INI = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "ethercat_mill.ini")
)


@pytest.fixture
def fast_cli(tmp_path, monkeypatch):
    """Make the CLI's services use an instant FakeBus and a temp home."""
    monkeypatch.setenv("RINGDOWN_HOME", str(tmp_path))
    buses = []

    class Fast(RingdownService):
        def __init__(self, **kw):
            bus = FakeBus()
            buses.append(bus)
            super().__init__(
                bus_factory=lambda: bus,
                engine_overrides={"settle_hold_s": 0.0},
                disable_settle_s=0.0,
                **kw,
            )

    monkeypatch.setattr(cli, "RingdownService", Fast)
    return buses


def test_interfaces_and_scan(fast_cli, capsys):
    assert cli.main(["interfaces"]) == 0
    assert "sim://" in capsys.readouterr().out
    assert cli.main(["scan", "sim://a6x4"]) == 0
    out = capsys.readouterr().out
    assert out.count("a6ec") == 4 and "0x00400000" in out


def test_tune_sim_headless(fast_cli, capsys, tmp_path):
    assert cli.main(["tune", "--sim", "--axis", "X", "--axis", "Y", "--simultaneous"]) == 0
    out = capsys.readouterr().out
    assert "simulated" in out and "result: IMPROVED" in out and "journal and export:" in out
    run_dir = out.rsplit("journal and export:", 1)[1].strip().splitlines()[0]
    assert run_dir.startswith(str(tmp_path)) and os.sep + "sim" + os.sep in run_dir
    assert os.path.isfile(os.path.join(run_dir, "apply_gains.sh"))
    assert os.path.isfile(os.path.join(run_dir, "summary.md"))
    snap = fast_cli[-1].snapshot() if fast_cli[-1]._open else None
    assert snap is None or not any(a.enabled for a in snap.axes), "drives are released on exit"


def test_tune_dry_run_and_bad_arguments(fast_cli, capsys):
    assert cli.main(["tune", "--sim", "--axis", "X", "--dry-run"]) == 0
    assert "DRY_RUN" in capsys.readouterr().out
    assert fast_cli[-1].sdo_write_log == []
    assert cli.main(["tune", "--sim", "--axis", "Q"]) == 2
    assert "unknown axis Q" in capsys.readouterr().err
    # no saved setup and no --sim: a clear message, not a traceback
    assert cli.main(["tune", "--axis", "X"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["tune"])


def test_real_drives_need_a_typed_yes(fast_cli, capsys, monkeypatch):
    class NotSim(FakeBus):
        def snapshot(self):
            snap = super().snapshot()
            snap.sim = False
            return snap

    bus = NotSim()
    monkeypatch.setattr(
        cli, "RingdownService",
        lambda **kw: RingdownService(bus_factory=lambda: bus, disable_settle_s=0.0, **kw),
    )
    monkeypatch.setattr(cli.sys, "stdin", __import__("io").StringIO("no\n"))
    assert cli.main(["tune", "--sim", "--axis", "X"]) == 1
    out = capsys.readouterr().out
    assert "REAL DRIVES" in out and "E-stop" in out and "not started" in out
    assert bus.play_log == [] and bus.sdo_write_log == []


@pytest.mark.skipif(not os.path.isfile(MILL_INI), reason="mill config not present")
def test_import_linuxcnc_prints_and_saves(fast_cli, capsys, tmp_path):
    assert cli.main(["import-linuxcnc", MILL_INI]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert [a["name"] for a in data["axes"]] == ["X", "Y", "Z", "A"]
    assert "note:" in captured.err
    assert not os.path.exists(os.path.join(str(tmp_path), "config", "setup.json"))
    assert cli.main(["import-linuxcnc", MILL_INI, "--save"]) == 0
    capsys.readouterr()
    assert os.path.isfile(os.path.join(str(tmp_path), "config", "setup.json"))
    assert cli.main(["import-linuxcnc", str(tmp_path / "nope.ini")]) == 2
