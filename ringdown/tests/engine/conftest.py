"""Shared fixtures: an opened FakeBus with enabled A6 drives, and tune IO."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from ringdown.bus.fake import FakeBus
from ringdown.contracts import AxisSetup, SlaveConfig
from ringdown.drives import a6ec
from ringdown.engine import OneClickTuner, StandaloneTuneIO, config_for_axis

FAST = {"settle_hold_s": 0.0}  # no real-time waiting in unit tests


def open_bus(axes: List[AxisSetup], **kw: Any) -> FakeBus:
    bus = FakeBus(**kw)
    bus.open(
        "sim://a6x4",
        [
            SlaveConfig(
                position=a.slave,
                rx_pdos=list(a6ec.PROFILE.rx_pdos),
                tx_pdos=list(a6ec.PROFILE.tx_pdos),
                max_step_counts=1.25 * a.max_vel * a.counts_per_unit * 1e-3 + 2,
                ferr_trip_counts=a.ferr_trip * a.counts_per_unit,
            )
            for a in axes
        ],
    )
    for a in axes:
        bus.enable(a.slave)
    return bus


class Rig:
    """One bus plus helpers to build engines on it."""

    def __init__(self, axes: List[AxisSetup], **bus_kw: Any) -> None:
        self.axes = {a.name: a for a in axes}
        self.bus = open_bus(axes, **bus_kw)
        self.backups: List[Tuple[str, str]] = []

    def io(self, name: str, cfg: Any = None, profile: Any = a6ec.PROFILE) -> StandaloneTuneIO:
        axis = self.axes[name]
        origin = next(a.cmd_counts for a in self.bus.snapshot().axes if a.position == axis.slave)

        def backup(label: str, notes: str) -> str:
            self.backups.append((name, label))
            return f"{label}_{len(self.backups)}"

        return StandaloneTuneIO(
            self.bus, axis, profile, origin, cfg, backup_fn=backup, disable_settle_s=0.0
        )

    def engine(
        self,
        name: str,
        profile_name: str = "balanced",
        dry_run: bool = False,
        options: Optional[Dict[str, Any]] = None,
        drive_profile: Any = a6ec.PROFILE,
        **kw: Any,
    ) -> OneClickTuner:
        opts = dict(FAST)
        opts.update(options or {})
        cfg, ignored = config_for_axis(self.axes[name], profile_name, dry_run, opts)
        assert not ignored
        return OneClickTuner(cfg, self.io(name, cfg, drive_profile), **kw)

    def gain(self, name: str, key: str) -> float:
        axis = self.axes[name]
        defn = a6ec.PROFILE.param_by_key[key]
        return defn.to_display(
            self.bus.raw(axis.slave, defn.index, defn.sub), axis.counts_per_unit
        )


@pytest.fixture
def rig() -> Callable[..., Rig]:
    def make(names: str = "X", **bus_kw: Any) -> Rig:
        axes = [AxisSetup(name=n, slave=i) for i, n in enumerate(names)]
        return Rig(axes, **bus_kw)

    return make
