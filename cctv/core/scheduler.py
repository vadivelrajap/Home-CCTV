"""Weekly recurring schedule evaluation.

Each schedule entry defines a weekly window (days + start/end clock times)
plus actions describing desired behaviour while the window is ACTIVE::

    - id: night-watch
      days: []                 # empty = every day (0=Mon .. 6=Sun)
      start: "22:00"
      end: "06:00"             # wraps past midnight fine
      actions:
        mode: armed            # armed|disarmed|recording
        record_continuous: true|false

When multiple windows overlap, entries defined LATER in the list win.
Outside any window the manual mode chosen on the dashboard applies.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Iterable, List, Optional

log = logging.getLogger(__name__)


@dataclass
class ScheduleWindow:
    sid: str
    days: List[int]
    start_hm: tuple[int, int]
    end_hm: tuple[int, int]
    actions: dict = field(default_factory=dict)

    def active_at(self, dt: datetime) -> bool:
        sh, sm = self.start_hm
        eh, em = self.end_hm
        cur = dt.hour * 60 + dt.minute
        start_m, end_m = sh * 60 + sm, eh * 60 + em
        today = dt.weekday()
        yesterday = (today - 1) % 7

        if start_m == end_m:
            return False
        if start_m < end_m:                      # same-day window
            return (not self.days or today in self.days) and start_m <= cur < end_m
        # wraps midnight: belongs to today's late part OR yesterday's tail
        if cur >= start_m:
            return not self.days or today in self.days
        return (cur < end_m) and (not self.days or yesterday in self.days)

    def next_transition_after(self, dt: datetime) -> datetime:
        """Rough estimate of the next boundary (start or end) after ``dt``."""
        candidates: List[datetime] = []
        for delta_days in range(-1, 8):
            base = (dt + timedelta(days=delta_days)).date()
            wd = (dt + timedelta(days=delta_days)).weekday()
            prev_wd = (wd - 1) % 7
            for hhmm, is_start in ((self.start_hm, True), (self.end_hm, False)):
                cand = datetime(base.year, base.month, base.day, hhmm[0], hhmm[1])
                if cand <= dt:
                    continue
                if is_start:
                    if not self.days or wd in self.days:
                        candidates.append(cand)
                else:
                    # an end belongs to the window that began the same day
                    # (non-wrapping) or the previous day (wrapping)
                    wraps = self.start_hm > self.end_hm
                    owner_day = prev_wd if wraps else wd
                    if not self.days or owner_day in self.days:
                        candidates.append(cand)
        return min(candidates) if candidates else dt + timedelta(hours=12)


def parse_schedules(raw_list: Iterable[dict]) -> List[ScheduleWindow]:
    windows: List[ScheduleWindow] = []
    for i, raw in enumerate(raw_list or []):
        try:
            sh, sm = map(int, str(raw["start"]).split(":"))
            eh, em = map(int, str(raw["end"]).split(":"))
            days = sorted({int(d) for d in (raw.get("days") or [])})
            windows.append(ScheduleWindow(
                sid=str(raw.get("id") or f"schedule-{i+1}"),
                days=[d for d in days if 0 <= d <= 6],
                start_hm=(sh % 24, sm % 60),
                end_hm=(eh % 24, em % 60),
                actions=dict(raw.get("actions") or {}),
            ))
        except Exception as exc:  # noqa: BLE001
            log.error("Skipping invalid schedule #%d: %s", i, exc)
    return windows


def effective_actions(windows: List[ScheduleWindow], dt: datetime) -> dict:
    """Merge actions of all active windows (later definitions win)."""
    merged: dict = {}
    for w in windows:
        if w.active_at(dt):
            merged.update(w.actions)
    return merged


class SchedulerThread(threading.Thread):
    """Re-evaluates schedules periodically and pushes changes to a callback."""

    def __init__(self, cfg_getter: Callable[[], object],
                 on_change: Callable[[dict, Optional[ScheduleWindow]], None]):
        super().__init__(daemon=True, name="scheduler")
        self._cfg_getter = cfg_getter
        self._on_change = on_change
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._last_signature: Optional[tuple] = None
        self.windows: List[ScheduleWindow] = []

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake.set()

    def run(self) -> None:
        while not self._stop_evt.is_set():
            cfg = self._cfg_getter()
            self.windows = parse_schedules(getattr(cfg, "schedules", []) or [])
            now = datetime.now()
            actions = effective_actions(self.windows, now)
            signature = tuple(sorted(actions.items()))
            if signature != self._last_signature:
                self._last_signature = signature
                active_ids = [w.sid for w in self.windows if w.active_at(now)]
                log.info("Schedule state -> %s (windows: %s)",
                         actions or "(manual mode)", ", ".join(active_ids) or "-")
                self._on_change(actions, None)
            self._wake.wait(timeout=20.0)
            self._wake.clear()
