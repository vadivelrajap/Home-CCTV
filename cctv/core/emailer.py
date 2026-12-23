"""SMTP alerting with rate limiting and attachment support.

Runs deliveries on a background queue so SMTP latency never stalls the
pipeline. Supports TLS, snapshot/clip attachments, per-period throttling and
a daily activity digest.
"""

from __future__ import annotations

import logging
import mimetypes
import queue
import smtplib
import ssl
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import List, Optional

log = logging.getLogger(__name__)


class EmailAlertService(threading.Thread):
    def __init__(self, cfg_getter, event_log=None):
        super().__init__(daemon=True, name="email-alerts")
        self._cfg_getter = cfg_getter
        self.event_log = event_log
        self._queue: "queue.Queue[dict]" = queue.Queue(maxsize=64)
        self._stop_evt = threading.Event()
        self._last_sent = 0.0
        self.sent_count = 0
        self.failed_count = 0
        self.last_error: Optional[str] = None
        self._summary_marker_date: Optional[str] = None

    # ------------------------------------------------------------ public API
    def send_alert_async(self, subject: str, body: str,
                         snapshot_bytes: Optional[bytes] = None,
                         clip_path: Optional[Path] = None,
                         bypass_rate_limit: bool = False) -> bool:
        payload = {
            "subject": subject, "body": body,
            "snapshot": snapshot_bytes, "clip": clip_path,
            "bypass": bypass_rate_limit,
        }
        try:
            self._queue.put_nowait(payload)
            return True
        except queue.Full:
            log.warning("Email queue full – dropping alert '%s'", subject)
            return False

    def maybe_send_daily_summary(self, stats_provider) -> None:
        """Call frequently; fires once per day at the configured HH:MM."""
        ecfg = self._cfg_getter().email
        target = str(ecfg.daily_summary_time or "").strip()
        if not ecfg.enabled or not target:
            return
        try:
            hh, mm = map(int, target.split(":"))
        except ValueError:
            log.error("Invalid email.daily_summary_time: %r", target)
            return
        now = datetime.now()
        marker = now.strftime("%Y-%m-%d")
        if (hh, mm) <= (now.hour, now.minute) and self._summary_marker_date != marker:
            self._summary_marker_date = marker
            subject, body = stats_provider()
            self.send_alert_async(subject, body, bypass_rate_limit=True)

    def stop(self) -> None:
        self._stop_evt.set()
        self._queue.put({"shutdown": True})

    # --------------------------------------------------------------- worker
    def run(self) -> None:
        while not self._stop_evt.is_set():
            try:
                msg = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if msg.get("shutdown"):
                break
            self._deliver(msg)

    def _rate_limited(self, bypass: bool) -> bool:
        if bypass:
            return False
        ecfg = self._cfg_getter().email
        gap = float(ecfg.min_interval_minutes) * 60.0
        return (time.time() - self._last_sent) < gap

    def _build_message(self, ecfg, subject: str, body: str,
                       snapshot: Optional[bytes], clip: Optional[Path]) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = ecfg.sender or ecfg.username
        msg["To"] = ", ".join(ecfg.recipients)
        msg.set_content(body)

        if snapshot and ecfg.attach_snapshot:
            msg.add_attachment(snapshot, maintype="image", subtype="jpeg",
                               filename=f"snapshot_{datetime.now():%Y%m%d_%H%M%S}.jpg")
        if clip and ecfg.attach_clip and clip.exists():
            size_mb = clip.stat().st_size / 1e6
            if size_mb <= 20:  # stay safely under common 25 MB mail caps
                ctype, _ = mimetypes.guess_type(str(clip))
                maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
                msg.add_attachment(clip.read_bytes(), maintype=maintype,
                                   subtype=subtype, filename=clip.name)
            else:
                log.info("Clip %.1fMB too large to attach; skipped.", size_mb)
        return msg

    def _deliver(self, payload: dict) -> None:
        ecfg = self._cfg_getter().email
        if not ecfg.enabled:
            return
        if not ecfg.recipients or not ecfg.smtp_server:
            log.warning("Email enabled but smtp_server/recipients unset.")
            return
        if self._rate_limited(bool(payload.get("bypass"))):
            log.info("Alert suppressed by rate limit: %s", payload["subject"])
            return

        try:
            message = self._build_message(ecfg, payload["subject"], payload["body"],
                                          payload.get("snapshot"), payload.get("clip"))
            self._smtp_send(ecfg, message)
            self._last_sent = time.time()
            self.sent_count += 1
            self.last_error = None
            log.info("Email sent: %s -> %s", payload["subject"], ecfg.recipients)
            if self.event_log:
                self.event_log.add("email_sent", payload["subject"])
        except Exception as exc:  # noqa: BLE001
            friendly = self._friendly_error(exc)
            self.failed_count += 1
            self.last_error = friendly
            log.error("Failed to send email '%s': %s", payload["subject"], friendly)
            if self.event_log:
                self.event_log.add("email_failed", f"{payload['subject']} :: {friendly}")

    # ------------------------------------------------------- transport helpers
    @staticmethod
    def _smtp_send(ecfg, message: EmailMessage) -> None:
        """Deliver via implicit SSL (:465) or STARTTLS (:587/other)."""
        ctx = ssl.create_default_context()
        server, port = ecfg.smtp_server, int(ecfg.smtp_port)
        if port == 465:
            with smtplib.SMTP_SSL(server, port, timeout=20, context=ctx) as smtp:
                if ecfg.username:
                    smtp.login(ecfg.username, ecfg.password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(server, port, timeout=20) as smtp:
                smtp.ehlo()
                if ecfg.use_tls:
                    smtp.starttls(context=ctx)
                    smtp.ehlo()
                if ecfg.username:
                    smtp.login(ecfg.username, ecfg.password)
                smtp.send_message(message)

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        """Translate low-level exceptions into actionable guidance."""
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            return ("Authentication failed (535). Check username/password — for "
                    "Gmail you must use a 16-char App Password, not your normal "
                    "password, and 2-Step Verification must be ON.")
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            return "Recipient refused by server — check email.recipients addresses."
        if isinstance(exc, smtplib.SMTPSenderRefused):
            return "Sender refused — set email.sender to a valid From address."
        if isinstance(exc, smtplib.SMTPConnectError):
            return "Could not connect to SMTP server — check smtp_server/port."
        if isinstance(exc, (ConnectionRefusedError, TimeoutError)):
            return ("Connection failed/refused — check smtp_server, smtp_port and "
                    "that the Pi has internet access.")
        if isinstance(exc, OSError) and getattr(exc, "errno", None) in (101, 113):
            return ("Network unreachable — the Pi appears to be offline or DNS/"
                    "routing is blocked.")
        text = str(exc).strip()
        lower = text.lower()
        if "authentication" in lower or "username and password not accepted" in lower:
            return ("Authentication rejected — for Gmail use an App Password "
                    "(myaccount.google.com/apppasswords), not your normal password.")
        if "ssl" in lower or "wrong version number" in lower or "certificate" in lower:
            return ("TLS/SSL problem — try smtp_port 587 with use_tls: true "
                    "(STARTTLS) or 465 (implicit SSL).")
        return text or repr(exc)

    # -------------------------------------------------------------- utilities
    def send_test_email(self) -> tuple[bool, str]:
        ecfg = self._cfg_getter().email
        if not ecfg.enabled:
            return False, "Email is disabled in config."
        ok = self.send_alert_async(
            "[CCTV] Test alert",
            "This is a test message from your Raspberry Pi CCTV system.\n"
            f"Sent at {datetime.now():%Y-%m-%d %H:%M:%S}",
            bypass_rate_limit=True,
        )
        return (True, "Queued.") if ok else (False, "Queue full.")

    def check_connection(self) -> tuple[bool, str]:
        """Synchronously probe TCP-connect + STARTTLS + AUTH (nothing is sent).

        Used by the dashboard 'Check connection' button to pinpoint problems.
        """
        ecfg = self._cfg_getter().email
        if not ecfg.smtp_server:
            return False, "Set email.smtp_server first."
        try:
            ctx = ssl.create_default_context()
            server, port = ecfg.smtp_server, int(ecfg.smtp_port)
            if port == 465:
                with smtplib.SMTP_SSL(server, port, timeout=8, context=ctx) as smtp:
                    if ecfg.username:
                        smtp.login(ecfg.username, ecfg.password)
            else:
                with smtplib.SMTP(server, port, timeout=8) as smtp:
                    smtp.ehlo()
                    if ecfg.use_tls:
                        smtp.starttls(context=ctx)
                        smtp.ehlo()
                    if ecfg.username:
                        smtp.login(ecfg.username, ecfg.password)
            who = ecfg.username or ecfg.smtp_server
            return True, f"Connected & authenticated to {ecfg.smtp_server}:{port} as {who}."
        except Exception as exc:  # noqa: BLE001
            return False, self._friendly_error(exc)

    def status(self) -> dict:
        ecfg = self._cfg_getter().email
        return {
            "enabled": bool(ecfg.enabled),
            "configured": bool(ecfg.smtp_server and ecfg.recipients),
            "server": f"{ecfg.smtp_server}:{ecfg.smtp_port}" if ecfg.smtp_server else "",
            "recipients": len(ecfg.recipients or []),
            "sent": self.sent_count,
            "failed": self.failed_count,
            "last_error": self.last_error,
            "queued": self._queue.qsize(),
        }
