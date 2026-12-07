"""Fixtures for the service tests: a RingdownService on an instant FakeBus."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

import pytest

from ringdown import service as service_mod
from ringdown.bus.fake import FakeBus
from ringdown.contracts import AxisSetup, MachineSetup
from ringdown.service import RingdownService


class Harness:
    """A service, the FakeBus behind it, and every event it emitted."""

    def __init__(self, home: str, setup: MachineSetup, **bus_kw: Any) -> None:
        self.bus = FakeBus(**bus_kw)
        self.events: List[Dict[str, Any]] = []
        self.svc = RingdownService(
            bus_factory=lambda: self.bus,
            home=home,
            engine_overrides={"settle_hold_s": 0.0},
            disable_settle_s=0.0,
        )
        self.svc.subscribe(self.events.append)
        self.setup = setup

    def connect(self) -> "Harness":
        self.svc.connect(self.setup)
        return self

    def of(self, kind: str) -> List[Dict[str, Any]]:
        return [e for e in list(self.events) if e.get("type") == kind]

    def axis(self, name: str) -> Dict[str, Any]:
        return next(a for a in self.svc.status()["axes"] if a["name"] == name)


def two_axis_setup() -> MachineSetup:
    return MachineSetup(
        name="test rig",
        interface="sim://a6x4",
        cycle_us=1000,
        axes=[AxisSetup("X", 0), AxisSetup("Y", 1)],
        source="manual",
    )


@pytest.fixture(autouse=True)
def no_linuxcnc(monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine running the tests may well have LinuxCNC on it."""
    monkeypatch.setattr(service_mod, "linuxcnc_conflicts", lambda *a, **k: [])
    monkeypatch.delenv("RINGDOWN_HOME", raising=False)


@pytest.fixture
def harness(tmp_path: Any) -> Callable[..., Harness]:
    made: List[Harness] = []

    def make(setup: MachineSetup = None, **bus_kw: Any) -> Harness:
        h = Harness(str(tmp_path / "home"), setup or two_axis_setup(), **bus_kw)
        made.append(h)
        return h

    yield make
    for h in made:
        h.svc.close()
