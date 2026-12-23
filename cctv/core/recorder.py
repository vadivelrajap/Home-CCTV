"""Video recording engine.

Two kinds of output land in ``<recordings>/YYYY-MM-DD/``:

* Continuous segments – fixed-length MP4 chunks recorded while the system
  is in RECORDING mode (or a schedule forces continuous recording).
* Motion clips – triggered by motion events; a ring buffer keeps a few
  seconds of *pre-motion* footage and recording continues for
  ``post_motion_seconds`` after movement stops.
"""

from __future__ import annotations

import collections
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Deque, Optional, Tuple

import cv2
import numpy as np

from ..config import resolve_project_path

log = logging.getLogger(__name__)


def _fourcc_candidates():
    # mp4v is widely supported by OpenCV builds; avc1/H264 nicer if present.
    for cc in ("avc1", "H264", "mp4v"):
        yield cv2.VideoWriter_fourcc(*cc)


class Recorder:
    def __init__(self, cfg):
        self.cfg = cfg.recording
        self.base_dir = resolve_project_path(self.cfg.dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.segment_seconds = int(self.cfg.segment_seconds)
        self.post_motion = float(self.cfg.post_motion_seconds)
        self.pre_buffer_seconds = 3.0
        self.max_clips_per_hour = int(self.cfg.max_clips_per_hour)

        self.continuous_on = False
        self.motion_armed = bool(self.cfg.motion_record)

        self._writer: Optional[cv2.VideoWriter] = None
        self._writer_kind: Optional[str] = None
        self._seg_started = 0.0
        self._clip_deadline = 0.0
        self._buffer: Deque[Tuple[float, np.ndarray]] = collections.deque(
            maxlen=int(cfg.camera.framerate * self.pre_buffer_seconds) + 1
        )
        self._clips_this_hour: Deque[float] = collections.deque(maxlen=256)
        self._lock = threading.Lock()
        self.size: Tuple[int, int] = (int(cfg.camera.width), int(cfg.camera.height))
        self.fps = int(cfg.camera.framerate)

    # ------------------------------------------------------------------ util
    def _dated_dir(self) -> Path:
        d = self.base_dir / datetime.now().strftime("%Y-%m-%d")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _open_writer(self, kind: str) -> Optional[cv2.VideoWriter]:
        stamp = datetime.now().strftime("%H%M%S")
        prefix = "cont" if kind == "continuous" else "motion"
        path = self._dated_dir() / f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
        for fourcc in _fourcc_candidates():
            writer = cv2.VideoWriter(str(path), fourcc, self.fps, self.size)
            if writer.isOpened():
                log.info("[%s] recording -> %s", kind, path.name)
                return writer
            writer.release()
        log.error("No usable VideoWriter codec found (tried avc1/H264/mp4v)")
        return None

    def _close_writer(self) -> None:
        if self._writer is not None:
            self._writer.release()
            self._writer = None
            self._writer_kind = None

    # ------------------------------------------------------------ public API
    def set_continuous(self, on: bool) -> None:
        with self._lock:
            self.continuous_on = on
            if not on and self._writer_kind == "continuous":
                self._close_writer()

    def set_motion_recording(self, on: bool) -> None:
        with self._lock:
            self.motion_armed = on
            if not on and self._writer_kind == "motion":
                self._close_writer()

    def notify_motion_start(self) -> None:
        """Called when a motion event begins: open a clip incl. pre-roll."""
        with self._lock:
            if not self.motion_armed:
                return
            hour_ago = time.time() - 3600
            recent = sum(1 for t in self._clips_this_hour if t > hour_ago)
            if recent >= self.max_clips_per_hour:
                log.debug("Clip rate-limit reached; skipping motion clip.")
                return
            self._clips_this_hour.append(time.time())
            if self._writer_kind != "motion":
                self._close_writer()
                self._writer = self._open_writer("motion")
                self._writer_kind = "motion" if self._writer else None
                if self._writer:
                    for _, frm in self._buffer:  # flush pre-roll
                        self._writer.write(frm)
            self._clip_deadline = time.time() + self.post_motion

    def notify_motion_continue(self) -> None:
        with self._lock:
            if self._writer_kind == "motion":
                self._clip_deadline = time.time() + self.post_motion

    def handle_frame(self, frame: np.ndarray, now: float | None = None) -> None:
        """Route each incoming frame to whichever writers are active."""
        now = now or time.time()
        resized = frame if frame.shape[1::-1] == self.size else cv2.resize(frame, self.size)

        with self._lock:
            self._buffer.append((now, resized))

            # close expired motion clip
            if self._writer_kind == "motion" and now > self._clip_deadline:
                self._close_writer()

            # continuous segment rotation
            if self.continuous_on:
                if self._writer_kind != "continuous":
                    if self._writer_kind == "motion":
                        # motion clip takes precedence; skip this tick
                        return
                    self._close_writer()
                    self._writer = self._open_writer("continuous")
                    self._writer_kind = "continuous" if self._writer else None
                    self._seg_started = now
                elif now - self._seg_started >= self.segment_seconds:
                    self._close_writer()
                    self._writer = self._open_writer("continuous")
                    self._writer_kind = "continuous" if self._writer else None
                    self._seg_started = now

            if self._writer is not None:
                self._writer.write(resized)

    def shutdown(self) -> None:
        with self._lock:
            self._close_writer()
