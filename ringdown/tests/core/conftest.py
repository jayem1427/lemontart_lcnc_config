"""Fixtures for the real-time core tests. Everything runs on the built-in
simulator (``sim://a6xN``); no hardware, no root.

The compiled library must exist (``ringdown/core/build.sh``); the whole
directory is skipped with a clear reason when it does not.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rt_helpers import a6_config  # noqa: E402

from ringdown.bus import rt  # noqa: E402

try:
    rt.find_library()
    _LIB_ERROR = ""
except rt.RtBusError as exc:  # pragma: no cover - depends on the build
    _LIB_ERROR = str(exc)


def pytest_collection_modifyitems(config, items):
    if not _LIB_ERROR:
        return
    skip = pytest.mark.skip(reason=_LIB_ERROR)
    here = Path(__file__).resolve().parent
    for item in items:
        if here in Path(str(item.fspath)).resolve().parents:
            item.add_marker(skip)


@pytest.fixture
def make_bus():
    """Factory: make_bus(n=4, fast=True, **RtBus kwargs) -> an opened RtBus. Closed at teardown."""
    made = []

    def _make(n: int = 4, fast: bool = True, configs=None, url_extra: str = "", cycle_us: int = 1000, **kw):
        kw.setdefault("rt_priority", 0)  # tests must not grab real-time priority
        kw.setdefault("lock_memory", False)
        bus = rt.RtBus(sim_fast=fast, **kw)
        made.append(bus)
        bus.open(f"sim://a6x{n}{url_extra}", configs or [a6_config(i) for i in range(n)], cycle_us=cycle_us)
        return bus

    yield _make
    for bus in made:
        bus.close()


@pytest.fixture
def bus(make_bus):
    """Four simulated A6-EC drives, fast mode (moves run as fast as the CPU allows)."""
    return make_bus(4, fast=True)
