"""Configuration loading and validation.

Loads ``config.yaml`` from the project root, merges it over sane defaults,
and exposes the result as nested attribute-accessible objects.
"""

from __future__ import annotations

import copy
import logging
import threading
from pathlib import Path
from typing import Any, Dict

try:
    import yaml  # preferred: real PyYAML
except ImportError:  # minimal fallback so the app still boots everywhere
    from ._compat import mini_yaml as yaml  # type: ignore

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"

DEFAULTS: Dict[str, Any] = {
    "camera": {
        "device": "picam",
        "width": 640,
        "height": 480,
        "framerate": 15,
        "vflip": False,
        "hflip": False,
    },
    "stream": {
        "host": "0.0.0.0",
        "port": 8080,
        "auth_enabled": True,
        "username": "admin",
        "password": "changeme",
        "public_base_url": "",
    },
    "recording": {
        "enabled": True,
        "dir": "storage/recordings",
        "segment_seconds": 300,
        "motion_record": True,
        "post_motion_seconds": 5,
        "max_clips_per_hour": 20,
    },
    "motion": {
        "enabled": True,
        "threshold": 25,
        "min_area_percent": 0.8,
        "cooldown_seconds": 30,
        "warmup_frames": 30,
        "ignore_rects": [],
    },
    "snapshots": {
        "dir": "storage/snapshots",
        "interval_minutes": 0,
        "timestamp_overlay": True,
    },
    "tracking": {
        "enabled": False,           # human/object detection + ID tracking
        "detect_every_n": 3,        # run detector every Nth frame (coast between)
        "scale": 0.5,               # detection downscale (smaller = faster on Pi)
        "min_confidence": 0.4,      # raise to cut false-positive person hits
        "draw_boxes": True,         # overlay boxes + IDs on live feed/snaps/recordings
        "max_disappeared": 12,      # frames a track may vanish before dropping
        "max_distance": 90,         # px a centroid may jump and keep its ID
        "label": "person",
    },
    "schedules": [],
    "email": {
        "enabled": False,
        "smtp_server": "",
        "smtp_port": 587,
        "use_tls": True,
        "username": "",
        "password": "",
        "sender": "",
        "recipients": [],
        "attach_snapshot": True,
        "attach_clip": False,
        "min_interval_minutes": 15,
        "daily_summary_time": "",
    },
    "whatsapp": {
        "enabled": False,
        "phone_number": "",         # international format, e.g. 14155552671
        "apikey": "",               # from CallMeBot activation reply
        "min_interval_minutes": 15,
    },
    "telegram": {
        "enabled": False,
        "bot_token": "",            # from @BotFather (/newbot)
        "chat_ids": [],             # list of numeric IDs — alerts go to ALL
        "chat_id": "",             # legacy single-ID fallback (merged in)
        "send_photo": True,         # attach the motion snapshot image
        "min_interval_minutes": 15,
    },
    "storage": {
        "max_gb": 8,
        "retain_days": 14,
        "cleanup_interval_minutes": 30,
    },
    "logging": {
        "level": "INFO",
        "file": "logs/cctv.log",
        "max_mb": 5,
        "backups": 3,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``override`` onto ``base`` (returns a new dict)."""
    merged = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


class ConfigSection(dict):
    """dict subclass allowing dotted attribute access recursively."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as exc:  # pragma: no cover - defensive
            raise AttributeError(item) from exc

    @staticmethod
    def wrap(obj: Any) -> Any:
        if isinstance(obj, dict):
            wrapped = ConfigSection()
            for k, v in obj.items():
                wrapped[k] = ConfigSection.wrap(v)
            return wrapped
        if isinstance(obj, list):
            return [ConfigSection.wrap(v) for v in obj]
        return obj


_lock = threading.Lock()


def load_config(path: Path | None = None) -> ConfigSection:
    """Load and validate configuration, returning a wrapped object."""
    cfg_path = Path(path) if path else CONFIG_PATH
    raw: Dict[str, Any] = {}
    if cfg_path.exists():
        # Read text ourselves so BOTH the real PyYAML (accepts str) and the
        # bundled mini_yaml fallback (requires str) behave identically.
        text = cfg_path.read_text(encoding="utf-8")
        raw = yaml.safe_load(text) or {}
    else:
        log.warning("Config %s not found – falling back to defaults.", cfg_path)

    merged = _deep_merge(DEFAULTS, raw)
    _validate(merged)
    return ConfigSection.wrap(merged)


def _validate(cfg: Dict[str, Any]) -> None:
    cam = cfg["camera"]
    if int(cam["width"]) <= 0 or int(cam["height"]) <= 0:
        raise ValueError("camera.width/height must be positive")
    if not (1 <= int(cam["framerate"]) <= 90):
        raise ValueError("camera.framerate must be 1..90")

    mot = cfg["motion"]
    if float(mot["min_area_percent"]) < 0:
        raise ValueError("motion.min_area_percent must be >= 0")

    stg = cfg["storage"]
    if float(stg["max_gb"]) <= 0:
        raise ValueError("storage.max_gb must be positive")


_current: ConfigSection | None = None


def get(reload: bool = False) -> ConfigSection:
    """Return the cached global config (loading on first call)."""
    global _current
    with _lock:
        if _current is None or reload:
            _current = load_config()
        return _current


def resolve_project_path(p: str | Path) -> Path:
    """Resolve a possibly-relative configured path against the project root."""
    path = Path(p)
    return path if path.is_absolute() else (PROJECT_ROOT / path)


# -------------------------------------------------------------- persistence --
_HEADER = (
    "# ============================================================\n"
    "#  CCTV configuration\n"
    "#  Saved via the web dashboard. Secrets you left blank in the UI\n"
    "#  are preserved from the previous file.\n"
    "# ============================================================\n"
)


def _to_plain(obj: Any) -> Any:
    """Convert ConfigSection wrappers back to plain dict/list/scalars."""
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(v) for v in obj]
    return obj


def dump_yaml(data: Dict[str, Any]) -> str:
    """Serialize a plain dict to YAML text (real PyYAML or mini fallback)."""
    plain = _to_plain(data)
    dump_fn = getattr(yaml, "dump", None) or getattr(yaml, "safe_dump", None)
    if callable(dump_fn):
        try:
            return dump_fn(plain, sort_keys=False, default_flow_style=False)
        except Exception:  # pragma: no cover - fall through to emitter
            pass
    return _emit_yaml(plain)


def _scalar(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v)
    if s == "" or s.strip() != s or any(c in s for c in ':#\'"@&*!|>%`{},[]'):
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    lowered = s.lower()
    if lowered in ("true", "false", "null", "none", "~", "yes", "no"):
        return f'"{s}"'
    return s


def _flow_scalar(v: Any) -> str:
    """Scalar for flow (inline) context — always quote strings."""
    if v is None:
        return '""'
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v)
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _flow_list(seq: list) -> str:
    """Render a list inline as a YAML/Python-compatible flow sequence."""
    parts = []
    for item in seq:
        if isinstance(item, dict):
            inner = ", ".join(f"{k}: {_flow_scalar(v)}" for k, v in item.items())
            parts.append("{" + inner + "}")
        else:
            parts.append(_flow_scalar(item))
    return "[" + ", ".join(parts) + "]"


def _emit_yaml(node: Any, indent: int = 0) -> str:
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, dict):
                lines.append(f"{pad}{k}:")
                lines.append(_emit_yaml(v, indent + 1))
            elif isinstance(v, list):
                if not v:
                    lines.append(f"{pad}{k}: []")
                elif all(not isinstance(i, (dict, list)) for i in v):
                    lines.append(f"{pad}{k}: {_flow_list(v)}")
                else:
                    lines.append(f"{pad}{k}:")
                    lines.append(_emit_yaml(v, indent + 1))
            else:
                lines.append(f"{pad}{k}: {_scalar(v)}")
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict):
                keys = list(item.keys())
                if not keys:
                    lines.append(f"{pad}- {{}}")
                    continue
                first = keys[0]
                fv = item[first]
                if isinstance(fv, (dict, list)):
                    lines.append(f"{pad}- {first}:")
                    lines.append(_emit_yaml(fv, indent + 2))
                else:
                    lines.append(f"{pad}- {first}: {_scalar(fv)}")
                for k in keys[1:]:
                    v = item[k]
                    kp = pad + "  "
                    if isinstance(v, dict):
                        lines.append(f"{kp}{k}:")
                        lines.append(_emit_yaml(v, indent + 2))
                    elif isinstance(v, list):
                        if not v:
                            lines.append(f"{kp}{k}: []")
                        elif all(not isinstance(i, (dict, list)) for i in v):
                            lines.append(f"{kp}{k}: {_flow_list(v)}")
                        else:
                            lines.append(f"{kp}{k}:")
                            lines.append(_emit_yaml(v, indent + 2))
                    else:
                        lines.append(f"{kp}{k}: {_scalar(v)}")
            else:
                lines.append(f"{pad}- {_scalar(item)}")
    return "\n".join(lines) + ("\n" if lines else "")


def save_config(new_cfg_dict: Dict[str, Any], path: Path | None = None) -> None:
    """Validate, serialize and atomically persist the config (with backup)."""
    cfg_path = Path(path) if path else CONFIG_PATH
    merged = _deep_merge(DEFAULTS, new_cfg_dict)
    _validate(merged)
    text = _HEADER + dump_yaml(merged)
    tmp = cfg_path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    if cfg_path.exists():
        try:
            cfg_path.replace(cfg_path.with_suffix(".yaml.bak"))
        except OSError:  # pragma: no cover - backup best-effort
            pass
    tmp.replace(cfg_path)
    log.info("Configuration saved to %s", cfg_path)
