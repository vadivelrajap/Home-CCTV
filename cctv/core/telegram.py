"""Telegram alerting via the official Bot API (plain HTTPS POST).

Why Telegram: unlike ad-hoc gateways, the Bot API is operated by Telegram
itself — instant, dependable delivery, and crucially it supports PHOTOS, so
each motion alert can carry the actual snapshot image. Zero extra packages:
we speak multipart/form-data over the standard library only.

MULTIPLE RECIPIENTS: configure ``telegram.chat_ids`` as a LIST of numeric
IDs and every alert is fanned out to all of them (family members, a group,
etc.). Legacy single ``telegram.chat_id`` still works and is merged in.

Setup (one time, ~2 minutes):
  1. In Telegram, open a chat with  @BotFather  and send:  /newbot
  2. Follow the prompts; BotFather hands you a BOT TOKEN like
     110201543:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw
  3. EACH person who wants alerts must open the bot and tap Start (bots
     cannot initiate DMs). For a GROUP, add the bot to the group instead —
     one group chat_id reaches everyone in it.
  4. Collect the CHAT IDs: open  https://api.telegram.org/bot<TOKEN>/getUpdates
     and read each  "chat":{"id": ... }  (groups are negative numbers), or use
     the dashboard's "Detect chat ID" button.
  5. List them under  telegram.chat_ids  in config.yaml, set enabled: true,
     reload config, press "Send test".

Notes:
  * Photo captions are capped at 1024 chars by Telegram; our alert text is
    comfortably shorter.
  * Rate limited (telegram.min_interval_minutes) so a busy scene can't spam.
  * Delivery runs on a tiny background queue so HTTPS latency never stalls
    the capture pipeline. Recipients are contacted sequentially; one bad ID
    never blocks the others.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from typing import List, Optional

log = logging.getLogger(__name__)

_API = "https://api.telegram.org"
_TIMEOUT = 15  # seconds


class TelegramNotifier(threading.Thread):
    def __init__(self, cfg_getter, event_log=None):
        super().__init__(daemon=True, name="telegram-alerts")
        self._cfg_getter = cfg_getter
        self.event_log = event_log
        self._queue: "queue.Queue[dict]" = queue.Queue(maxsize=64)
        self._stop_evt = threading.Event()
        self._last_sent = 0.0
        self.sent_count = 0
        self.failed_count = 0
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------ public API
    def send_alert_async(self, text: str, photo_bytes: Optional[bytes] = None,
                         bypass_rate_limit: bool = False) -> bool:
        try:
            self._queue.put_nowait({
                "text": text, "photo": photo_bytes, "bypass": bypass_rate_limit})
            return True
        except queue.Full:
            log.warning("Telegram queue full – dropping alert.")
            return False

    def stop(self) -> None:
        self._stop_evt.set()
        self._queue.put({"shutdown": True})

    # ----------------------------------------------------------- recipients
    def _recipient_ids(self) -> List[str]:
        """Merge chat_ids[] + legacy chat_id into a de-duplicated list."""
        tc = self._cfg_getter().telegram
        ids: List[str] = []
        raw_list = getattr(tc, "chat_ids", None) or []
        if isinstance(raw_list, (str, int)):  # tolerate a lone scalar
            raw_list = [raw_list]
        for item in raw_list:
            s = str(item).strip()
            if s and s not in ids:
                ids.append(s)
        single = str(getattr(tc, "chat_id", "") or "").strip()
        if single and single not in ids:
            ids.append(single)
        return ids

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
        gap = float(self._cfg_getter().telegram.min_interval_minutes) * 60.0
        return (time.time() - self._last_sent) < gap

    def _deliver(self, payload: dict) -> None:
        tc = self._cfg_getter().telegram
        if not tc.enabled:
            return
        if not tc.bot_token:
            log.warning("Telegram enabled but bot_token unset.")
            return
        recipients = self._recipient_ids()
        if not recipients:
            log.warning("Telegram enabled but no chat_ids/chat_id configured.")
            return
        if self._rate_limited(bool(payload.get("bypass"))):
            log.info("Telegram alert suppressed by rate limit.")
            return

        delivered, failures = 0, 0
        first_err: Optional[str] = None
        for cid in recipients:
            try:
                self._send_one(str(tc.bot_token), cid, payload["text"],
                               payload.get("photo"))
                delivered += 1
                log.info("Telegram message sent to chat %s", cid)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                friendly = self._friendly_error(exc)
                if first_err is None:
                    first_err = friendly
                log.error("Telegram send to %s failed: %s", cid, friendly)

        if delivered:
            self._last_sent = time.time()
            self.sent_count += delivered
            self.last_error = None
            if self.event_log:
                self.event_log.add(
                    "telegram_sent",
                    f"{payload['text'].splitlines()[0][:60]} → {delivered} chat(s)")
        if failures:
            self.failed_count += failures
            self.last_error = first_err
            if self.event_log:
                self.event_log.add(
                    "telegram_failed",
                    f"{failures}/{len(recipients)} failed: {first_err}")

    # ------------------------------------------------------ transport/helper
    @classmethod
    def _send_one(cls, token: str, chat_id: str, text: str,
                  photo: Optional[bytes]) -> None:
        if photo:
            cls._post_multipart(token, "sendPhoto", chat_id, text, photo)
        else:
            cls._post_form(token, "sendMessage", {
                "chat_id": chat_id, "text": text,
                "disable_web_page_preview": "true"})

    @staticmethod
    def _parse(resp_body: bytes) -> None:
        data = json.loads(resp_body.decode("utf-8", "replace"))
        if not data.get("ok"):
            desc = data.get("description", "unknown error")
            raise RuntimeError(desc)

    @classmethod
    def _post_form(cls, token: str, method: str, params: dict) -> None:
        body = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(
            f"{_API}/bot{token}/{method}", data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            cls._parse(resp.read())

    @classmethod
    def _post_multipart(cls, token: str, method: str, chat_id: str,
                        caption: str, photo: bytes) -> None:
        boundary = uuid.uuid4().hex
        CRLF = b"\r\n"
        body_parts: list[bytes] = []

        def add_field(name: str, value: str) -> None:
            # Exactly ONE blank line separates a part's headers from its value.
            body_parts.append(
                b"--" + boundary.encode() + CRLF +
                f'Content-Disposition: form-data; name="{name}"'.encode() + CRLF +
                CRLF +
                value.encode() + CRLF
            )

        add_field("chat_id", chat_id)
        add_field("caption", caption)
        # photo file part
        body_parts.append(
            b"--" + boundary.encode() + CRLF +
            (f'Content-Disposition: form-data; name="photo"; '
             f'filename="snapshot.jpg"').encode() + CRLF +
            b"Content-Type: image/jpeg" + CRLF +
            CRLF +
            photo + CRLF
        )
        body_parts.append(b"--" + boundary.encode() + b"--" + CRLF)

        body = b"".join(body_parts)
        req = urllib.request.Request(
            f"{_API}/bot{token}/{method}", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            cls._parse(resp.read())

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc).strip()
        lower = text.lower()
        if "timed out" in lower or isinstance(exc, TimeoutError):
            return "Timed out reaching Telegram — check the Pi's internet/DNS."
        if isinstance(exc, OSError) and getattr(exc, "errno", None) in (101, 113):
            return "Network unreachable — the Pi appears to be offline."
        if "unauthorized" in lower or "401" in lower:
            return "Unauthorized — the bot_token is wrong. Re-copy it from @BotFather."
        if "chat not found" in lower or "400" in lower:
            return ("Chat not found — that person must open the bot & tap Start "
                    "(or add the bot to the group), then confirm the ID.")
        if "blocked" in lower or "forbidden" in lower:
            return "Forbidden — someone blocked the bot; they must unblock it."
        return text or repr(exc)

    # -------------------------------------------------------------- utilities
    def send_test(self) -> tuple[bool, str]:
        tc = self._cfg_getter().telegram
        if not tc.enabled:
            return False, "Telegram is disabled in config."
        n = len(self._recipient_ids())
        ok = self.send_alert_async(
            "✅ CCTV test alert — your Raspberry Pi can reach Telegram. "
            f"({datetime.now():%Y-%m-%d %H:%M:%S})",
            bypass_rate_limit=True,
        )
        if not ok:
            return False, "Queue full."
        return True, f"Queued to {n} recipient(s)." if n else (
            "Queued, but no chat_ids configured — nothing will send.")

    def check_setup(self) -> tuple[bool, str]:
        """Actively validate the token with getMe (costs nothing, no message)."""
        tc = self._cfg_getter().telegram
        if not tc.enabled:
            return False, "Telegram is disabled in config."
        if not tc.bot_token:
            return False, "Set telegram.bot_token (from @BotFather)."
        if not self._recipient_ids():
            return False, ("Add at least one recipient under telegram.chat_ids "
                           "(numeric IDs, from getUpdates / Detect button).")
        try:
            req = urllib.request.Request(f"{_API}/bot{tc.bot_token}/getMe")
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if data.get("ok"):
                name = data["result"].get("username", "?")
                n = len(self._recipient_ids())
                return True, (f"Token valid — bot @{name}, {n} recipient(s). "
                              "Press 'Send test' to confirm delivery.")
            return False, f"Token rejected: {data.get('description', '?')}"
        except Exception as exc:  # noqa: BLE001
            return False, self._friendly_error(exc)

    def detect_chat_ids(self) -> tuple[bool, object]:
        """Poll getUpdates and list the chats that messaged the bot recently.

        Lets the user discover numeric chat_ids without leaving the dashboard.
        Requires each person/group to have pressed Start / sent any message to
        the bot at least once (that's exactly what populates getUpdates).
        """
        tc = self._cfg_getter().telegram
        if not tc.bot_token:
            return False, "Set telegram.bot_token first (from @BotFather)."
        try:
            req = urllib.request.Request(f"{_API}/bot{tc.bot_token}/getUpdates")
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not data.get("ok"):
                return False, f"Telegram error: {data.get('description', '?')}"
            seen: dict[str, str] = {}
            for upd in reversed(data.get("result", [])):
                msg = upd.get("message") or upd.get("edited_message") \
                    or upd.get("channel_post") or {}
                chat = msg.get("chat") or {}
                cid = chat.get("id")
                if cid is None:
                    continue
                ctype = chat.get("type", "")
                label = (chat.get("title") or " ".join(filter(None, [
                    chat.get("first_name"), chat.get("last_name")])).strip()
                         or chat.get("username") or "")
                if ctype and ctype != "private":
                    label = f"{label} ({ctype})".strip()
                seen.setdefault(str(cid), label)
            if not seen:
                return True, ("NO_CHATS", "No chats found yet — each person must "
                              "open Telegram, press Start / send any message to "
                              "your bot, then click Detect again.")
            chats = [{"chat_id": cid, "label": lbl} for cid, lbl in seen.items()]
            return True, chats
        except Exception as exc:  # noqa: BLE001
            return False, self._friendly_error(exc)

    def status(self) -> dict:
        tc = self._cfg_getter().telegram
        ids = self._recipient_ids()
        return {
            "enabled": bool(tc.enabled),
            "configured": bool(tc.bot_token and ids),
            "recipients": len(ids),
            "chat_ids_masked": [("*" * max(len(i) - 3, 0)) + i[-3:] for i in ids],
            "sent": self.sent_count,
            "failed": self.failed_count,
            "last_error": self.last_error,
            "queued": self._queue.qsize(),
        }
