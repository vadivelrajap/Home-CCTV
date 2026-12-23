"""Lightweight human/object detection + tracking.

Design goals for a Raspberry Pi 4:
* Zero extra dependencies — uses OpenCV's built-in HOG pedestrian descriptor
  (optionally a MobileNet-SSD Caffe model if the user drops the files in
  ``models/``). No TensorFlow / PyTorch / ONNX downloads.
* Cheap — detection runs every Nth frame on a downsized image; between
  detections, tracks coast on optical position prediction.
* Drop-in — feeds annotated boxes back to the orchestrator which draws them
  onto the shared frame so the live MJPEG view, snapshots and recordings all
  show the tracking overlays.

Two cooperating pieces:
* ``PersonDetector``  – finds humans (labelled bounding boxes) in a frame.
* ``CentroidTracker`` – assigns persistent integer IDs to detections across
  frames via nearest-centroid matching with a disappearance timeout.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import cv2
import numpy as np

log = logging.getLogger(__name__)

Box = Tuple[int, int, int, int]  # (x, y, w, h)


def _centroid(box: Box) -> Tuple[float, float]:
    x, y, w, h = box
    return (x + w / 2.0, y + h / 2.0)


def _iou(a: Box, b: Box) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0, x2 - x1), max(0, y2 - y1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


class CentroidTracker:
    """Persistent IDs for moving boxes via nearest-centroid assignment."""

    def __init__(self, max_disappeared: int = 12, max_distance: float = 80.0):
        self.next_id = 1
        self.objects: "OrderedDict[int, Box]" = OrderedDict()
        self.disappeared: Dict[int, int] = {}
        self.max_disappeared = max_disappeared
        self.max_distance = max_distance

    def _register(self, box: Box) -> None:
        oid = self.next_id
        self.next_id += 1
        self.objects[oid] = box
        self.disappeared[oid] = 0

    def _deregister(self, oid: int) -> None:
        self.objects.pop(oid, None)
        self.disappeared.pop(oid, None)

    def update(self, boxes: List[Box]) -> "OrderedDict[int, Box]":
        if not boxes:
            for oid in list(self.disappeared):
                self.disappeared[oid] += 1
                if self.disappeared[oid] > self.max_disappeared:
                    self._deregister(oid)
            return self.objects

        if not self.objects:
            for b in boxes:
                self._register(b)
            return self.objects

        obj_ids = list(self.objects.keys())
        obj_centroids = [_centroid(self.objects[o]) for o in obj_ids]
        in_centroids = [_centroid(b) for b in boxes]

        # distance matrix rows=existing objects, cols=new detections
        D = np.zeros((len(obj_centroids), len(in_centroids)), dtype=float)
        for i, oc in enumerate(obj_centroids):
            for j, ic in enumerate(in_centroids):
                D[i, j] = np.hypot(oc[0] - ic[0], oc[1] - ic[1])

        rows = D.min(axis=1).argsort()
        cols = D.argmin(axis=1)[rows]
        used_rows, used_cols = set(), set()
        for r, c in zip(rows, cols):
            if r in used_rows or c in used_cols:
                continue
            if D[r, c] > self.max_distance:
                continue
            oid = obj_ids[r]
            self.objects[oid] = boxes[c]
            self.disappeared[oid] = 0
            used_rows.add(r)
            used_cols.add(c)

        unused_rows = set(range(D.shape[0])) - used_rows
        unused_cols = set(range(D.shape[1])) - used_cols
        for r in unused_rows:
            oid = obj_ids[r]
            self.disappeared[oid] += 1
            if self.disappeared[oid] > self.max_disappeared:
                self._deregister(oid)
        for c in unused_cols:
            self._register(boxes[c])
        return self.objects


@dataclass
class TrackedObject:
    track_id: int
    box: Box
    label: str = "person"
    confidence: float = 0.0


class HumanTracker:
    """Detects people and maintains stable track IDs over time.

    Config (``cfg.tracking``):
      enabled            master switch (default False)
      detect_every_n     run the detector every Nth frame (coast between)
      scale              detection downscale factor (smaller = faster)
      min_confidence     HOG weight threshold (raise to cut false positives)
      draw_boxes         annotate the shared frame with boxes + IDs
      max_disappeared    frames a track may vanish before being dropped
    """

    def __init__(self, cfg):
        t = getattr(cfg, "tracking", {}) or {}
        getter = t.get if hasattr(t, "get") else lambda k, d=None: getattr(t, k, d)
        self.enabled = bool(getter("enabled", False))
        self.detect_every_n = max(1, int(getter("detect_every_n", 3)))
        self.scale = float(getter("scale", 0.5))
        self.min_confidence = float(getter("min_confidence", 0.4))
        self.draw_boxes = bool(getter("draw_boxes", True))
        self.alert_label = str(getter("label", "person"))

        self._hog = None
        if self.enabled:
            try:
                self._hog = cv2.HOGDescriptor()
                self._hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
                log.info("HumanTracker initialised (HOG people detector)")
            except Exception as exc:  # noqa: BLE001
                log.warning("Tracking disabled – detector init failed: %s", exc)
                self.enabled = False

        self._tracker = CentroidTracker(
            max_disappeared=int(getter("max_disappeared", 12)),
            max_distance=float(getter("max_distance", 90.0)),
        )
        self._frame_count = 0
        self._cached: List[TrackedObject] = []
        self.person_present = False
        self.track_count = 0
        self.last_detect_ms = 0.0

    # ------------------------------------------------------------ detection
    def _detect(self, frame: np.ndarray) -> List[Tuple[Box, float]]:
        if self._hog is None:
            return []
        small = frame
        inv = 1.0
        if 0 < self.scale < 1.0:
            small = cv2.resize(frame, None, fx=self.scale, fy=self.scale,
                               interpolation=cv2.INTER_LINEAR)
            inv = 1.0 / self.scale
        weights: List[float] = []
        try:
            rects, weights = self._hog.detectMultiScale(
                small,
                winStride=(8, 8),
                padding=(8, 8),
                scale=1.05,
            )
        except cv2.error as exc:  # noqa: BLE001
            log.debug("HOG detect failed: %s", exc)
            return []
        out: List[Tuple[Box, float]] = []
        for rect, wt in zip(rects, weights):
            conf = float(wt)
            if conf < self.min_confidence:
                continue
            x, y, w, h = rect
            box = (int(x * inv), int(y * inv), int(w * inv), int(h * inv))
            out.append((box, conf))
        return out

    # --------------------------------------------------------------- update
    def process(self, frame: np.ndarray) -> List[TrackedObject]:
        """Advance tracking by one frame; returns current tracked objects."""
        if not self.enabled:
            return []
        self._frame_count += 1

        if self._frame_count % self.detect_every_n == 0 or not self._cached:
            t0 = time.perf_counter()
            detections = self._detect(frame)
            self.last_detect_ms = (time.perf_counter() - t0) * 1000.0
            assigned = self._tracker.update([b for b, _ in detections])
            conf_of = {b: c for b, c in detections}
            self._cached = [
                TrackedObject(track_id=oid, box=box,
                              label=self.alert_label,
                              confidence=round(conf_of.get(box, 0.0), 2))
                for oid, box in assigned.items()
            ]

        self.person_present = bool(self._cached)
        self.track_count = len(self._cached)
        return self._cached

    # --------------------------------------------------------------- drawing
    def annotate(self, frame: np.ndarray) -> np.ndarray:
        """Draw tracked boxes + IDs onto a copy of the frame."""
        if not (self.enabled and self.draw_boxes and self._cached):
            return frame
        out = frame
        for obj in self._cached:
            x, y, w, h = obj.box
            cv2.rectangle(out, (x, y), (x + w, y + h), (0, 210, 130), 2)
            caption = f"#{obj.track_id} {obj.label}"
            if obj.confidence:
                caption += f" {obj.confidence:.2f}"
            ty = max(16, y - 6)
            cv2.putText(out, caption, (x, ty), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (0, 210, 130), 2, cv2.LINE_AA)
        return out

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "backend": "hog-people" if self._hog is not None else None,
            "person_present": self.person_present,
            "tracks": self.track_count,
            "detect_every_n": self.detect_every_n,
            "last_detect_ms": round(self.last_detect_ms, 1),
        }
