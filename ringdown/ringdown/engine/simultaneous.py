"""Tune several axes at once, in lockstep.

One ``OneClickTuner`` per axis, each run as a generator (``steps()``). The
coordinator advances every engine until it asks for something, then serves
the requests together:

* **Stimulus**: every axis that asked for a measurement gets its stimulus
  built; all of them go to the bus in ONE ``play()`` call, so they start on
  the same cycle. Shorter stimuli are padded by holding their last sample.
  Each engine then scores its own axis from the shared capture, over its own
  stimulus window only (so a neighbour's longer move does not dilute it).
* **Standstill captures** are served first, with nothing moving, so a rest
  check never sees another axis' stimulus.
* **Moves** (multi-position verify) are served one at a time.

Engines do not all take the same number of steps. An axis that has finished
simply holds position; it is still captured in every round.

Cross-axis coupling is reported (never acted on) in three ways:

1. *holding axis*: its hold following error grows well beyond what it was
   when it first held, after another axis changed gains
2. *moving axis whose gains did not change* since its previous round gets a
   clearly worse score (beyond its own noise bar), after another axis
   changed gains
3. *final check*: once every engine is done, all stimuli are played together
   one more time with the final gains; an axis that is unstable there is
   flagged

If the bus aborts a shared move because one axis crossed its following-error
limit, only that axis' engine is told (it backs off, as in a solo run). The
other axes' round is void: they return to their start and repeat it.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Generator, List, Optional

import numpy as np

from ..contracts import MotionBus
from .io import POST_S, PRE_S, StandaloneTuneIO, StartPointAbort, wait_play
from .tuner import (
    MoveRequest,
    OneClickResult,
    OneClickTuner,
    RestRequest,
    StimulusRequest,
)

CouplingFn = Callable[[Dict[str, Any]], None]
RoundFn = Callable[[int, Dict[str, str]], None]

TUNED_OK = ("improved", "margin_limited", "no_change", "reverted")


@dataclass
class Member:
    """One axis in a simultaneous run."""

    engine: OneClickTuner
    io: StandaloneTuneIO

    @property
    def axis(self) -> str:
        return self.engine.cfg.axis


@dataclass
class _Track:
    member: Member
    gen: Generator[Any, Any, OneClickResult]
    pending: Any = None
    result: Optional[OneClickResult] = None
    retries: int = 0
    prev_gains: Optional[Dict[str, float]] = None  # at its previous stimulus round
    prev_score: Optional[float] = None
    prev_unstable: bool = False
    hold_ref: Optional[float] = None  # hold FERR rms when it first held
    hold_ref_gains: Dict[str, Dict[str, float]] = field(default_factory=dict)


class SimultaneousCoordinator:
    def __init__(
        self,
        bus: MotionBus,
        members: List[Member],
        cancel: Optional[threading.Event] = None,
        on_coupling: Optional[CouplingFn] = None,
        on_round: Optional[RoundFn] = None,
        max_retries: int = 2,
        hold_factor: float = 0.5,
        final_check: bool = True,
    ) -> None:
        if len({m.axis for m in members}) != len(members):
            raise ValueError("duplicate axis in simultaneous run")
        if len({m.io.slave for m in members}) != len(members):
            raise ValueError("two axes share a slave")
        self.bus = bus
        self.cancel = cancel if cancel is not None else threading.Event()
        self.on_coupling = on_coupling
        self.on_round = on_round
        self.max_retries = max_retries
        self.hold_factor = hold_factor
        self.final_check = final_check
        self.tracks: Dict[str, _Track] = {}
        for m in members:
            m.engine._cancel = self.cancel  # one cancel for the whole run
            self.tracks[m.axis] = _Track(member=m, gen=m.engine.steps())
        self.rounds = 0
        self.coupling: List[Dict[str, Any]] = []
        self.round_log: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ run

    def run(self) -> Dict[str, OneClickResult]:
        for track in self.tracks.values():
            self._advance(track, first=True)
        while any(t.result is None for t in self.tracks.values()):
            active = [t for t in self.tracks.values() if t.result is None]
            movers = [t for t in active if isinstance(t.pending, MoveRequest)]
            if movers:
                for track in movers:
                    self._serve_move(track)
                continue
            resting = [t for t in active if isinstance(t.pending, RestRequest)]
            if resting:
                self._serve_rest(resting)
                continue
            stim = [t for t in active if isinstance(t.pending, StimulusRequest)]
            if stim:
                self._serve_stimulus(stim)
                continue
            for track in active:  # unknown request: let the engine fail cleanly
                self._advance(track, exc=RuntimeError(f"unknown request {track.pending!r}"))
        if self.final_check and not self.cancel.is_set():
            self._final_check()
        for event in self.coupling:
            for axis in [event["victim"], *event.get("suspects", [])]:
                result = self.tracks[axis].result
                if result is not None and event["message"] not in result.notes:
                    result.notes.append(event["message"])
        return {axis: t.result for axis, t in self.tracks.items() if t.result is not None}

    # -------------------------------------------------------------- serving

    def _advance(
        self,
        track: _Track,
        answer: Any = None,
        exc: Optional[BaseException] = None,
        first: bool = False,
    ) -> None:
        try:
            if first:
                track.pending = next(track.gen)
            elif exc is not None:
                track.pending = track.gen.throw(exc)
            else:
                track.pending = track.gen.send(answer)
        except StopIteration as stop:
            track.pending = None
            track.result = stop.value

    def _serve_move(self, track: _Track) -> None:
        request: MoveRequest = track.pending
        try:
            track.member.io.move_to(request.target, request.feed)
        except Exception as exc:  # noqa: BLE001 - the engine decides
            self._advance(track, exc=exc)
            return
        self._advance(track, None)

    def _serve_rest(self, resting: List[_Track]) -> None:
        seconds = max(max(t.pending.seconds for t in resting), 0.2)
        slaves = [t.member.io.slave for t in self.tracks.values()]
        try:
            capture = self.bus.capture(seconds, slaves)
        except Exception as exc:  # noqa: BLE001
            for track in resting:
                self._advance(track, exc=exc)
            return
        for track in resting:
            self._advance(track, track.member.io.rest_from_capture(capture))

    def _play_together(self, tracks: List[_Track]) -> Dict[str, Any]:
        """Build every stimulus, play them in one call, return the pieces."""
        trajs: Dict[int, np.ndarray] = {}
        lengths: Dict[str, int] = {}
        early: Dict[str, Any] = {}
        for track in tracks:
            engine, io = track.member.engine, track.member.io
            try:
                traj = io.prepare_stimulus(
                    engine.cfg.stimulus, engine.signed_stroke, engine.abort_ferr
                )
            except StartPointAbort as stop:
                # Unstable even on the short move back to the start: that is
                # this axis' answer for the round; the others still play.
                early[track.member.axis] = io.start_point_answer(stop, engine.abort_ferr)
                continue
            lengths[track.member.axis] = int(traj.size)
            trajs[io.slave] = traj
        if not trajs:
            return {"capture": None, "windows": {}, "early": early}
        longest = max(lengths.values())
        for slave, traj in trajs.items():
            if traj.size < longest:
                trajs[slave] = np.concatenate([traj, np.full(longest - traj.size, traj[-1])])
        dt = tracks[0].member.io.dt()
        handle = self.bus.play(
            trajs,
            pre_s=PRE_S,
            post_s=POST_S,
            capture_slaves=[t.member.io.slave for t in self.tracks.values()],
        )
        capture = wait_play(handle, self.cancel, longest * dt)
        margin = int(round((PRE_S + POST_S) / dt))
        return {
            "capture": capture,
            "windows": {axis: n + margin for axis, n in lengths.items()},
            "early": early,
        }

    def _serve_stimulus(self, stim: List[_Track]) -> None:
        self.rounds += 1
        labels = {t.member.axis: t.pending.label for t in stim}
        for axis, track in self.tracks.items():
            if axis not in labels:
                labels[axis] = "(holding)" if track.result is not None else "(waiting)"
        if self.on_round is not None:
            try:
                self.on_round(self.rounds, labels)
            except Exception:  # noqa: BLE001
                pass
        gains_now = {
            axis: t.member.engine.current_gains() for axis, t in self.tracks.items()
        }
        try:
            played = self._play_together(stim)
        except Exception as exc:  # noqa: BLE001 - every engine in the round fails cleanly
            for track in stim:
                self._advance(track, exc=exc)
            return
        early = played["early"]
        if early:
            self.round_log.append(
                {
                    "round": self.rounds,
                    "axes": sorted(early),
                    "labels": {a: labels[a] for a in early},
                    "aborted": True,
                    "culprits": sorted(early),
                    "during": "return to start",
                }
            )
            for track in list(stim):
                if track.member.axis in early:
                    self._advance(track, early[track.member.axis])
            stim = [t for t in stim if t.member.axis not in early]
        capture = played["capture"]
        if capture is None:
            return
        cancelled = self.cancel.is_set()
        culprits: List[str] = []
        if capture.aborted and not cancelled:
            culprits = [
                t.member.axis
                for t in stim
                if t.member.io.tripped(capture, t.member.engine.abort_ferr) is not None
            ]
        self.round_log.append(
            {
                "round": self.rounds,
                "axes": sorted(t.member.axis for t in stim),
                "labels": dict(labels),
                "aborted": bool(capture.aborted),
                "culprits": culprits,
            }
        )

        answers: Dict[str, Any] = {}
        for track in stim:
            axis = track.member.axis
            engine, io = track.member.engine, track.member.io
            innocent = bool(culprits) and axis not in culprits
            if innocent and track.retries < self.max_retries:
                # Another axis tripped: this axis' move was cut short through
                # no fault of its own. Go back and repeat the round.
                track.retries += 1
                engine.journal.event(
                    "measure",
                    "retry",
                    f"round {self.rounds} void: {', '.join(culprits)} stopped the "
                    f"shared move ({capture.abort_reason}); repeating {labels[axis]}",
                )
                io.recover({"aborted": True})
                continue
            track.retries = 0
            samples, meta = io.extract(
                capture, engine.abort_ferr, played["windows"][axis], cancelled
            )
            io.recover(meta)
            answers[axis] = (samples, meta)

        if not capture.aborted:
            self._check_holders(capture, stim, gains_now)
        for track in stim:
            axis = track.member.axis
            if axis not in answers:
                continue
            self._advance(track, answers[axis])
            if not capture.aborted:
                self._check_mover(track, gains_now)
        for track in stim:
            track.prev_gains = gains_now[track.member.axis]

    # ------------------------------------------------------------- coupling

    def _changed_since(
        self, reference: Dict[str, Dict[str, float]], now: Dict[str, Dict[str, float]], skip: str
    ) -> List[str]:
        return sorted(
            axis
            for axis, gains in now.items()
            if axis != skip and axis in reference and _differs(reference[axis], gains)
        )

    def _report(self, event: Dict[str, Any]) -> None:
        """Record a coupling finding once per (kind, victim, suspects)."""
        event["round"] = self.rounds
        for earlier in self.coupling:
            if all(earlier[k] == event[k] for k in ("kind", "victim", "suspects")):
                if event["after"] is not None and event["after"] > (earlier["after"] or 0.0):
                    earlier["worst"] = event["after"]
                return
        self.coupling.append(event)
        victim = self.tracks[event["victim"]]
        victim.member.engine.journal.event("coupling", event["kind"], event["message"], detail=event)
        if self.on_coupling is not None:
            try:
                self.on_coupling(event)
            except Exception:  # noqa: BLE001
                pass

    def _check_holders(
        self, capture: Any, stim: List[_Track], gains_now: Dict[str, Dict[str, float]]
    ) -> None:
        moving = {t.member.axis for t in stim}
        for axis, track in self.tracks.items():
            if axis in moving or track.result is None:
                continue
            if track.result.status not in TUNED_OK + ("dry_run",):
                continue
            io = track.member.io
            ferr = io.counts_to_units(np.asarray(capture.ferr[io.slave], dtype=float))
            rms = float(np.sqrt(np.mean(ferr * ferr))) if ferr.size else 0.0
            if track.hold_ref is None or rms < track.hold_ref:
                track.hold_ref = rms
                track.hold_ref_gains = {a: dict(g) for a, g in gains_now.items()}
                continue
            cfg = track.member.engine.cfg
            factor = max(self.hold_factor, 2.0 * track.member.engine.noise_bar_pct / 100.0)
            if (
                rms > track.hold_ref * (1.0 + factor)
                and rms - track.hold_ref > cfg.min_meaningful_rms
            ):
                suspects = self._changed_since(track.hold_ref_gains, gains_now, axis)
                if not suspects:
                    continue
                self._report(
                    {
                        "kind": "hold",
                        "victim": axis,
                        "suspects": suspects,
                        "before": track.hold_ref,
                        "after": rms,
                        "message": (
                            f"cross-axis coupling: {axis} (holding, gains unchanged) "
                            f"following error rms rose {track.hold_ref:.5f} -> {rms:.5f} "
                            f"{io.unit} after {', '.join(suspects)} changed gains"
                        ),
                    }
                )

    def _check_mover(self, track: _Track, gains_now: Dict[str, Dict[str, float]]) -> None:
        engine = track.member.engine
        axis = track.member.axis
        m = engine._last
        if m is None:
            return
        gains = gains_now[axis]
        unchanged = track.prev_gains is not None and not _differs(track.prev_gains, gains)
        if unchanged and track.prev_score and not track.prev_unstable and not m.aborted:
            bar = max(2.0 * engine.noise_bar_pct, 10.0)
            worse = m.score > track.prev_score * (1.0 + bar / 100.0)
            if worse or m.unstable:
                previous = {
                    a: t.prev_gains for a, t in self.tracks.items() if t.prev_gains is not None
                }
                suspects = self._changed_since(previous, gains_now, axis)
                if suspects:
                    self._report(
                        {
                            "kind": "moving",
                            "victim": axis,
                            "suspects": suspects,
                            "before": track.prev_score,
                            "after": m.score,
                            "message": (
                                f"cross-axis coupling: {axis} score went "
                                f"{track.prev_score:.5f} -> {m.score:.5f} with its own gains "
                                f"unchanged ({'unstable: ' + m.unstable_why if m.unstable else f'beyond its {bar:.0f}% noise bar'}) "
                                f"after {', '.join(suspects)} changed gains"
                            ),
                        }
                    )
        track.prev_score = m.score
        track.prev_unstable = m.unstable

    def _final_check(self) -> None:
        """All stimuli together once more, with the final gains."""
        tuned = [
            t
            for t in self.tracks.values()
            if t.result is not None and t.result.status in TUNED_OK
        ]
        if len(tuned) < 2:
            return
        self.rounds += 1
        try:
            played = self._play_together(tuned)
        except Exception as exc:  # noqa: BLE001
            for track in tuned:
                track.member.engine.journal.event(
                    "verify", "warning", f"final all-axes check could not run: {exc}"
                )
            return
        capture = played["capture"]
        self.round_log.append(
            {
                "round": self.rounds,
                "axes": sorted(t.member.axis for t in tuned),
                "labels": {t.member.axis: "final_check" for t in tuned},
                "aborted": bool(capture.aborted),
                "culprits": [],
            }
        )
        for track in tuned:
            engine, io = track.member.engine, track.member.io
            axis = track.member.axis
            samples, meta = io.extract(
                capture, engine.abort_ferr, played["windows"][axis], self.cancel.is_set()
            )
            io.recover(meta)
            if self.cancel.is_set():
                continue
            m = engine.score_external("final_check", samples, meta)
            if m.unstable:
                self._report(
                    {
                        "kind": "final_check",
                        "victim": axis,
                        "suspects": sorted(t.member.axis for t in tuned if t is not track),
                        "before": track.result.final_score,
                        "after": m.score,
                        "message": (
                            f"WARNING: {axis} is not clean when all tuned axes move "
                            f"together with the final gains: {m.unstable_why}. "
                            "Check it before trusting this tune."
                        ),
                    }
                )
            else:
                track.result.notes.append(
                    f"final all-axes check: stable (score {m.score:.5f} {io.unit})"
                )
            try:
                io.end_session()
            except Exception:  # noqa: BLE001
                pass


def _differs(a: Dict[str, float], b: Dict[str, float]) -> bool:
    keys = set(a) | set(b)
    return any(abs(a.get(k, float("nan")) - b.get(k, float("nan"))) > 1e-9 or (k in a) != (k in b) for k in keys)
