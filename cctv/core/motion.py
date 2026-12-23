"""Background-subtraction based motion detection.

Uses MOG2 history learning plus morphological filtering, contour-area
thresholding, configurable ignore rectangles and an inter-event cooldown.
Emits MotionEvent objects consumed by the orchestrator.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import List, Tuple

import cv2
import numpy as np

log = logging.getLogger(__name__)

Rect = Tuple[int, int, int, int]


@dataclass
class MotionEvent:
    started_at: float
    ended_at: float | None = None
    score: float = 0.0                     # largest observed changed-area %
    regions: List[Rect] = field(default_factory=list)


class MotionDetector:
    def __init__(self, cfg):
        m = cfg.motion
        self.enabled = bool(m.enabled)
        self.threshold = int(m.threshold)
        self.min_area_pct = float(m.min_area_percent)
        self.cooldown = float(m.cooldown_seconds)
        self.warmup_frames = int(m.warmup_frames)
        self.ignore_rects = [
            (int(r["x"]), int(r["y"]), int(r["w"]), int(r["h"]))
            for r in (m.ignore_rects or [])
        ]
        self._bg = cv2.createBackgroundSubtractorMOG2(
            history=250, detectShadows=False, varThreshold=max(16, self.threshold)
        )
        self._seen = 0
        self._active_since: float | None = None
        self._peak_score = 0.0
        self._regions: List[Rect] = []
        self.last_event_end = 0.0
        self.currently_active = False

    def reset(self) -> None:
        """Reset event bookkeeping (called after mode flips)."""
        self._seen = 0
        self._active_since = None
        self._peak_score = 0.0
        self._regions = []

    def process(self, frame: np.ndarray) -> tuple[bool, float, List[Rect]]:
        """Feed one frame; returns (is_motion_now, changed_pct, rects)."""
        if not self.enabled:
            return False, 0.0, []

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)

        fgmask = self._bg.apply(gray)
        _, thresh = cv2.threshold(fgmask, self.threshold, 255, cv2.THRESH_BINARY)
        thresh = cv2.dilate(thresh, None, iterations=2)
        thresh = cv2.erode(thresh, None, iterations=1)

        # blank-out ignored zones
        for (x, y, w, h) in self.ignore_rects:
            cv2.rectangle(thresh, (x, y), (x + w, y + h), 0, -1)

        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        frame_area = frame.shape[0] * frame.shape[1]
        min_px = frame_area * (self.min_area_pct / 100.0)

        rects: List[Rect] = []
        total_changed = 0.0
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_px:
                continue
            rects.append(tuple(map(int, cv2.boundingRect(cnt))))
            total_changed += area

        pct = 100.0 * total_changed / frame_area
        self._seen += 1
        warming_up = self._seen < self.warmup_frames
        detected = bool(rects) and not warming_up
        return detected, pct, rects

    # ---- event bookkeeping -------------------------------------------------
    def note_detection(self, detected: bool, pct: float, rects: List[Rect],
                       now: float | None = None) -> MotionEvent | None:
        """Track event lifecycle; returns a completed MotionEvent once."""
        now = now or time.time()
        completed = None

        if detected:
            self.currently_active = True
            if self._active_since is None:
                self._active_since = now
                self._peak_score = pct
                self._regions = list(rects)
            else:
                self._peak_score = max(self._peak_score, pct)
                self._regions.extend(rects[:4])
        elif self.currently_active:
            self.currently_active = False
            if self._active_since is not None and (now - self.last_event_end) >= self.cooldown:
                completed = MotionEvent(started_at=self._active_since, ended_at=now,
                                        score=self._peak_score, regions=self._regions)
                self.last_event_end = now
            self._active_since = None
            self._peak_score = 0.0
            self._regions = []

        return completed
