"""WhatsApp alerting via the CallMeBot gateway (plain HTTPS GET).

Why CallMeBot: it needs no Meta/Facebook Business account, no SDK and no
extra packages — a single authorised GET delivers a text message to your own
number. Ideal for a dependency-light Raspberry Pi appliance.

Setup (one time, ~2 minutes):
  1. Save the CallMeBot contact  +34 644 51 95 23  in your phone.
  2. In WhatsApp, send it exactly:   I allow callmebot to send me messages
  3. You instantly receive a personal APIKEY (digits) in reply.
  4. Put your international-format number + that key into config.yaml ->
     whatsapp.phone_number / whatsapp.apikey, set enabled: true, reload.

Notes / limitations:
  * TEXT ONLY — CallMeBot's free tier cannot forward the snapshot image.
    The alert text therefore includes a link to view the live feed instead.
  * Rate limited (whatsapp.min_interval_minutes) so a busy scene can't spam.
  * Delivery runs on a tiny background queue so HTTPS latency never stalls
    the capture pipeline.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

log = logging.getLogger(__name__)

_GATEWAY = "https://api.callmebot.com/whatsapp.php"
_TIMEOUT = 12  # seconds


class WhatsAppNotifier(threading.Thread):
    def __init__(self, cfg_getter, event_log=None):
        super().__init__(daemon=True, name="whatsapp-alerts")
        self._cfg_getter = cfg_getter
        self.event_log = event_log
        self._queue: "queue.Queue[dict]" = queue.Queue(maxsize=64)
        self._stop_evt = threading.Event()
        self._last_sent = 0.0
        self.sent_count = 0
        self.failed_count = 0
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------ public API
    def send_alert_async(self, text: str, bypass_rate_limit: bool = False) -> bool:
        try:
            self._queue.put_nowait({"text": text, "bypass": bypass_rate_limit})
            return True
        except queue.Full:
            log.warning("WhatsApp queue full – dropping alert.")
            return False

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
        gap = float(self._cfg_getter().whatsapp.min_interval_minutes) * 60.0
        return (time.time() - self._last_sent) < gap

    def _deliver(self, payload: dict) -> None:
        wcfg = self._cfg_getter().whatsapp
        if not wcfg.enabled:
            return
        if not wcfg.phone_number or not wcfg.apikey:
            log.warning("WhatsApp enabled but phone_number/apikey unset.")
            return
        if self._rate_limited(bool(payload.get("bypass"))):
            log.info("WhatsApp alert suppressed by rate limit.")
            return
        try:
            self._send(wcfg, payload["text"])
            self._last_sent = time.time()
            self.sent_count += 1
            self.last_error = None
            log.info("WhatsApp message sent to %s", wcfg.phone_number)
            if self.event_log:
                self.event_log.add("whatsapp_sent", payload["text"].splitlines()[0][:80])
        except Exception as exc:  # noqa: BLE001
            friendly = self._friendly_error(exc)
            self.failed_count += 1
            self.last_error = friendly
            log.error("WhatsApp send failed: %s", friendly)
            if self.event_log:
                self.event_log.add("whatsapp_failed", friendly)

    # ------------------------------------------------------ transport/helper
    @staticmethod
    def _send(wcfg, text: str) -> None:
        qs = urllib.parse.urlencode({
            "phone": str(wcfg.phone_number),
            "text": text,
            "apikey": str(wcfg.apikey),
        })
        req = urllib.request.Request(f"{_GATEWAY}?{qs}",
                                     headers={"User-Agent": "cctv-alert"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            if resp.status != 200 or "ERROR" in body.upper():
                raise RuntimeError(f"gateway replied {resp.status}: {body.strip()[:140]}")

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc).strip()
        lower = text.lower()
        if "timed out" in lower or isinstance(exc, TimeoutError):
            return "Timed out reaching CallMeBot — check the Pi's internet/DNS."
        if isinstance(exc, OSError) and getattr(exc, "errno", None) in (101, 113):
            return "Network unreachable — the Pi appears to be offline."
        if "invalid apikey" in lower or "wrong apikey" in lower:
            return ("API key rejected — re-copy the digits CallMeBot messaged you "
                    "into whatsapp.apikey.")
        if "not allowed" in lower or "activate" in lower:
            return ("Number not activated — WhatsApp 'I allow callmebot to send me "
                    "messages' to +34 644 51 95 23 first.")
        return text or repr(exc)

    # -------------------------------------------------------------- utilities
    def send_test(self) -> tuple[bool, str]:
        wcfg = self._cfg_getter().whatsapp
        if not wcfg.enabled:
            return False, "WhatsApp is disabled in config."
        ok = self.send_alert_async(
            "✅ CCTV test alert — your Raspberry Pi can reach WhatsApp. "
            f"({datetime.now():%Y-%m-%d %H:%M:%S})",
            bypass_rate_limit=True,
        )
        return (True, "Queued.") if ok else (False, "Queue full.")

    def check_setup(self) -> tuple[bool, str]:
        """Validate presence of credentials (cannot ping the gateway without
        spending a real message, so this is a config sanity-probe)."""
        wcfg = self._cfg_getter().whatsapp
        if not wcfg.enabled:
            return False, "WhatsApp is disabled in config."
        if not wcfg.phone_number:
            return False, "Set whatsapp.phone_number (international format)."
        if not wcfg.apikey:
            return False, "Set whatsapp.apikey (from the CallMeBot activation reply)."
        return True, (f"Configured for {wcfg.phone_number}. Press 'Send test' to "
                      "confirm delivery.")

    def status(self) -> dict:
        wcfg = self._cfg_getter().whatsapp
        return {
            "enabled": bool(wcfg.enabled),
            "configured": bool(wcfg.phone_number and wcfg.apikey),
            "phone": str(wcfg.phone_number)[-4:].rjust(len(str(wcfg.phone_number)), "*")
                     if wcfg.phone_number else "",
            "sent": self.sent_count,
            "failed": self.failed_count,
            "last_error": self.last_error,
            "queued": self._queue.qsize(),
        }
