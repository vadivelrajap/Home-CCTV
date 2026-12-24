"""HTTP surface: dashboard, MJPEG stream and JSON API.

Auth is HTTP Basic (single user from config). All mutating endpoints are
POST-only. Media files are served strictly from inside the storage tree.
"""

from __future__ import annotations

import functools
import io
import logging
import time
from pathlib import Path

from flask import (Blueprint, Response, abort, jsonify, redirect, request,
                   send_file, url_for)

from ..config import PROJECT_ROOT, resolve_project_path, save_config
from ..core.controller import Mode

log = logging.getLogger("cctv.web")

MASK = "__KEEP__"  # sentinel: secret field left untouched in the UI

bp = Blueprint("cctv", __name__)
_orchestrator = None  # injected by init_app()


def init_app(app, orchestrator) -> None:
    global _orchestrator
    _orchestrator = orchestrator
    app.register_blueprint(bp)


# -------------------------------------------------------------------- auth --
def _check_auth(username: str, password: str) -> bool:
    cfg = _orchestrator.cfg.stream
    return (username == str(cfg.username)) and (password == str(cfg.password))


def _authenticate() -> Response:
    return Response("Authentication required", 401,
                    {"WWW-Authenticate": 'Basic realm="CCTV"'})


def require_auth(view):
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        cfg = _orchestrator.cfg.stream
        if not cfg.auth_enabled:
            return view(*args, **kwargs)
        auth = request.authorization
        if not auth or not _check_auth(auth.username, auth.password):
            return _authenticate()
        return view(*args, **kwargs)
    return wrapper


# ------------------------------------------------------------------ views ---
@bp.route("/")
@require_auth
def dashboard():
    return send_file(Path(__file__).with_name("templates") / "index.html")


@bp.route("/healthz")
def healthz():
    return jsonify(ok=True, camera=_orchestrator.camera.running)


@bp.route("/api/status")
@require_auth
def api_status():
    return jsonify(_orchestrator.status())


@bp.route("/api/events")
@require_auth
def api_events():
    limit = min(int(request.args.get("limit", 50)), 200)
    return jsonify(events=_orchestrator.events.recent(limit))


# ------------------------------------------------------------- streaming ----
BOUNDARY = b"--frame\r\nContent-Type: image/jpeg\r\nCache-Control: no-cache\r\n\r\n"


def _mjpeg_generator():
    last_id = 0
    while True:
        frame, last_id = _orchestrator.camera.wait_for_new_frame(last_id, timeout=5.0)
        if frame is None:
            continue
        import cv2  # local import keeps blueprint cheap to load
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if not ok:
            continue
        yield BOUNDARY + buf.tobytes() + b"\r\n"


@bp.route("/stream.mjpeg")
@require_auth
def stream():
    return Response(_mjpeg_generator(),
                    mimetype="multipart/x-mixed-replace; boundary=frame")


@bp.route("/snapshot.jpg")
@require_auth
def snapshot_live():
    data = _orchestrator.camera.snapshot_jpeg(True)
    if data is None:
        abort(503, "camera not ready")
    return send_file(io.BytesIO(data), mimetype="image/jpeg")


# --------------------------------------------------------------- actions ----
@bp.route("/api/snapshot", methods=["POST"])
@require_auth
def api_snapshot():
    rel = _orchestrator.take_snapshot(reason="manual")
    if rel is None:
        return jsonify(error="camera not ready"), 503
    return jsonify(saved=rel)


@bp.route("/api/mode/<mode>", methods=["POST"])
@require_auth
def api_mode(mode: str):
    try:
        m = Mode(mode)
    except ValueError:
        return jsonify(error=f"unknown mode '{mode}'"), 400
    _orchestrator.controller.set_manual_mode(m)
    return jsonify(status=_orchestrator.controller.status())


@bp.route("/api/recording/<kind>/<action>", methods=["POST"])
@require_auth
def api_recording(kind: str, action: str):
    on = action == "on"
    if kind == "continuous":
        _orchestrator.recorder.set_continuous(on)
    elif kind == "motion":
        _orchestrator.recorder.set_motion_recording(on)
    else:
        return jsonify(error="kind must be continuous|motion"), 400
    return jsonify(recording_continuous=_orchestrator.recorder.continuous_on,
                   recording_motion=_orchestrator.recorder.motion_armed)


@bp.route("/api/email/test", methods=["POST"])
@require_auth
def api_email_test():
    ok, msg = _orchestrator.emailer.send_test_email()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/email/check", methods=["POST"])
@require_auth
def api_email_check():
    ok, msg = _orchestrator.emailer.check_connection()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/whatsapp/test", methods=["POST"])
@require_auth
def api_whatsapp_test():
    ok, msg = _orchestrator.whatsapper.send_test()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/whatsapp/check", methods=["POST"])
@require_auth
def api_whatsapp_check():
    ok, msg = _orchestrator.whatsapper.check_setup()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/telegram/test", methods=["POST"])
@require_auth
def api_telegram_test():
    ok, msg = _orchestrator.telegrapher.send_test()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/telegram/check", methods=["POST"])
@require_auth
def api_telegram_check():
    ok, msg = _orchestrator.telegrapher.check_setup()
    return jsonify(success=ok, message=msg), (200 if ok else 400)


@bp.route("/api/telegram/getupdates", methods=["POST"])
@require_auth
def api_telegram_getupdates():
    ok, payload = _orchestrator.telegrapher.detect_chat_ids()
    if ok and isinstance(payload, list):
        return jsonify(success=True, chats=payload)
    if ok and isinstance(payload, tuple) and payload and payload[0] == "NO_CHATS":
        return jsonify(success=False, message=payload[1]), 404
    return jsonify(success=False, message=str(payload)), 400


@bp.route("/api/tracking/<action>", methods=["POST"])
@require_auth
def api_tracking(action: str):
    if action not in ("on", "off"):
        return jsonify(error="action must be on|off"), 400
    _orchestrator.tracker.enabled = (action == "on")
    return jsonify(tracking=_orchestrator.tracker.status())


@bp.route("/api/reload", methods=["POST"])
@require_auth
def api_reload():
    _orchestrator.reload_config()
    return jsonify(reloaded=True)


# ------------------------------------------------------------ config edit ----
_SECRET_FIELDS = (("stream", "password"), ("email", "password"),
                  ("telegram", "bot_token"), ("whatsapp", "apikey"))

_SCHEMA = {
    "camera": {"device": str, "width": int, "height": int,
               "framerate": int, "vflip": bool, "hflip": bool},
    "stream": {"host": str, "port": int, "auth_enabled": bool,
               "username": str, "password": str, "public_base_url": str},
    "recording": {"enabled": bool, "dir": str, "segment_seconds": int,
                  "motion_record": bool, "post_motion_seconds": int,
                  "max_clips_per_hour": int},
    "motion": {"enabled": bool, "threshold": int, "min_area_percent": float,
               "cooldown_seconds": int, "warmup_frames": int},
    "snapshots": {"dir": str, "interval_minutes": int, "timestamp_overlay": bool},
    "email": {"enabled": bool, "smtp_server": str, "smtp_port": int,
              "use_tls": bool, "username": str, "password": str, "sender": str,
              "recipients": list, "attach_snapshot": bool, "attach_clip": bool,
              "min_interval_minutes": int, "daily_summary_time": str},
    "whatsapp": {"enabled": bool, "phone_number": str, "apikey": str,
                 "min_interval_minutes": int},
    "telegram": {"enabled": bool, "bot_token": str, "chat_ids": list,
                 "chat_id": str, "send_photo": bool, "min_interval_minutes": int},
    "storage": {"max_gb": int, "retain_days": int, "cleanup_interval_minutes": int},
}

_LIST_OF_STR = {("email", "recipients"), ("telegram", "chat_ids")}


def _coerce(section: str, key: str, value, typ):
    if typ is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if typ is int:
        return int(float(value))
    if typ is float:
        return float(value)
    if typ is list:
        if (section, key) in _LIST_OF_STR:
            if isinstance(value, str):
                value = [p for p in (s.strip() for s in value.replace("\n", ",").split(",")) if p]
            return [str(x) for x in (value or [])]
        return list(value or [])
    return str(value)


def _masked_config():
    cfg = _orchestrator.cfg
    out = {}
    for section, fields in _SCHEMA.items():
        src = getattr(cfg, section, {})
        out[section] = {}
        for key in fields:
            val = src.get(key) if hasattr(src, "get") else getattr(src, key, None)
            if (section, key) in _SECRET_FIELDS:
                out[section][key] = MASK if val else ""
            elif isinstance(val, (list, tuple)):
                out[section][key] = list(val)
            else:
                out[section][key] = val
    return out


@bp.route("/api/config", methods=["GET"])
@require_auth
def api_config_get():
    return jsonify(config=_masked_config())


@bp.route("/api/config", methods=["POST"])
@require_auth
def api_config_put():
    payload = request.get_json(force=True, silent=True) or {}
    incoming = payload.get("config", payload)
    if not isinstance(incoming, dict):
        return jsonify(error="invalid payload"), 400

    # start from current effective config as plain dict
    base = {s: {k: (list(getattr(_orchestrator.cfg, s).get(k))
                    if isinstance(getattr(_orchestrator.cfg, s).get(k), (list, tuple))
                    else getattr(_orchestrator.cfg, s).get(k))
                for k in fields}
            for s, fields in _SCHEMA.items()}

    errors = []
    for section, fields in _SCHEMA.items():
        if section not in incoming:
            continue
        sect_in = incoming[section] or {}
        for key, typ in fields.items():
            if key not in sect_in:
                continue
            raw = sect_in[key]
            if (section, key) in _SECRET_FIELDS and (raw in (None, "", MASK)):
                continue  # keep existing secret
            try:
                base[section][key] = _coerce(section, key, raw, typ)
            except (ValueError, TypeError):
                errors.append(f"{section}.{key}: expected {typ.__name__}")
    if errors:
        return jsonify(error="; ".join(errors)), 400

    try:
        save_config(base)
    except Exception as exc:  # noqa: BLE001 - surface validation message
        return jsonify(error=str(exc)), 400
    _orchestrator.reload_config()
    return jsonify(saved=True, config=_masked_config())


# ----------------------------------------------------------------- media ----
def _safe_media_path(rel: str) -> Path:
    candidate = (PROJECT_ROOT / rel).resolve()
    storage_root = (PROJECT_ROOT / "storage").resolve()
    if storage_root not in candidate.parents or not candidate.is_file():
        abort(404)
    return candidate


@bp.route("/media/<path:rel>")
@require_auth
def serve_media(rel: str):
    path = _safe_media_path(rel)
    mime = "video/mp4" if path.suffix == ".mp4" else "image/jpeg"
    return send_file(path, mimetype=mime)


@bp.route("/api/media")
@require_auth
def api_media():
    """Recent recordings & snapshots grouped by day."""
    items = []
    for root_key, kind in (("recording", "video"), ("snapshots", "image")):
        cfg_section = (_orchestrator.cfg.recording.dir if root_key == "recording"
                       else _orchestrator.cfg.snapshots.dir)
        root = resolve_project_path(cfg_section)
        if not root.exists():
            continue
        suffixes = {".mp4"} if kind == "video" else {".jpg", ".jpeg"}
        for p in sorted(root.rglob("*"), reverse=True):
            if p.suffix.lower() in suffixes and p.is_file():
                stat = p.stat()
                items.append({
                    "kind": kind,
                    "path": str(p.relative_to(PROJECT_ROOT)),
                    "name": p.name,
                    "size_kb": round(stat.st_size / 1024, 1),
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return jsonify(items=items[:300])


@bp.app_errorhandler(404)
def not_found(_err):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return redirect(url_for("cctv.dashboard"))
