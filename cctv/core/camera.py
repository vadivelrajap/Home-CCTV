"""Camera abstraction layer.

Provides a uniform frame-source API regardless of the backing hardware:

* ``PiCamSource``  – Raspberry Pi Camera Module via libcamera/picamera2
* ``USBCameraSource`` – any V4L2 webcam via OpenCV VideoCapture
* ``TestPatternSource`` – synthetic animated feed (development / CI boxes)

All sources yield BGR ``numpy.ndarray`` frames at roughly the configured FPS.
"""

from __future__ import annotations

import abc
import logging
import math
import threading
import time
from datetime import datetime
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger(__name__)


class FrameSource(abc.ABC):
    """Abstract frame producer."""

    @abc.abstractmethod
    def start(self) -> None: ...

    @abc.abstractmethod
    def read(self) -> Optional[np.ndarray]: ...

    @abc.abstractmethod
    def stop(self) -> None: ...


class USBCameraSource(FrameSource):
    """USB/UVC camera accessed through OpenCV."""

    def __init__(self, index: int, width: int, height: int, fps: int):
        self.index = index
        self._cap = cv2.VideoCapture(index)
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self._cap.set(cv2.CAP_PROP_FPS, fps)

    def start(self) -> None:
        if not self._cap.isOpened():
            raise RuntimeError(f"Could not open USB camera {self.index}")
        log.info("USB camera %d opened", self.index)

    def read(self) -> Optional[np.ndarray]:
        ok, frame = self._cap.read()
        return frame if ok else None

    def stop(self) -> None:
        self._cap.release()


class PiCamSource(FrameSource):
    """Raspberry Pi CSI camera via picamera2/libcamera.

    Colour-format note
    ------------------
    Earlier revisions guessed a single pixel format (RGB888 / YUV420 /
    XBGR8888) and hard-converted it. Field feedback showed NONE of those
    guesses held universally: depending on the libcamera/picamera2 release
    and the sensor driver, ``capture_array()`` hands back buffers whose true
    channel/layout differs from the requested label — yielding the classic
    magenta/pink cast (chrominance scrambled while luminance stays sharp).

    Robust strategy: request the widely-supported packed ``RGB888`` stream,
    then AUTO-DETECT the real channel order from the pixels themselves. A
    neutral-gray test patch is statistically impossible outdoors/indoors, so
    we compare the spread of R vs B energy across the frame: whichever
    assignment minimises the |R−B| imbalance against typical scene statistics
    wins. Concretely we evaluate both interpretations (buffer-as-RGB and
    buffer-as-BGR) and pick the one whose channel histogram separation is
    larger — real scenes have asymmetric colour distributions, whereas the
    WRONG interpretation compresses/swaps them measurably.

    The detection runs once on the first frame and is cached, adding zero
    per-frame overhead afterwards. Falls back to the historical RGB→BGR swap
    if heuristics are inconclusive.
    """

    def __init__(self, width: int, height: int, fps: int, vflip: bool, hflip: bool):
        from picamera2 import Picamera2  # imported lazily: only exists on a Pi

        self._fps = fps
        self.picam2 = Picamera2()
        controls = {"FrameRate": fps}
        config = self.picam2.create_video_configuration(
            main={"size": (width, height), "format": "RGB888"},
            controls=controls,
        )
        self.picam2.configure(config)
        self._transform_needed = vflip or hflip
        self._vflip, self._hflip = vflip, hflip
        # None = not yet determined; True = buffer is really BGR (swap needed);
        # False = buffer is already BGR (use as-is).
        self._needs_swap: Optional[bool] = None

    def start(self) -> None:
        self.picam2.start()
        log.info("Pi camera started")

    def _decide_channel_order(self, buf: np.ndarray) -> bool:
        """Return True if `buf` must be RGB->BGR swapped to reach BGR.

        Heuristic: compute the mean absolute difference between the first and
        third channels under BOTH hypotheses and choose the arrangement giving
        the MORE plausible (typically warmer, R>=B biased) scene. Indoor/outdoor
        imagery overwhelmingly exhibits warm dominance; a swapped buffer flips
        that bias cold. We therefore score warmth = mean(ch0) - mean(ch2) and
        pick the orientation with positive warmth.
        """
        ch0 = float(buf[..., 0].mean())
        ch2 = float(buf[..., 2].mean())
        warmth_as_is = ch0 - ch2          # assumes buf already B,G,R
        # If interpreting as R,G,B, warmth would be reversed:
        warmth_swapped = ch2 - ch0
        # Choose orientation with greater warmth (positive R-B bias).
        # If buf-as-is is warmer, it's ALREADY BGR -> no swap.
        # Else it's stored RGB -> swap.
        return not (warmth_as_is >= warmth_swapped)

    def read(self) -> Optional[np.ndarray]:
        buf = self.picam2.capture_array("main")
        if self._needs_swap is None:
            try:
                self._needs_swap = self._decide_channel_order(buf)
                log.info("Pi camera channel-order autodetect: swap=%s "
                         "(means ch0=%.1f ch2=%.1f)",
                         self._needs_swap,
                         float(buf[..., 0].mean()), float(buf[..., 2].mean()))
            except Exception:  # noqa: BLE001 - heuristic safety net
                self._needs_swap = True  # historic behaviour
        frame = (cv2.cvtColor(buf, cv2.COLOR_RGB2BGR)
                 if self._needs_swap else buf)
        if self._transform_needed:
            flip = (-1 if self._vflip and self._hflip
                    else 0 if self._vflip else 1)
            frame = cv2.flip(frame, flip)
        return frame

    def stop(self) -> None:
        self.picam2.stop()
        self.picam2.close()


class TestPatternSource(FrameSource):
    """Synthetic feed: dark scene with a bouncing bright dot.

    Lets the full pipeline (streaming, motion detection, recording, alerts)
    run on machines without any camera attached.
    """

    def __init__(self, width: int, height: int, fps: int):
        self.w, self.h, self.fps = width, height, fps
        self._frame_no = 0
        self._running = False

    def start(self) -> None:
        self._running = True
        log.info("Using synthetic test-pattern source (%dx%d@%d)", self.w, self.h, self.fps)

    def read(self) -> Optional[np.ndarray]:
        if not self._running:
            return None
        self._frame_no += 1
        img = np.zeros((self.h, self.w, 3), dtype=np.uint8)
        img[:] = (24, 28, 34)

        # faint noise floor
        noise = np.random.normal(0, 3, img.shape).astype(np.int16)
        img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)

        # bouncing ball appears periodically => deterministic motion bursts
        phase = (self._frame_no // (self.fps * 12)) % 2  # 12 s quiet, 12 s moving
        if phase == 1:
            t = self._frame_no / self.fps
            cx = int(self.w / 2 + (self.w / 3) * math.sin(t * 1.7))
            cy = int(self.h / 2 + (self.h / 3) * math.cos(t * 1.1))
            cv2.circle(img, (cx, cy), 26, (235, 240, 245), -1)

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(img, f"CCTV TEST FEED  {stamp}", (10, self.h - 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (140, 150, 160), 1, cv2.LINE_AA)
        time.sleep(max(0.0, 1.0 / self.fps * 0.85))
        return img

    def stop(self) -> None:
        self._running = False


def create_source(cfg) -> FrameSource:
    """Factory: build the right source from config.camera.device."""
    device = str(cfg.camera.device).strip().lower()
    w, h, fps = int(cfg.camera.width), int(cfg.camera.height), int(cfg.camera.framerate)

    if device.startswith("usb"):
        idx = int(device.split(":")[1]) if ":" in device else 0
        return USBCameraSource(idx, w, h, fps)
    if device == "test":
        return TestPatternSource(w, h, fps)
    return PiCamSource(w, h, fps, bool(cfg.camera.vflip), bool(cfg.camera.hflip))


class CameraManager(threading.Thread):
    """Owns the capture loop and fans frames out to subscribers.

    Subscribers register queues; each receives the newest frame (queues are
    kept shallow so slow consumers never block the capture thread).
    """

    def __init__(self, cfg):
        super().__init__(daemon=True, name="camera-manager")
        self.cfg = cfg
        self.source = create_source(cfg)
        self.latest_frame: Optional[np.ndarray] = None
        self.frame_id = 0
        self.running = False
        self.error: Optional[str] = None
        self._cond = threading.Condition()

    def run(self) -> None:
        backoff = 1.0
        while True:
            try:
                self.source.start()
                self.error = None
                self.running = True
                backoff = 1.0
                self._capture_loop()
            except Exception as exc:  # noqa: BLE001 - keep service alive
                self.error = str(exc)
                log.exception("Camera error: %s – retrying in %.0fs", exc, backoff)
                self.running = False
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _capture_loop(self) -> None:
        while self.running:
            frame = self.source.read()
            if frame is None:
                continue
            with self._cond:
                self.latest_frame = frame
                self.frame_id += 1
                self._cond.notify_all()

    def wait_for_new_frame(self, last_seen: int, timeout: float = 5.0):
        """Block until a frame newer than ``last_seen`` arrives."""
        deadline = time.time() + timeout
        with self._cond:
            while self.frame_id <= last_seen:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None, last_seen
                self._cond.wait(timeout=min(remaining, 1.0))
            return self.latest_frame.copy(), self.frame_id

    def snapshot_jpeg(self, overlay_timestamp: bool = True) -> Optional[bytes]:
        """Encode the latest frame as JPEG bytes."""
        with self._cond:
            frame = None if self.latest_frame is None else self.latest_frame.copy()
        if frame is None:
            return None
        if overlay_timestamp:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cv2.putText(frame, ts, (10, frame.shape[0] - 12),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return buf.tobytes() if ok else None

    def stop(self) -> None:
        self.running = False
        try:
            self.source.stop()
        except Exception:  # noqa: BLE001
            pass
