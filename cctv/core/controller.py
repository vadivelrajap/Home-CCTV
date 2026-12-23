"""System mode controller.

Modes
-----
ARMED      – motion detection active; records motion clips (+ optional
             continuous recording if configured).
DISARMED   – passive streaming only; no detection, no recording.
RECORDING  – continuous segmented recording (detection stays active).

Scheduled windows can temporarily override the manual mode; the most recent
evaluation wins until the window ends.
"""

from __future__ import annotations

import logging
import threading
from enum import Enum

log = logging.getLogger(__name__)


class Mode(Enum):
    ARMED = "armed"
    DISARMED = "disarmed"
    RECORDING = "recording"


class Controller:
    def __init__(self, initial_mode: Mode = Mode.DISARMED):
        self.manual_mode = initial_mode
        self.scheduled_override: dict = {}
        self._listeners = []
        self._lock = threading.RLock()
        self.effective = initial_mode
        self.force_continuous = False

    # ------------------------------------------------------------- listeners
    def subscribe(self, fn) -> None:
        self._listeners.append(fn)

    def _emit(self) -> None:
        for fn in self._listeners:
            try:
                fn(self.effective, self.force_continuous)
            except Exception:  # noqa: BLE001
                log.exception("Controller listener failed")

    # ------------------------------------------------------------------ ops
    def set_manual_mode(self, mode: Mode) -> None:
        with self._lock:
            self.manual_mode = mode
            self._recompute_locked()

    def apply_schedule(self, actions: dict) -> None:
        with self._lock:
            self.scheduled_override = dict(actions or {})
            self._recompute_locked()

    def _recompute_locked(self) -> None:
        ov = self.scheduled_override
        mode_name = ov.get("mode")
        if mode_name in {m.value for m in Mode}:
            eff = Mode(mode_name)
        else:
            eff = self.manual_mode
        self.force_continuous = bool(ov.get("record_continuous")) or eff is Mode.RECORDING
        changed = eff != getattr(self, "_prev_effective", None) or \
            self.force_continuous != getattr(self, "_prev_fc", None)
        self.effective = eff
        if changed:
            log.info("Effective mode: %s%s", eff.value.upper(),
                     " (+forced continuous)" if self.force_continuous else "")
            self._prev_effective = eff
            self._prev_fc = self.force_continuous
            self._emit()

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        with self._lock:
            return {
                "manual_mode": self.manual_mode.value,
                "effective_mode": self.effective.value,
                "scheduled_override": dict(self.scheduled_override),
                "force_continuous": self.force_continuous,
            }
