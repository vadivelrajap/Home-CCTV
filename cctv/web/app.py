"""Flask application factory."""

from __future__ import annotations

import logging

from flask import Flask

from .routes import bp, init_app

log = logging.getLogger("cctv.web.app")


def create_app(orchestrator) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["JSON_SORT_KEYS"] = False
    app.secret_key = "cctv-local-session-key"  # cookies unused; Basic Auth only
    init_app(app, orchestrator)
    return app


def run_web(orchestrator) -> None:
    cfg = orchestrator.cfg.stream
    app = create_app(orchestrator)
    log.info("Dashboard listening on http://%s:%d", cfg.host, int(cfg.port))
    app.run(host=str(cfg.host), port=int(cfg.port), threaded=True, use_reloader=False)
