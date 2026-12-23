"""Central orchestration: glues camera, motion, recording, schedules,
alerting, snapshots and storage into one supervised pipeline.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from . import config as config_mod
from .core.camera import CameraManager
from .core.controller import Controller, Mode
from .core.emailer import EmailAlertService
from .core.events import EventLog, yesterday_window
from .core.motion import MotionDetector
from .core.recorder import Recorder
from .core.scheduler import SchedulerThread
from .core.storage_manager import StorageManager
from .core.telegram import TelegramNotifier
from .core.tracker import HumanTracker
from .core.whatsapp import WhatsAppNotifier

log = logging.getLogger("cctv.orchestrator")


def configure_logging(cfg) -> None:
    level = getattr(logging, str(cfg.logging.level).upper(), logging.INFO)
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]

    log_path = config_mod.resolve_project_path(cfg.logging.file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handlers.append(RotatingFileHandler(
        log_path, maxBytes=int(float(cfg.logging.max_mb) * 1048576),
        backupCount=int(cfg.logging.backups), encoding="utf-8"))

    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)


class Orchestrator:
    def __init__(self):
        self.cfg = config_mod.get()
        configure_logging(self.cfg)
        log.info("Starting CCTV orchestrator…")

        self.events = EventLog(config_mod.PROJECT_ROOT / "storage" / "events.db")
        self.camera = CameraManager(self.cfg)
        self.detector = MotionDetector(self.cfg)
        self.tracker = HumanTracker(self.cfg)
        self.recorder = Recorder(self.cfg)
        self.controller = Controller(initial_mode=(
            Mode.ARMED if self.cfg.motion.enabled else Mode.DISARMED))
        self.emailer = EmailAlertService(lambda: self.cfg, event_log=self.events)
        self.whatsapper = WhatsAppNotifier(lambda: self.cfg, event_log=self.events)
        self.telegrapher = TelegramNotifier(lambda: self.cfg, event_log=self.events)
        self.storage_mgr = StorageManager(lambda: self.cfg)
        self.scheduler = SchedulerThread(lambda: self.cfg, self._on_schedule_change)

        self.snapshot_dir = config_mod.resolve_project_path(self.cfg.snapshots.dir)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

        self._pipeline_stop = threading.Event()
        self._pipeline_thread: Optional[threading.Thread] = None
        self._stopped = False
        self._stop_lock = threading.Lock()
        self._next_timed_snap = time.time() + 60
        self._started_at = time.time()

        self.controller.subscribe(self._apply_mode)
        self._register_signals()

    # ---------------------------------------------------------- mode plumbing
    def _apply_mode(self, mode: Mode, force_cont: bool) -> None:
        detecting = mode is not Mode.DISARMED
        self.detector.enabled = detecting and bool(self.cfg.motion.enabled)
        self.recorder.set_motion_recording(
            detecting and bool(self.cfg.recording.motion_record))
        cont_cfg = bool(self.cfg.recording.enabled)
        self.recorder.set_continuous(cont_cfg and (force_cont or mode is Mode.RECORDING))
        if not detecting:
            self.detector.reset()
        self.events.add("mode_change", f"mode={mode.value} continuous={force_cont}")

    def _on_schedule_change(self, actions: dict, _window) -> None:
        self.controller.apply_schedule(actions)

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.camera.start()
        self.emailer.start()
        self.whatsapper.start()
        self.telegrapher.start()
        self.storage_mgr.start()
        self.scheduler.start()
        self._pipeline_thread = threading.Thread(target=self._pipeline_loop,
                                                 daemon=True, name="pipeline")
        self._pipeline_thread.start()
        self.events.add("startup", "service started")
        log.info("Pipeline running (initial mode: %s)", self.controller.effective.value)

    def stop(self) -> None:
        # Idempotent: the signal handler AND main()'s finally-block may both
        # invoke this; only the first call performs teardown.
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
        log.info("Shutting down…")
        self._pipeline_stop.set()
        self.scheduler.stop()
        self.emailer.stop()
        self.whatsapper.stop()
        self.telegrapher.stop()
        self.storage_mgr.stop()
        self.camera.stop()
        self.recorder.shutdown()
        try:
            self.events.add("shutdown", "service stopped")
        except Exception:  # noqa: BLE001 - never fail shutdown on journaling
            pass
        self.events.close()

    def _register_signals(self) -> None:
        def handler(signum, _frame):
            log.info("Received signal %s", signum)
            self.stop()
            raise SystemExit(0)
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, handler)
            except ValueError:
                pass  # not in main thread (embedded contexts)

    # ----------------------------------------------------------- main pipeline
    def _pipeline_loop(self) -> None:
        last_id = 0
        while not self._pipeline_stop.is_set():
            frame, last_id = self.camera.wait_for_new_frame(last_id, timeout=2.0)
            if frame is None:
                continue
            now = time.time()

            was_active = self.detector.currently_active
            detected, pct, rects = self.detector.process(frame)
            event = self.detector.note_detection(detected, pct, rects, now)

            # Human/object tracking: maintain IDs and paint overlays onto the
            # shared frame so live view, snapshots and recordings all show them.
            tracked = self.tracker.process(frame)
            if tracked and self.tracker.draw_boxes:
                self.tracker.annotate(frame)

            if detected and not was_active:
                self.recorder.notify_motion_start()
            elif detected:
                self.recorder.notify_motion_continue()

            if event is not None:
                self._handle_motion_completed(event)

            self.recorder.handle_frame(frame, now)
            self._maybe_take_timed_snapshot(now)
            self.emailer.maybe_send_daily_summary(self._compose_daily_summary)

    # -------------------------------------------------------- motion handling
    def _handle_motion_completed(self, event) -> None:
        duration = (event.ended_at or time.time()) - event.started_at
        snap_rel = self.take_snapshot(reason="motion")
        detail = (f"motion {duration:.1f}s, peak {event.score:.1f}% "
                  f"of frame, {len(event.regions)} region(s)")
        self.events.add("motion", detail, {"score": round(event.score, 2),
                                           "duration_s": round(duration, 1),
                                           "snapshot": snap_rel})
        log.info("Motion event: %s", detail)

        ecfg = self.cfg.email
        if ecfg.enabled:
            snap_bytes = None
            if snap_rel:
                spath = config_mod.PROJECT_ROOT / snap_rel
                if spath.exists():
                    snap_bytes = spath.read_bytes()
            self.emailer.send_alert_async(
                subject=f"[CCTV] Motion detected – {datetime.now():%H:%M:%S}",
                body=("Movement was picked up by your camera.\n\n"
                      f"When:      {datetime.now():%Y-%m-%d %H:%M:%S}\n"
                      f"Duration:  {duration:.1f} s\n"
                      f"Intensity: {event.score:.1f}% of frame changed\n"
                      f"Snapshot:  {'attached' if snap_bytes else 'unavailable'}\n"),
                snapshot_bytes=snap_bytes,
            )

        wcfg = self.cfg.whatsapp
        if wcfg.enabled:
            base_url = str(getattr(self.cfg.stream, "public_base_url", "") or "")
            link_line = f"\nLive view: {base_url}" if base_url else ""
            self.whatsapper.send_alert_async(
                f"🚨 CCTV motion detected ({datetime.now():%H:%M:%S})\n"
                f"Duration ~{duration:.0f}s · intensity {event.score:.1f}%{link_line}"
            )

        tcfg = self.cfg.telegram
        if tcfg.enabled:
            base_url = str(getattr(self.cfg.stream, "public_base_url", "") or "")
            link_line = f"\nLive view: {base_url}" if base_url else ""
            tg_photo = None
            if bool(getattr(tcfg, "send_photo", True)) and snap_rel:
                spath = config_mod.PROJECT_ROOT / snap_rel
                if spath.exists():
                    tg_photo = spath.read_bytes()
            self.telegrapher.send_alert_async(
                f"🚨 CCTV motion detected ({datetime.now():%H:%M:%S})\n"
                f"Duration ~{duration:.0f}s · intensity {event.score:.1f}%{link_line}",
                photo_bytes=tg_photo,
            )

    # -------------------------------------------------------------- snapshots
    def take_snapshot(self, reason: str = "manual") -> Optional[str]:
        """Persist a JPEG snapshot; returns its project-relative path."""
        data = self.camera.snapshot_jpeg(bool(self.cfg.snapshots.timestamp_overlay))
        if data is None:
            return None
        dated = self.snapshot_dir / datetime.now().strftime("%Y-%m-%d")
        dated.mkdir(parents=True, exist_ok=True)
        fname = f"snap_{reason}_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        fpath = dated / fname
        fpath.write_bytes(data)
        rel = str(fpath.relative_to(config_mod.PROJECT_ROOT))
        if reason != "motion":  # motion snaps logged alongside their event
            self.events.add("snapshot", f"{reason}: {rel}")
        log.debug("Snapshot saved: %s", rel)
        return rel

    def _maybe_take_timed_snapshot(self, now: float) -> None:
        mins = int(self.cfg.snapshots.interval_minutes)
        if mins > 0 and now >= self._next_timed_snap:
            self._next_timed_snap = now + mins * 60
            self.take_snapshot(reason="timed")

    # --------------------------------------------------------- daily summary
    def _compose_daily_summary(self) -> tuple[str, str]:
        start, end = yesterday_window()
        counts = self.events.counts_by_type(start)
        motions = self.events.since(start, ["motion"])
        lines = [
            "Daily CCTV activity summary",
            f"Date covered: {datetime.fromtimestamp(start):%Y-%m-%d}",
            "",
            f"Motion events : {counts.get('motion', 0)}",
            f"Snapshots     : {counts.get('snapshot', 0)}",
            f"Emails sent   : {counts.get('email_sent', 0)}",
            f"Mode changes  : {counts.get('mode_change', 0)}",
            "",
        ]
        if motions:
            lines.append("Timeline:")
            for ev in motions[-40:]:
                lines.append(f"  • {ev['ts'][11:]}  {ev['detail']}")
        else:
            lines.append("Quiet day – no motion recorded.")
        subject = f"[CCTV] Daily summary – {datetime.fromtimestamp(start):%Y-%m-%d}"
        return subject, "\n".join(lines)

    # ----------------------------------------------------------------- status
    def status(self) -> dict:
        uptime = int(time.time() - self._started_at)
        sched_windows = [{
            "id": w.sid, "days": w.days,
            "start": f"{w.start_hm[0]:02d}:{w.start_hm[1]:02d}",
            "end": f"{w.end_hm[0]:02d}:{w.end_hm[1]:02d}",
            "active": w.active_at(datetime.now()),
            "actions": w.actions,
        } for w in self.scheduler.windows]
        return {
            "uptime_s": uptime,
            "camera_running": self.camera.running,
            "camera_error": self.camera.error,
            "controller": self.controller.status(),
            "motion_active": self.detector.currently_active,
            "motion_enabled": self.detector.enabled,
            "tracking": self.tracker.status(),
            "recording_continuous": self.recorder.continuous_on,
            "recording_motion": self.recorder.motion_armed,
            "email": self.emailer.status(),
            "whatsapp": self.whatsapper.status(),
            "telegram": self.telegrapher.status(),
            "storage": self.storage_mgr.stats,
            "schedules": sched_windows,
            "recent_events": self.events.recent(25),
        }

    def reload_config(self) -> None:
        """Hot-reload config.yaml and push settings into live components."""
        self.cfg = config_mod.get(reload=True)
        configure_logging(self.cfg)
        self.detector.__init__(self.cfg)
        self.recorder.cfg = self.cfg.recording
        self.recorder.segment_seconds = int(self.cfg.recording.segment_seconds)
        self.recorder.post_motion = float(self.cfg.recording.post_motion_seconds)
        self.recorder.max_clips_per_hour = int(self.cfg.recording.max_clips_per_hour)
        self.scheduler.wake()
        self._apply_mode(self.controller.effective, self.controller.force_continuous)
        self.events.add("config_reload", "configuration hot-reloaded")
        log.info("Configuration reloaded.")
