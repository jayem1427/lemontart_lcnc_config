"""Tuning IO over a MotionBus: what the engine uses instead of LinuxCNC.

``StandaloneTuneIO`` binds one axis (AxisSetup + drive profile + the session
origin recorded when the axis was armed) to a MotionBus and gives the engine:

* parameter read / write in canonical roles (see drives.base.TuningMap),
  with the disable -> write -> enable -> wait-settled cycle the A6 wants
* the 0x6065 widen / restore pair (with a marker file so a crash cannot leave
  the wide window behind unnoticed)
* the stimulus as a per-cycle trajectory in counts, played and captured by
  the bus, with the following-error abort enforced by the bus every cycle
* standstill captures and plain moves inside the travel window

Units: everything the engine sees is axis units (mm / deg) relative to the
session origin, and % rated torque. Counts only exist below this module.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

import numpy as np

from ..contracts import AxisSetup, AxisSnapshot, BusSnapshot, Capture, MotionBus
from ..drives.base import DriveProfile
from .config import OneClickConfig, StimulusSpec
from .trajectory import build_stimulus, scurve_move

BackupFn = Callable[[str, str], str]  # (label, notes) -> backup id

PRE_S = 0.05  # captured before the first trajectory sample
POST_S = 0.05  # captured after the last (the stimulus has its own settle)
# Start-point drift (fraction of the stroke) tolerated before a stimulus.
START_TOLERANCE = 0.01


class StartPointAbort(Exception):
    """The move back to the start point tripped the following-error stop.

    That is a verdict on the gains being tried (the loop is unstable even on
    a short slow move), not a broken machine: callers turn it into an
    aborted measurement so the engine backs the gains off.
    """

    def __init__(self, capture: Capture) -> None:
        super().__init__(capture.abort_reason or "return to start aborted")
        self.capture = capture


class TuneIOError(RuntimeError):
    """The IO could not do what the engine asked."""


def axis_snapshot(bus: MotionBus, slave: int) -> Tuple[BusSnapshot, AxisSnapshot]:
    snap = bus.snapshot()
    for axis in snap.axes:
        if axis.position == slave:
            return snap, axis
    raise TuneIOError(f"slave {slave} is not on the bus")


class StandaloneTuneIO:
    name = "standalone"

    def __init__(
        self,
        bus: MotionBus,
        axis: AxisSetup,
        profile: DriveProfile,
        origin_counts: Optional[float],
        config: Optional[OneClickConfig] = None,
        backup_fn: Optional[BackupFn] = None,
        state_dir: Optional[str] = None,
        disable_settle_s: float = 0.15,
    ) -> None:
        self.bus = bus
        self.axis = axis
        self.profile = profile
        self.origin_counts = origin_counts
        self.cfg = config
        self.backup_fn = backup_fn
        self.state_dir = state_dir
        self.disable_settle_s = disable_settle_s

        self.slave = axis.slave
        self.unit = axis.unit
        self.cpu = float(axis.counts_per_unit)
        self.sign = 1.0 if axis.direction >= 0 else -1.0
        self.has_gain_map = profile.has_gain_map()
        self.profile_name = profile.name
        tuning = profile.tuning
        self.notch_disabled_hz = tuning.notch_disabled_hz if tuning else 8000.0
        self.manual_mode_value = tuning.manual_mode_value if tuning else 0.0
        # canonical role -> profile parameter key
        self._roles: Dict[str, str] = dict(tuning.as_dict()) if tuning else {}
        if profile.ferr_window_key in profile.param_by_key:
            self._roles["following_error"] = profile.ferr_window_key
        self._ferr_prior: Optional[float] = None
        # Where every stimulus starts. Set by the first stimulus (or a
        # deliberate move); the axis is brought back here before each one.
        self._home_counts: Optional[float] = None
        self._last_feed: float = 0.0
        self._no_motion = False  # set on cancel: nothing moves after that
        self.max_disable_drift = 0.5  # axis units the axis may move while disabled

    # -- conversions ----------------------------------------------------------

    def counts_to_units(self, counts: Any) -> Any:
        """A count *difference* (or error) in axis units."""
        return np.asarray(counts, dtype=float) * (self.sign / self.cpu)

    def units_to_counts(self, units: Any) -> Any:
        return np.asarray(units, dtype=float) * (self.sign * self.cpu)

    def position(self, snap: Optional[AxisSnapshot] = None) -> float:
        """Commanded position in axis units relative to the session origin."""
        if snap is None:
            _, snap = axis_snapshot(self.bus, self.slave)
        origin = self.origin_counts if self.origin_counts is not None else snap.cmd_counts
        return float(self.counts_to_units(snap.cmd_counts - origin))

    def _opt(self, name: str, default: Any) -> Any:
        return getattr(self.cfg, name, default) if self.cfg is not None else default

    # -- parameters -----------------------------------------------------------

    def read_params(self) -> Tuple[Dict[str, float], Dict[str, str]]:
        """(values by canonical role, {role: error}) for every mapped role."""
        by_key, failed_keys = self.profile.read_params(
            self.bus, self.slave, self.cpu, keys=list(self._roles.values())
        )
        values = {role: by_key[key] for role, key in self._roles.items() if key in by_key}
        failed = {
            role: failed_keys[key] for role, key in self._roles.items() if key in failed_keys
        }
        return values, failed

    def param_limits(self, role: str) -> Tuple[float, float]:
        defn = self.profile.param_by_key[self._roles[role]]
        return float(defn.min), float(defn.max)

    def is_writable(self, role: str) -> bool:
        key = self._roles.get(role)
        return bool(key) and self.profile.param_by_key[key].writable

    def write_params(self, values: Dict[str, float]) -> Dict[str, Any]:
        """Write canonical-role values. Result lists use the role names."""
        by_key = {self._roles[role]: value for role, value in values.items()}
        result = self.write_profile_params(by_key)
        back = {key: role for role, key in self._roles.items()}
        stored = {}
        for role, value in values.items():
            defn = self.profile.param_by_key[self._roles[role]]
            stored[role] = defn.to_display(defn.to_raw(value, self.cpu), self.cpu)
        return {
            "values": stored,  # what the drive holds after rounding to its resolution
            "written": [back.get(k, k) for k in result["written"]],
            "failed": [(back.get(k, k), err) for k, err in result["failed"]],
            "skipped": [back.get(k, k) for k in result["skipped"]],
            "cycled_enable": result["cycled_enable"],
        }

    def write_profile_params(self, by_key: Dict[str, float]) -> Dict[str, Any]:
        """Write profile-key values, cycling the enable when the drive needs it.

        After a disable -> enable cycle the axis must settle before anything
        moves (a first move straight after re-enable once tripped the mill's
        Z at 1 mm following error).
        """
        _, snap = axis_snapshot(self.bus, self.slave)
        live = bool(self._opt("live_writes", False))
        cycle = snap.enabled and not live and self.profile.needs_disable(by_key)
        # Actual, not commanded: after a tripped move the two differ by the
        # following error, and that is not motion while disabled.
        before_counts = float(snap.pos_counts)
        if cycle:
            if snap.busy:
                raise TuneIOError(f"axis {self.axis.name} is moving: cannot write parameters")
            self.bus.disable(self.slave)
            time.sleep(self.disable_settle_s)
        try:
            result = self.profile.write_params(self.bus, self.slave, by_key, self.cpu)
        except BaseException:
            if cycle:
                try:
                    self.bus.enable(self.slave)
                except Exception:  # noqa: BLE001 - the write error is the one to report
                    pass
            raise
        if cycle:
            try:
                self.bus.enable(self.slave)
            except Exception as exc:  # noqa: BLE001
                raise TuneIOError(
                    f"parameters were written ({', '.join(result['written']) or 'none'}) but "
                    f"axis {self.axis.name} could not be re-enabled: {exc}"
                ) from exc
            self._wait_settled()
            _, after = axis_snapshot(self.bus, self.slave)
            moved = abs(float(self.counts_to_units(after.pos_counts - before_counts)))
            if moved > self.max_disable_drift:
                raise TuneIOError(
                    f"axis {self.axis.name} moved {moved:.3f} {self.unit} while it was "
                    "disabled for a parameter write (no brake, or the brake slips). "
                    "Parameters were written. Use live writes for this axis."
                )
        result["cycled_enable"] = cycle
        return result

    def _wait_settled(self) -> None:
        limit = float(self._opt("settle_ferr", 0.02))
        hold = float(self._opt("settle_hold_s", 0.3))
        timeout = float(self._opt("settle_timeout_s", 5.0))
        deadline = time.monotonic() + timeout
        quiet_since: Optional[float] = None
        last = float("nan")
        while True:
            _, snap = axis_snapshot(self.bus, self.slave)
            now = time.monotonic()
            if snap.enabled and not snap.fault:
                last = abs(float(self.counts_to_units(snap.ferr_counts)))
                if last <= limit:
                    quiet_since = quiet_since if quiet_since is not None else now
                    if now - quiet_since >= hold:
                        return
                else:
                    quiet_since = None
            else:
                quiet_since = None
            if now >= deadline:
                break
            time.sleep(0.01)
        raise TuneIOError(
            f"axis {self.axis.name} did not settle after re-enable (|FERR| {last:.4f}, "
            f"need <= {limit:g} for {hold:g}s): check for sag / a brake, or use "
            "live writes if the drive accepts gain writes while enabled"
        )

    def save_backup(self, label: str, notes: str = "") -> str:
        if self.backup_fn is None:
            raise TuneIOError("no backup store configured")
        return self.backup_fn(label, notes)

    # -- 0x6065 window --------------------------------------------------------

    def _marker_path(self) -> Optional[str]:
        if not self.state_dir:
            return None
        return os.path.join(self.state_dir, f"ferr_window_{self.axis.name}.json")

    def relax_ferr_window(self, window: float) -> Tuple[float, float]:
        """Widen 0x6065 to ``window`` (never narrow). Returns (prior, now)."""
        values, failed = self.read_params()
        prior = values.get("following_error")
        if prior is None:
            raise TuneIOError(
                "cannot read 0x6065 following error window: "
                + failed.get("following_error", "not mapped")
            )
        target = max(float(prior), float(window))
        self._ferr_prior = float(prior)
        if target > prior + 1e-9:
            marker = self._marker_path()
            if marker:
                os.makedirs(os.path.dirname(marker), exist_ok=True)
                with open(marker, "w", encoding="utf-8") as handle:
                    json.dump(
                        {"axis": self.axis.name, "slave": self.slave, "prior": prior}, handle
                    )
            result = self.write_params({"following_error": target})
            if result["failed"]:
                raise TuneIOError(f"could not widen 0x6065: {result['failed']}")
        return float(prior), target

    def restore_ferr_window(self) -> None:
        if self._ferr_prior is None:
            return
        result = self.write_params({"following_error": self._ferr_prior})
        if result["failed"]:
            raise TuneIOError(f"could not restore 0x6065: {result['failed']}")
        self._ferr_prior = None
        marker = self._marker_path()
        if marker and os.path.exists(marker):
            os.remove(marker)

    def max_torque_pct(self) -> Optional[float]:
        return self.profile.read_torque_limit_pct(self.bus, self.slave)

    # -- state ----------------------------------------------------------------

    def machine_ready(self) -> Tuple[bool, str]:
        try:
            bus_snap, snap = axis_snapshot(self.bus, self.slave)
        except Exception as exc:  # noqa: BLE001
            return False, f"bus status unavailable: {exc}"
        name = self.axis.name
        if not bus_snap.open or not bus_snap.in_op:
            return False, "bus is not operational"
        if not bus_snap.wkc_ok:
            return False, "EtherCAT working counter error (check cabling)"
        if bus_snap.stop_latched:
            return False, f"bus stop is latched ({bus_snap.stop_reason}): clear it first"
        if snap.fault:
            return False, f"drive {name} is in fault ({snap.last_error or 'see drive panel'})"
        if not snap.enabled or self.origin_counts is None:
            return False, f"axis {name} is not armed (arm it first)"
        if snap.busy:
            return False, f"axis {name} is still moving"
        return True, "ok"

    def axis_state(self) -> Dict[str, Any]:
        _, snap = axis_snapshot(self.bus, self.slave)
        armed = self.origin_counts is not None
        return {
            "position": self.position(snap) if armed else None,
            "min_limit": -float(self.axis.travel_neg) if armed else None,
            "max_limit": float(self.axis.travel_pos) if armed else None,
            "opmode": None,  # the core keeps the drive in CSP; not exposed per axis
            "vertical": bool(self.axis.vertical),
            "enabled": snap.enabled,
        }

    def begin_session(self) -> None:
        pass

    def end_session(self) -> None:
        """Bring the axis back to where the stimuli started (unless the run
        was cancelled or the bus is stopped), then put the host
        following-error trip back to the axis setting."""
        try:
            bus_snap, snap = axis_snapshot(self.bus, self.slave)
            if (
                not self._no_motion
                and not bus_snap.stop_latched
                and snap.enabled
                and not snap.fault
            ):
                self._return_home()
        finally:
            self.bus.set_ferr_trip(self.slave, float(self.axis.ferr_trip) * self.cpu)

    # -- motion ---------------------------------------------------------------

    def dt(self) -> float:
        return self.bus.snapshot().cycle_us * 1e-6

    def stimulus_counts(self, spec: StimulusSpec, signed_stroke: float) -> np.ndarray:
        """The stimulus as absolute targets in counts from the current command."""
        _, snap = axis_snapshot(self.bus, self.slave)
        offsets = build_stimulus(
            signed_stroke,
            spec.feed,
            spec.cycles,
            spec.dwell_s,
            spec.settle_s,
            v_max=self.axis.max_vel,
            a_max=self.axis.max_accel,
            j_max=self.axis.max_jerk,
            dt=self.dt(),
        )
        return snap.cmd_counts + self.units_to_counts(offsets)

    def prepare_stimulus(
        self, spec: StimulusSpec, signed_stroke: float, abort_ferr: float
    ) -> np.ndarray:
        """Everything before a stimulus is played: set the following-error
        stop, bring the axis back to the common start point if an earlier
        move was cut short (with the gains the engine has set since), and
        build the trajectory."""
        bus_snap, _ = axis_snapshot(self.bus, self.slave)
        if bus_snap.stop_latched:
            raise TuneIOError(f"bus stop is latched ({bus_snap.stop_reason})")
        self.arm_measure(abort_ferr)
        self._last_feed = spec.feed
        # A few um of creep from a disable/enable cycle is not worth a move
        # under gains that have not been measured yet.
        self._return_home(
            tolerance=abs(signed_stroke) * START_TOLERANCE * self.cpu, abort_ferr=abort_ferr
        )
        traj = self.stimulus_counts(spec, signed_stroke)
        if self._home_counts is None:
            self._home_counts = float(traj[0])
        return traj

    def _return_home(self, tolerance: float = 1.0, abort_ferr: Optional[float] = None) -> None:
        if self._home_counts is None:
            return
        _, snap = axis_snapshot(self.bus, self.slave)
        if abs(snap.cmd_counts - self._home_counts) <= max(1.0, tolerance):
            return
        speed = max(self._last_feed / 120.0, 0.01 * self.axis.max_vel)  # half the stimulus feed
        traj = scurve_move(
            snap.cmd_counts,
            self._home_counts,
            min(speed, self.axis.max_vel) * self.cpu,
            self.axis.max_accel * self.cpu,
            self.axis.max_jerk * self.cpu,
            self.dt(),
        )
        capture = self._play_blocking({self.slave: traj})
        if capture.aborted:
            if abort_ferr is not None and self.tripped(capture, abort_ferr) is not None:
                raise StartPointAbort(capture)
            raise TuneIOError(
                f"axis {self.axis.name} could not return to its start point: "
                f"{capture.abort_reason}"
            )

    def arm_measure(self, abort_ferr: float) -> None:
        """Have the bus stop the move when |FERR| reaches ``abort_ferr`` (units)."""
        self.bus.set_ferr_trip(self.slave, abs(abort_ferr) * self.cpu)

    def tripped(self, capture: Capture, abort_ferr: float) -> Optional[float]:
        """The first following error (units) at/over the abort limit, or None."""
        ferr = np.abs(np.asarray(capture.ferr[self.slave], dtype=float)) / self.cpu
        over = np.nonzero(ferr >= abs(abort_ferr) * 0.999)[0]
        if over.size == 0:
            return None
        return float(self.counts_to_units(capture.ferr[self.slave][over[0]]))

    def extract(
        self,
        capture: Capture,
        abort_ferr: float,
        n_window: Optional[int] = None,
        cancelled: bool = False,
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """Turn this axis' slice of a capture into the engine's (samples, meta).

        ``n_window`` limits scoring to the first N rows (this axis' own
        stimulus when a shared play was padded to a longer one).
        """
        sl = slice(None, n_window)
        t = np.asarray(capture.t, dtype=float)[sl]
        fs = 1.0 / float(np.median(np.diff(t))) if t.size > 2 else 1.0 / self.dt()
        cmd = np.asarray(capture.cmd[self.slave], dtype=float)[sl]
        samples = self.counts_to_units(np.asarray(capture.ferr[self.slave], dtype=float)[sl])
        torque = self.sign * np.asarray(
            self.profile.torque_pct(np.asarray(capture.torque[self.slave], dtype=float)[sl])
        )
        meta: Dict[str, Any] = {
            "aborted": bool(capture.aborted),
            "abort_reason": str(capture.abort_reason or ""),
            "tripped_ferr": None,
            "position_drift": None,
            "fs_hz": fs,
            "torque_pct": torque,
            "pos_cmd": self.counts_to_units(cmd - cmd[0]) if cmd.size else cmd,
            "machine_fault": False,
            "capture_error": None,
            "capture": getattr(self.bus, "is_fake", False) and "fake-bus" or "bus",
        }
        if samples.size == 0:
            meta["capture_error"] = "empty capture"
            return samples, meta
        if cancelled:
            self._no_motion = True
            meta.update(aborted=True, abort_reason="cancelled")
            return samples, meta
        _, snap = axis_snapshot(self.bus, self.slave)
        if capture.aborted:
            trip = self.tripped(capture, abort_ferr)
            if trip is not None:
                meta["tripped_ferr"] = trip
                meta["abort_reason"] = (
                    f"FERR watchdog tripped at {trip:.4f} (limit {abs(abort_ferr):.4f})"
                )
            else:
                # Limit input, soft limit, comms, heartbeat...: not a tuning
                # outcome. The campaign must stop.
                meta["machine_fault"] = True
                meta["machine_state"] = capture.abort_reason or "bus stopped the move"
        if snap.fault or not snap.enabled:
            meta["machine_fault"] = True
            meta["machine_state"] = (
                f"drive fault ({snap.last_error})" if snap.fault else "drive dropped out of enable"
            )
        return samples, meta

    def recover(self, meta: Dict[str, Any]) -> None:
        """After a move this axis' following-error stop cut short: clear the
        bus stop so the campaign can go on. Nothing moves here: the axis is
        brought back to its start point before the next stimulus, by which
        time the engine has backed the gains off."""
        if not meta.get("aborted") or meta.get("machine_fault"):
            return
        if meta.get("abort_reason") == "cancelled":
            return  # the operator stopped it: leave any stop latched
        bus_snap, snap = axis_snapshot(self.bus, self.slave)
        if bus_snap.stop_latched:
            self.bus.clear_stop()
        if self._home_counts is not None:
            meta["position_drift"] = float(
                self.counts_to_units(snap.cmd_counts - self._home_counts)
            )

    def _play_blocking(
        self,
        trajectories: Dict[int, np.ndarray],
        cancel: Optional[threading.Event] = None,
    ) -> Capture:
        handle = self.bus.play(
            trajectories, pre_s=PRE_S, post_s=POST_S, capture_slaves=[self.slave]
        )
        return wait_play(handle, cancel, self.dt() * max(a.size for a in trajectories.values()))

    def run_stimulus(
        self,
        spec: StimulusSpec,
        signed_stroke: float,
        abort_ferr: float,
        cancel: threading.Event,
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """Play the stimulus on this axis alone and capture it."""
        if cancel.is_set():
            self._no_motion = True
            return np.zeros(0), {"aborted": True, "abort_reason": "cancelled"}
        try:
            traj = self.prepare_stimulus(spec, signed_stroke, abort_ferr)
        except StartPointAbort as stop:
            return self.start_point_answer(stop, abort_ferr)
        capture = self._play_blocking({self.slave: traj}, cancel)
        samples, meta = self.extract(capture, abort_ferr, cancelled=cancel.is_set())
        self.recover(meta)
        return samples, meta

    def start_point_answer(
        self, stop: StartPointAbort, abort_ferr: float
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """The aborted measurement that stands in for a stimulus that could
        not start because the move back to the start point tripped."""
        samples, meta = self.extract(stop.capture, abort_ferr)
        meta["during"] = "return to start"
        self.recover(meta)
        return samples, meta

    def rest_from_capture(self, capture: Capture) -> Dict[str, Any]:
        t = np.asarray(capture.t, dtype=float)
        fs = 1.0 / float(np.median(np.diff(t))) if t.size > 2 else 1.0 / self.dt()
        return {
            "ferr": self.counts_to_units(np.asarray(capture.ferr[self.slave], dtype=float)),
            "torque_pct": self.sign
            * np.asarray(
                self.profile.torque_pct(np.asarray(capture.torque[self.slave], dtype=float))
            ),
            "fs_hz": fs,
        }

    def capture_rest(self, seconds: float) -> Optional[Dict[str, Any]]:
        capture = self.bus.capture(max(seconds, 0.2), [self.slave])
        return self.rest_from_capture(capture)

    def move_trajectory(self, target: float, feed: float) -> np.ndarray:
        """Counts trajectory to ``target`` (axis units, session frame)."""
        if self.origin_counts is None:
            raise TuneIOError(f"axis {self.axis.name} is not armed")
        lo, hi = -float(self.axis.travel_neg), float(self.axis.travel_pos)
        if not (lo - 1e-9 <= target <= hi + 1e-9):
            raise TuneIOError(
                f"target {target:g} {self.unit} is outside the travel window [{lo:g}, {hi:g}]"
            )
        _, snap = axis_snapshot(self.bus, self.slave)
        goal = self.origin_counts + float(self.units_to_counts(target))
        speed = min(abs(feed) / 60.0, self.axis.max_vel)
        return scurve_move(
            snap.cmd_counts,
            goal,
            max(speed, 1e-6) * self.cpu,
            self.axis.max_accel * self.cpu,
            self.axis.max_jerk * self.cpu,
            self.dt(),
        )

    def move_to(self, target: float, feed: float) -> None:
        traj = self.move_trajectory(target, feed)
        if traj.size < 2:
            self._home_counts = float(traj[-1])
            return
        capture = self._play_blocking({self.slave: traj})
        if capture.aborted:
            raise TuneIOError(
                f"move to {target:g} {self.unit} was stopped: {capture.abort_reason}"
            )
        self._home_counts = float(traj[-1])  # stimuli now start from here


def wait_play(handle: Any, cancel: Optional[threading.Event], expected_s: float) -> Capture:
    """Wait for a play to finish; abort it on cancel or when it overruns."""
    deadline = time.monotonic() + expected_s * 3.0 + 10.0
    aborted = False
    while not handle.done():
        if not aborted and cancel is not None and cancel.is_set():
            handle.abort("cancelled")
            aborted = True
        elif not aborted and time.monotonic() > deadline:
            handle.abort("timeout")
            aborted = True
        time.sleep(0.004)
    return handle.wait(timeout=5.0)
