"""Crash-safe campaign journal (ported from the Lemontart one-click tuner).

Writes three kinds of file into one folder per axis and run:

* ``journal.md``     human narrative, appended and fsynced per event, so a
                     crash or power loss still leaves the story so far
* ``journal.json``   machine-readable event list, rewritten per event
* ``NN_<label>.csv`` raw samples for each measurement

Nothing here ever raises into the engine: a journaling failure must not make
a hardware situation worse.
"""

from __future__ import annotations

import json
import logging
import os
import time
import traceback
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

LOG = logging.getLogger(__name__)

ENGINE_VERSION = "3.0"  # Ringdown port of a6_auto_tune v2.1

EventHook = Callable[[Dict[str, Any]], None]


def jsonable(value: Any) -> Any:
    """Best-effort conversion for journal payloads (numpy scalars etc.)."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (str, bool)) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if hasattr(value, "tolist"):
        return jsonable(value.tolist())
    try:
        return jsonable(float(value))
    except (TypeError, ValueError):
        return str(value)


class TuneJournal:
    def __init__(
        self,
        directory: Optional[str],
        axis: str,
        header: Optional[Dict[str, Any]] = None,
        hook: Optional[EventHook] = None,
    ) -> None:
        self.dir = directory
        self.axis = axis
        self.hook = hook
        self.events: List[Dict[str, Any]] = []
        self._csv_index = 0
        self._t0 = time.time()
        self._md_path: Optional[str] = None
        self._json_path: Optional[str] = None
        if directory is None:
            return
        try:
            os.makedirs(directory, exist_ok=True)
            self._md_path = os.path.join(directory, "journal.md")
            self._json_path = os.path.join(directory, "journal.json")
            with open(self._md_path, "w", encoding="utf-8") as handle:
                handle.write(f"# Ringdown tune: axis {axis}\n\n")
                handle.write(f"- started: {datetime.now().isoformat(timespec='seconds')}\n")
                handle.write(f"- engine: ringdown v{ENGINE_VERSION}\n")
                for key, value in (header or {}).items():
                    handle.write(f"- {key}: {value}\n")
                handle.write("\n")
        except Exception:
            LOG.exception("journal init failed (continuing without files)")
            self._md_path = None
            self._json_path = None

    def event(self, phase: str, kind: str, message: str, **data: Any) -> None:
        entry: Dict[str, Any] = {
            "t": round(time.time() - self._t0, 3),
            "phase": phase,
            "kind": kind,
            "message": message,
        }
        if data:
            entry["data"] = jsonable(data)
        self.events.append(entry)
        if self.hook is not None:
            try:
                self.hook(entry)
            except Exception:
                LOG.exception("journal hook failed")
        if self._md_path is None:
            return
        try:
            with open(self._md_path, "a", encoding="utf-8") as handle:
                handle.write(f"**[{entry['t']:8.1f}s | {phase} | {kind}]** {message}\n")
                if data:
                    handle.write(
                        "```json\n"
                        + json.dumps(entry["data"], indent=2, sort_keys=True)
                        + "\n```\n"
                    )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            LOG.exception("journal.md append failed")
        self._dump_json()

    def record_samples(
        self,
        label: str,
        columns: Dict[str, Sequence[float]],
        fs_hz: float,
    ) -> Optional[str]:
        """Write one CSV (a column per signal). Returns its path or None."""
        if self._md_path is None or self.dir is None:
            return None
        self._csv_index += 1
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in label)
        path = os.path.join(self.dir, f"{self._csv_index:02d}_{safe}.csv")
        try:
            names = [n for n, col in columns.items() if col is not None and len(col)]
            rows = max((len(columns[n]) for n in names), default=0)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(f"# axis={self.axis} fs_hz={fs_hz:g} label={label}\n")
                handle.write(",".join(names) + "\n")
                for i in range(rows):
                    handle.write(
                        ",".join(
                            f"{float(columns[n][i]):.6f}" if i < len(columns[n]) else ""
                            for n in names
                        )
                        + "\n"
                    )
            return path
        except Exception:
            LOG.exception("journal sample CSV failed")
            return None

    def exception(self, phase: str, exc: BaseException) -> None:
        self.event(
            phase,
            "exception",
            f"{type(exc).__name__}: {exc}",
            traceback=traceback.format_exc(),
        )

    def finalize(self, status: str, summary: Dict[str, Any]) -> None:
        self.event("finalize", "result", f"campaign status: {status}", **summary)
        if self._md_path is None:
            return
        try:
            with open(self._md_path, "a", encoding="utf-8") as handle:
                handle.write(
                    f"\n---\n\n**FINAL STATUS: {status.upper()}** "
                    f"{datetime.now().isoformat(timespec='seconds')}\n"
                )
        except Exception:
            LOG.exception("journal finalize failed")

    def _dump_json(self) -> None:
        if self._json_path is None:
            return
        try:
            tmp = self._json_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(
                    {"axis": self.axis, "engine": ENGINE_VERSION, "events": self.events},
                    handle,
                    indent=1,
                )
            os.replace(tmp, self._json_path)
        except Exception:
            LOG.exception("journal.json dump failed")
