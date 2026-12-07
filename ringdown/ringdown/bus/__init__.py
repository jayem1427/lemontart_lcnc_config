"""Motion bus implementations.

``ringdown.bus.rt.RtBus`` is the real one: a ctypes binding to the C
real-time core (``ringdown/core``), which talks EtherCAT through SOEM or runs
the built-in simulator (``sim://a6x4``). ``ringdown.bus.fake.FakeBus`` is the
pure-Python stand-in for unit tests.

Nothing is imported here until it is asked for, so ``import ringdown.bus``
never needs the compiled library.
"""

from typing import Any

_RT_NAMES = (
    "BusTimeout",
    "MotionRefused",
    "RtBus",
    "RtBusError",
    "RtPlayHandle",
    "SdoError",
    "StopLatched",
    "find_library",
)

__all__ = list(_RT_NAMES)


def __getattr__(name: str) -> Any:
    if name in _RT_NAMES:
        from . import rt  # noqa: PLC0415

        return getattr(rt, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
