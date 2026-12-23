"""Rolling-storage housekeeping.

Periodically enforces two policies across recordings and snapshots:

* Age retention – remove media older than ``storage.retain_days``.
* Space budget  – keep total usage under ``storage.max_gb`` by deleting the
  oldest files first (oldest-date folders emptied before newer ones).
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, List

from ..config import resolve_project_path

log = logging.getLogger(__name__)

MEDIA_SUFFIXES = {".mp4", ".avi", ".mkv", ".mov", ".jpg", ".jpeg", ".png"}


class StorageManager(threading.Thread):
    def __init__(self, cfg_getter):
        super().__init__(daemon=True, name="storage-manager")
        self._cfg_getter = cfg_getter
        self._stop_evt = threading.Event()
        self.stats: Dict[str, float] = {"used_mb": 0.0, "deleted_total": 0}

    def stop(self) -> None:
        self._stop_evt.set()

    # ------------------------------------------------------------- internals
    def _media_roots(self) -> List[Path]:
        cfg = self._cfg_getter()
        roots = [
            resolve_project_path(cfg.recording.dir),
            resolve_project_path(cfg.snapshots.dir),
        ]
        for r in roots:
            r.mkdir(parents=True, exist_ok=True)
        return roots

    def _scan(self) -> List[Path]:
        files: List[Path] = []
        for root in self._media_roots():
            for p in root.rglob("*"):
                if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES:
                    files.append(p)
        return files

    def enforce_once(self) -> Dict[str, int]:
        cfg = self._cfg_getter()
        scfg = cfg.storage
        now = time.time()
        cutoff = now - float(scfg.retain_days) * 86400
        budget_bytes = float(scfg.max_gb) * 1024 ** 3

        files = self._scan()
        removed_age = removed_space = 0

        # 1) age policy
        survivors: List[Path] = []
        for p in files:
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed_age += 1
                else:
                    survivors.append(p)
            except OSError as exc:
                log.warning("Cleanup failed for %s: %s", p, exc)

        # 2) space policy – oldest first
        survivors.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0)
        total = sum(p.stat().st_size for p in survivors if p.exists())
        for p in survivors:
            if total <= budget_bytes:
                break
            try:
                sz = p.stat().st_size
                p.unlink()
                total -= sz
                removed_space += 1
            except OSError as exc:
                log.warning("Space-cleanup failed for %s: %s", p, exc)

        # tidy empty date dirs
        for root in self._media_roots():
            for d in sorted(root.iterdir()):
                if d.is_dir() and not any(d.iterdir()):
                    shutil.rmtree(d, ignore_errors=True)

        used_mb = round(total / 1048576, 1)
        self.stats = {"used_mb": used_mb, "deleted_total": removed_age + removed_space}
        if removed_age or removed_space:
            log.info("Housekeeping: removed %d aged + %d oversized files (%.1f MB remain)",
                     removed_age, removed_space, used_mb)
        return {"removed_age": removed_age, "removed_space": removed_space, "used_mb": used_mb}

    def run(self) -> None:
        # settle shortly after boot, then loop on the configured cadence
        if self._stop_evt.wait(10):
            return
        while not self._stop_evt.is_set():
            try:
                self.enforce_once()
            except Exception:  # noqa: BLE001
                log.exception("Storage enforcement cycle failed")
            interval = max(1, int(self._cfg_getter().storage.cleanup_interval_minutes)) * 60
            if self._stop_evt.wait(interval):
                return
