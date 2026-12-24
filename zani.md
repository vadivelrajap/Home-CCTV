# CCTV — zani.md

Project memory maintained by Zani. Captures purpose, decisions, and a
change log so context carries across sessions.

## Overview

Self-hosted CCTV for **Raspberry Pi 4 + Pi Camera** (libcamera/`picamera2`).
Single Python service (`main.py`) that:

- captures frames (Pi camera / USB webcam / synthetic test feed),
- detects motion (MOG2 background subtraction),
- records continuous MP4 segments + motion clips with pre-roll,
- takes snapshots (manual / timed / on-motion),
- evaluates weekly schedules (arm/disarm/record windows, midnight-safe),
- sends rate-limited email alerts + daily digest over SMTP,
- journals events to SQLite and enforces a rolling storage budget,
- serves a Basic-auth web dashboard (live MJPEG, library, activity, settings).

## Architecture / key files

- `main.py` — entry point; builds `Orchestrator`, runs web server.
- `config.yaml` — ALL settings (validated + hot-reloadable).
- `cctv/config.py` — loader; prefers PyYAML, falls back to bundled mini-YAML.
- `cctv/orchestrator.py` — supervises the pipeline; mode plumbing; status.
- `cctv/core/camera.py` — `PiCamSource` / `USBCameraSource` / `TestPatternSource`,
  fan-out `CameraManager` (condition-variable frame broadcast).
- `cctv/core/motion.py` — `MotionDetector` + `MotionEvent` lifecycle.
- `cctv/core/recorder.py` — `Recorder`; continuous segments + motion clips,
  codec fallback avc1→H264→mp4v.
- `cctv/core/scheduler.py` — `SchedulerThread`, `ScheduleWindow.active_at`.
- `cctv/core/controller.py` — `Mode` (armed/disarmed/recording) + overrides.
- `cctv/core/emailer.py` — `EmailAlertService` (background queue, attachments).
- `cctv/core/whatsapp.py` — `WhatsAppNotifier` (CallMeBot gateway, stdlib-only
  HTTPS GET, background queue, rate-limit, masked-phone status, test/check).
- `cctv/core/telegram.py` — `TelegramNotifier` (official Bot API, photo-capable,
  MULTI-RECIPIENT via `telegram.chat_ids[]` list + legacy `chat_id` merged,
  sequential fan-out, per-chat fault isolation, `detect_chat_ids()` discovery).
- `cctv/core/events.py` — `EventLog` (SQLite) + `yesterday_window`.
- `cctv/core/storage_manager.py` — age + space-budget housekeeping.
- `cctv/web/` — Flask-style app: `app.py` (factory/server), `routes.py`
  (dashboard, MJPEG, JSON API, media serving), `templates/`, `static/`.

## Important decisions

- **Offline-resilience shims.** The deployment target (a Pi) installs real
  Flask + PyYAML per `requirements.txt`/README. To keep the codebase runnable
  in network-less environments, two graceful fallbacks ship in-repo:
  - `cctv/_compat/mini_yaml.py` — YAML-subset parser used iff `import yaml`
    fails (`config.py` reads file *text* so both parsers accept the same input).
  - `flask/__init__.py` — a vendored, pure-stdlib WSGI micro-framework
    implementing exactly the used API (Blueprint, Response, jsonify, request,
    send_file, abort, redirect, url_for, threaded dev server with streaming).
    Real Flask, when installed as a proper dist, shadows this package.
- **Threads everywhere** (camera, scheduler, emailer, storage, pipeline) are
  daemons; `Orchestrator.stop()` is **idempotent** (signal handler + `main()`
  finally both call it) to avoid double-close of the SQLite connection.
- **Paths**: media confined under `storage/`; web media route validates the
  resolved path stays inside the storage root.

## Verification performed (offline sandbox, synthetic camera)

- Full compile sweep of all modules: OK.
- 12/12 HTTP smoke checks: healthz, Basic-auth 401/200, dashboard HTML,
  static asset, status JSON, live JPEG snapshot, persisted snapshot, mode
  switch (+400 on bad mode), recording toggles, events, media, MJPEG stream.
- 9/9 deep-path checks: schedule windows incl. midnight wrap; live motion
  detection on the test feed; snapshot-on-motion; motion-clip recording;
  end-to-end SMTP alert with JPEG attachment (stub SMTP sink).
- Standalone `main.py` boot + SIGINT/SIGTERM clean shutdown (exit 0, no
  traceback) after making `stop()` idempotent.

## How to run

Real Pi: `sudo apt install python3-opencv python3-picamera2 python3-flask python3-yaml`,
then `python3 main.py` → http://<pi-ip>:8080 (login admin/changeme — change it!).
Dev/no-camera: set `camera.device: test` in `config.yaml`.

### Session: human/object tracking
- Added `cctv/core/tracker.py` — `HumanTracker` (OpenCV HOG people-descriptor,
  zero new deps) + `CentroidTracker` (persistent integer IDs via nearest-centroid
  + IoU). Runs every Nth frame on a downscaled image for Pi-friendly speed.
- Wired into `cctv/orchestrator.py` pipeline: tracks each frame, paints boxes +
  `#id label conf` onto the SHARED frame so live MJPEG, snapshots and recordings
  all show overlays; `status()` exposes a `tracking` block.
- Config: new `tracking:` section in `config.DEFAULTS` + `config.yaml`
  (enabled/detect_every_n/scale/min_confidence/draw_boxes/max_disappeared/
  max_distance/label). Default `enabled:false`.
- Verified: py_compile clean; HOG backend initialises; centroid tracker holds a
  stable ID across a slowly-moving box (unit test PASS). NOTE: HOG is a coarse
  classical detector — expect misses/false hits at distance/low light; tune
  `min_confidence` + `detect_every_n`. For higher accuracy swap in a MobileNet-SSD
  / Coral TPU later (architecture leaves room).

### Session: Tracking toggle + live count (verification)
- Audited the "Tracking toggle + live track count" request: the FULL feature was
  already present and correctly wired — no new code needed.
  - Backend: `POST /api/tracking/<on|off>` in `cctv/web/routes.py` flips
    `orchestrator.tracker.enabled` live and returns `tracker.status()`; 400 on bad action.
  - Frontend: `index.html` "Human tracking 🚶" card (switch `#sw-tracking` +
    stats `#tk-count/#tk-present/#tk-backend`) and `dashboard.js` `toggleTracking()`
    + the `s.tracking` block in `refreshStatus()` (polls every 3s).
- Verified end-to-end by booting the real app (temporarily on :8099 due to a
  lingering process holding :8080; restored to 8080 after): `/api/status` exposes
  `tracking{enabled,person_present,tracks,backend,detect_every_n,last_detect_ms}`;
  toggle on→True, off→False, bad action→400. py_compile + node --check clean.
- LESSON: before adding code, READ the existing files — the feature may already
  exist. Also: a prior orphaned `run_web` process can squat on :8080 and mask
  verification (kill it / use a spare port, then restore).

## Change log

- Reviewed entire codebase; confirmed all features present and wired.
- Added `flask/` vendored shim + ensured `cctv/_compat/mini_yaml.py` fallback
  integrates (fixed `config.py` to pass text, not a file handle).
- Made `Orchestrator.stop()` idempotent; guarded shutdown event-journaling.
- Verified end-to-end via automated smoke + deep-path suites (see above).

### Session: email fix + UI overhaul + remote access
- **Vendored `flask/__init__.py` bugfix:** registered a real
  `/static/<path:filename>` route (`_serve_static`) with realpath traversal
  confinement — previously static assets fell through to the 404 handler and
  returned the dashboard HTML (broken styling/scripts offline).
- **`cctv/core/emailer.py`:** split transport into `_smtp_send` (auto implicit
  SSL on :465, STARTTLS otherwise, ehlo handshake), `_friendly_error`
  (maps SMTP/OSError to actionable hints, esp. Gmail App Password), added
  synchronous `check_connection()` probe, enriched `status()` with
  `configured/server/recipients`.
- **`cctv/web/routes.py`:** added `POST /api/email/check`.
- **UI redesign (modern glassy dark "Command Center"):** rewrote
  `static/css/style.css`, `templates/index.html`, `static/js/dashboard.js`.
  Converted tabs to **hash-based SPA routing** (`#/live`…) so deep links work
  behind tunnels/sub-path proxies; added viewer overlay chips, segmented mode
  control, animated toggle switches, email **Check connection**/**Send test**
  panel with inline result box, schedules/runtime cards, and a "View from
  anywhere" guide card.
- **Remote access:** new `deploy/README-remote-access.md` (Cloudflare Tunnel /
  Tailscale / port-forward compared) + executable
  `deploy/setup-cloudflare-tunnel.sh` (arch-detecting interactive installer).
- **README.md:** "Email not sending?" troubleshooting, `/api/email/check` row,
  "View from anywhere" section.
### Session: Cloudflare Tunnel debugging (field lessons)
- Symptom progression: `Failed to write the certificate` (clock/TLS) →
  connector registered ×4 but page 502 (origin scheme saved as
  `https://localhost:8080`; app is plain HTTP — fixed to `http`) →
  `ERR_NAME_NOT_RESOLVED` (pure DNS: Public Hostname not published and/or zone
  nameservers not yet delegated to Cloudflare).
- Key teaching: a REGISTERED connector ≠ a RESOLVING hostname. Three distinct
  layers must each be right: (1) connector up, (2) ingress scheme = http,
  (3) DNS record published + zone Active. Documented all three in
  `deploy/README-remote-access.md` troubleshooting.

### Session: dashboard-based configuration editor
- **Feature:** edit & persist config from the web UI (no more hand-editing
  `config.yaml`). New Settings → "⚙️ Configuration" card with collapsible
  groups (General/Recording, Motion, Telegram, WhatsApp, Email, Storage).
- **`cctv/config.py`:** added `dump_yaml()` (custom `_emit_yaml` emitter),
  `_to_plain()`, and atomic `save_config()` (validate → write `.tmp` → backup
  `.bak` → replace). Emitter renders `schedules` (list-of-maps) as block
  sequences indented UNDER the key.
- **`cctv/_compat/mini_yaml.py`:** taught the fallback parser to read block
  sequences-of-mappings (continuation keys merge into the last `-` item) and
  to tolerate a sequence nested under a mapping key at equal indent.
- **`cctv/web/routes.py`:** `GET /api/config` returns whitelisted sections with
  SECRET fields masked as `__KEEP__`; `POST /api/config` validates/coerces via
  `_SCHEMA`, preserves any secret left blank/`__KEEP__`, saves, then calls
  `orchestrator.reload_config()` (hot-apply). Comma-separated strings → lists
  for `email.recipients` / `telegram.chat_ids`.
- **`flask/__init__.py` (vendored) THREE real fixes uncovered by testing:**
  (1) `url_map.match()` now method-aware (prefers path+method; returns
  path_known so wrong-method ⇒ 405 not 404) — previously POST to a dual-method
  path matched the GET rule and 405'd; (2) added `Request.get_data()` +
  `Request.get_json()`; (3) dev server now maps Content-Type/Length to CGI
  `CONTENT_TYPE`/`CONTENT_LENGTH` (was wrongly `HTTP_CONTENT_TYPE`, which broke
  JSON body parsing silently).
- **Frontend:** `loadConfigForm()`/`saveConfigForm()` in dashboard.js populate
  `[data-cfg]` inputs and POST the assembled payload; styles in style.css
  (`.cfg-*`, `.span-all`). Loaded on entering Settings tab.
- **Verified end-to-end** (run_command, real app boot): masked GET, validated
  POST, atomic disk write, secret preservation, comma-list coercion, hot-reload
  reflected in `/api/status`, bad-type rejection (400), subsequent GET masks
  newly-set secrets. All pass.

### Session: WhatsApp alerts (alternative to email)
- User's Google account showed "App passwords — setting not available" (locked),
  so added a WhatsApp channel that sidesteps SMTP entirely.
- New `cctv/core/whatsapp.py` (`WhatsAppNotifier`): mirrors EmailAlertService
  shape (daemon queue, rate-limit, `status()`/`send_test()`/`check_setup()`),
  posts to CallMeBot via stdlib `urllib` GET. Phone number masked in status.
- Wired into `orchestrator.py` (construct/start/stop, fire on motion-complete,
  `"whatsapp"` in status), `config.py` DEFAULTS (`whatsapp.*` +
  `stream.public_base_url`), `routes.py` (`/api/whatsapp/test|check`),
  `config.yaml` (commented setup block), dashboard (WhatsApp card + JS handlers).
- Verified: py_compile + node --check clean; live-boot smoke with a LOCAL STUB
  gateway — 11/11 PASS (status block, masked phone, check/test endpoints, real
  GET with correct phone/text/apikey params, sent-counter increment).
- Note: CallMeBot free tier is TEXT-only (no photo); alert text carries a
  live-feed link when `stream.public_base_url` is set.
- Custom hostname: documented Tailscale **MagicDNS** in
  `deploy/README-remote-access.md` (enable in admin DNS tab, rename machine to
  `cctv`, reach via `http://cctv.<tailnet>.ts.net:8080`); suggested pairing it
  with `stream.public_base_url` so WhatsApp live-links are human-friendly.
  Config comment updated accordingly. Loader re-verified.
- Verified: py/node/bash syntax; live boot on a spare port (8080 was held by a
  stale proc in this sandbox) — dashboard, CSS/JS (correct MIME), status JSON,
  snapshot JPEG, events, email test (400 disabled), email check (precise
  refusal).

### Field issues observed (real Pi bring-up)
- **Tunnel cert failure:** `cloudflared tunnel login` printed
  `ERR Failed to write the certificate / Failed to fetch resource`. Login had
  succeeded; the Pi simply couldn't download `~/.cloudflared/cert.pem`. Root
  causes ranked: skewed RTC (device thought it was Dec 2026!), DNS/network,
  unwritable dir. Recovery documented in `deploy/README-remote-access.md`
  (clock sync → net check → `--loglevel debug` retry → manual scp of cert.pem).
- **Gmail App Passwords hidden:** Google showed "The setting you are looking
  for is not available for your account" at /apppasswords — i.e. 2-Step
  Verification not yet enabled (or managed/supervised account). Guidance +
  Outlook fallback already added to README + dashboard email-hint text.
- Reminder: Pi clock accuracy matters twice — TLS (tunnel/Gmail) AND schedule
  correctness. Recommend `sudo timedatectl set-ntp true` during provisioning.
- **Tunnel 502 despite healthy connector:** journal showed 4× `Registered
  tunnel connection` (connector fine) but the PUBLIC HOSTNAME ingress was saved
  as `https://localhost:8080` — wrong scheme; the app serves plain HTTP. Seen as
  `INF Updated to new configuration ... "service":"https://localhost:8080"`
  (version 3) then corrected to `http://` (version 4). Fix = dashboard Public
  Hostname → Service `HTTP` `localhost:8080`. Documented in
  `deploy/README-remote-access.md` ("tunnel connects but page won't load").
  Lesson: the CONNECTOR registering ≠ the ROUTE being correct; always read the
  active `config=` line in the journal.

### Session: ADDED Telegram alerts (CallMeBot unreliable)
- Trigger: user reported CallMeBot never replied with the APIKEY (known flakiness
  of that volunteer gateway). Built a dependable alternative.
- NEW `cctv/core/telegram.py` — `TelegramNotifier` speaking the OFFICIAL Bot API
  over stdlib only. Text via `sendMessage` (form-encoded) and PHOTO via
  `sendPhoto` (hand-rolled multipart/form-data, uuid boundary) so motion alerts
  carry the actual snapshot. Background queue, rate-limit, friendly errors,
  masked chat-id status, `send_test()`, and an ACTIVE `check_setup()` that pings
  `getMe` to validate the token without spending a message.
- Wired into orchestrator (construct/start/stop/fire-on-motion with photo when
  `telegram.send_photo:true`, status block) + routes `/api/telegram/{test,check}`
  + `config.py` DEFAULTS `telegram:` + `config.yaml` commented block + dashboard
  card (marked RECOMMENDED) with Check-setup/Send-test + JS mirrors + `.badge-best` CSS.
- Setup path for users: @BotFather /newbot → token; Start the bot; chat_id from
  api.telegram.org/bot<TOKEN>/getUpdates.
- Verified: py_compile + node --check OK; stub-Telegram probe PASSED (getMe ok,
  sendMessage form post, sendPhoto multipart contained real JPEG SOI \xff\xd8\xff,
  counters incremented); full-app boot probe PASSED (/api/status exposes telegram
  block, /api/telegram/check reachable, whatsapp untouched). Tarball rebuilt with
  telegram.py + config block confirmed inside.

### Session: FIXED blank/unstyled page + dead controls + mail diagnosis
- **ROOT CAUSE of broken page/controls:** `templates/index.html` referenced
  CSS/JS via `{{ url_for('static', ...) }}`, but the dashboard route uses
  `send_file` (raw bytes, NO Jinja rendering). Under the vendored shim (and any
  setup where the template isn't rendered) the browser received LITERAL `{{ }}`
  → `/static/...` 404'd → unstyled page + every button dead. **FIX:** replaced
  both `{{ url_for(...) }}` tags with hardcoded `/static/css/style.css` and
  `/static/js/dashboard.js` (valid under BOTH real Flask and the shim).
- **`flask/__init__.py` shim hardening:** added explicit
  `mimetypes.add_type('.js'->text/javascript, '.css'->text/css)` so assets
  always serve with correct MIME; tidied `_dispatch` 405 branch.
- **Verified live (urllib, since curl absent in sandbox):** dashboard 200, NO
  literal `{{ }}`, CSS=`text/css`, JS=`text/javascript`, and ALL controls —
  snapshot, mode armed/off, continuous+motion record toggles, hot-reload — HTTP
  200; unauthenticated → 401. 11/12 (the 1 miss = `/api/email/check` timing out
  reaching gmail from this OFFLINE sandbox; not a code fault).
- **Email PROVEN end-to-end** against a local stub SMTP (smtpd on :2525):
  `check_connection()` succeeded and a real multipart message with a JPEG
  attachment was delivered (Subject/From/To/image-jpeg all correct). Note: mail
  stays SILENT until `email.enabled:true` + credentials are set in config.yaml.
- Rebuilt `cctv-project.tar.gz` (63 entries) bundling all fixes for Pi transfer.sal msg), and raw-socket traversal guard (no config leak). Restored
  `stream.port: 8080`.

- 2026-12-14 14:34 UTC: write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write cctv/config.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write zani.md; write README.md; delete cctv/_compat/miniflask.py

- 2026-12-14 16:06 UTC: write cctv/core/emailer.py; write cctv/core/emailer.py; write cctv/web/routes.py; write cctv/web/static/css/style.css; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js; write deploy/README-remote-access.md; write deploy/setup-cloudflare-tunnel.sh; write README.md; write README.md; write README.md; write flask/__init__.py; write cctv/core/emailer.py; write zani.md

- 2026-12-15 12:22 UTC: write cctv/web/templates/index.html; write cctv/web/templates/index.html; write flask/__init__.py; write flask/__init__.py; write zani.md

- 2026-12-15 12:30 UTC: write README.md; write config.yaml

- 2026-12-15 12:34 UTC: create_file _shot_view.png; write README.md; write cctv/web/templates/index.html

- 2026-12-15 13:21 UTC: write deploy/README-remote-access.md; delete _shot_view.png; write zani.md

- 2026-12-15 13:49 UTC: create_file _tmp_tailscale_shot.png; delete _tmp_tailscale_shot.png

- 2026-12-15 14:06 UTC: write deploy/README-remote-access.md

### Session: AUTOSTART (boot persistence)
- Reworked `deploy/cctv.service` to use `__CCTV_USER__` / `__CCTV_DIR__`
  placeholders (was hardcoded `/home/pi/CCTV` + `User=pi`), dropped the bogus
  `Documentation=` path, kept `Restart=always` + a 3 s `ExecStartPre` camera-settle delay.
- NEW `deploy/install-service.sh` (executable, bash-n validated): resolves the
  repo root from its own location, substitutes the invoking user + real path
  into the unit via sed, writes `/etc/systemd/system/cctv.service`, daemon-
  reloads, enables, restarts, sleeps, and asserts `is-active` (dumping recent
  journal on failure). Prints management cheatsheet + dashboard URL.
- README "Running as a service" renamed → "Start automatically on boot",
  leads with `./deploy/install-service.sh`, keeps a collapsible manual path.
- Verified: `bash -n` clean; placeholder substitution renders a valid unit.

- 2026-12-15 15:14 UTC: write deploy/cctv.service; write deploy/install-service.sh; write deploy/cctv.service; write README.md; write zani.md

- 2026-12-15 15:21 UTC: write README.md

- 2026-12-16 07:40 UTC: create_file _shot_view.png; write cctv/core/whatsapp.py; write cctv/config.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/web/routes.py; write config.yaml; write config.yaml; write cctv/config.py; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js; write cctv/web/static/js/dashboard.js; delete _shot_view.png; write README.md; write README.md; write zani.md; write zani.md

- 2026-12-16 08:41 UTC: create_file _shot_view.png; delete _shot_view.png

- 2026-12-16 08:48 UTC: create_file _shot_view.png; write deploy/README-remote-access.md; write config.yaml; delete _shot_view.png; write zani.md

- 2026-12-16 08:49 UTC: create_file cf_screen.png

- 2026-12-16 09:17 UTC: create_file cf_wa_screenshot.png; write cctv/core/telegram.py; write cctv/config.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/web/routes.py; write config.yaml; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js; write cctv/web/static/js/dashboard.js; write cctv/web/static/css/style.css; write zani.md

- 2026-12-16 10:01 UTC: create_file cf_tunnel_shot.png

- 2026-12-16 10:10 UTC: write deploy/README-remote-access.md; write zani.md

- 2026-12-16 10:15 UTC: create_file cf_screen.png; delete cf_screen.png

- 2026-12-16 10:21 UTC: write deploy/README-remote-access.md; write zani.md

- 2026-12-16 10:28 UTC: create_file _diag_nslook.png; delete _diag_nslook.png

- 2026-12-16 10:50 UTC: write cctv/core/telegram.py; write cctv/web/routes.py; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js

- 2026-12-16 12:12 UTC: create_file tg_debug_view.png; write cctv/core/telegram.py; create_file telegram.py; delete tg_debug_view.png

- 2026-12-16 12:38 UTC: create_file _shot_view.png

- 2026-12-16 12:53 UTC: write cctv/core/telegram.py; write cctv/config.py; delete telegram.py; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js; write cctv/web/static/js/dashboard.js; write zani.md

- 2026-12-16 13:10 UTC: create_file _attached_view.png; delete _attached_view.png

- 2026-12-16 13:15 UTC: create_file _gen_handbook.py; create_file CCTV_System_Handbook.docx; create_file CCTV_System_Handbook.pdf

- 2026-12-20 07:09 UTC: create_file _cam_check.png

- 2026-12-20 14:06 UTC: create_file _diag_attach.png; write tools/raw_capture.py; delete _diag_attach.png

- 2026-12-20 14:23 UTC: write cctv/core/camera.py

- 2026-12-22 10:47 UTC: create_file _latest_cam.png

- 2026-12-22 10:49 UTC: create_file _view_now.png; write cctv/core/camera.py

- 2026-12-22 10:52 UTC: write cctv/core/camera.py

- 2026-12-22 10:54 UTC: create_file _inspect_center.png; delete _inspect_center.png

- 2026-12-22 13:13 UTC: create_file _ui_req.png; write cctv/config.py; write cctv/config.py; write cctv/_compat/mini_yaml.py; write cctv/config.py; write cctv/_compat/mini_yaml.py; write cctv/config.py; write cctv/web/routes.py; write cctv/web/routes.py; write cctv/web/routes.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write flask/__init__.py; write cctv/web/templates/index.html; write cctv/web/static/js/dashboard.js; write cctv/web/static/js/dashboard.js; write cctv/web/static/css/style.css; write zani.md

- 2026-12-22 13:49 UTC: create_file _ui_current.png; write cctv/web/static/css/style.css; write cctv/web/templates/index.html; write cctv/web/templates/index.html; delete _ui_current.png

### Session: motion-threshold tuning from real readings
- Mined the operator's pasted production logs (19 motion events) plus the local
  `storage/events.db`. Found two distinct populations:
  - **Lighting-flicker "storms"** — 100-346 fragmented regions, spurious peak
    27-87% (auto-exposure hunting / IR shifts on the NoIR IMX219). FALSE alarms.
  - **Localised real motion** — ≤100 compact regions, peak 1-9%. TRUE events.
- Tuned `config.yaml` `motion:` accordingly (each value justified inline):
  `threshold 25→40` (reject gradual illumination drift),
  `min_area_percent 0.8→1.5` (dissolve the tiny scattered storm blobs),
  `cooldown_seconds 30→45` (merge rapid re-triggers in one intrusion),
  `warmup_frames 30→40` (let auto-exposure settle before judging).
- Validated the edited file parses through `load_config` and yields the intended
  values. NOTE: offline Monte-Carlo replay of storm suppression is UNRELIABLE
  (MOG2 merges adjacent motion into large contours, so blob-size heuristics
  undercount) — therefore no fabricated "% reduction" figure is claimed; the
  change is directional and must be confirmed against the Pi's live event log.
- Guidance baked into config comments: if real motion is MISSED, ease threshold
  toward 32 (keep min_area high); if storms persist, raise min_area toward 2.0.
- ENV GOTCHA: the run_python sandbox can hold a STALE mirror of config.yaml —
  trust `read_file` (authoritative project file) over a sandbox-side load.

- 2026-12-22 13:55 UTC: write config.yaml; write zani.md

- 2026-12-22 14:05 UTC: create_file _wa_notavail.png

- 2026-12-22 14:27 UTC: create_file cctv-project.tar.gz.base64.txt

- 2026-12-22 14:36 UTC: create_file _attached_latest.png

- 2026-12-22 14:41 UTC: create_file _last_question_img.png

- 2026-12-22 14:44 UTC: delete _attached_latest.png; delete _cam_check.png; delete _last_question_img.png; delete _latest_cam.png; delete _shot_view.png; delete _ui_req.png; delete _view_now.png; delete _wa_notavail.png; delete _smoke_config.yaml; delete _smoke_config.yaml.bak; delete _gen_handbook.py; delete cf_tunnel_shot.png; delete cf_wa_screenshot.png; delete nslookup_image.png; delete cctv-project.tar.gz; delete cctv-project.tar.gz.base64.txt; write .gitignore

- 2026-12-23 12:16 UTC: write push-to-github.ps1

- 2026-12-23 12:52 UTC: write README.md

- 2026-12-23 14:43 UTC: write README.md

- 2026-12-23 14:49 UTC: write README.md

- 2026-12-23 14:58 UTC: create_file _shot_view.png

- 2026-12-23 15:34 UTC: create_file _last.png

- 2026-12-23 15:35 UTC: create_file _probe.png; create_file _wb_boosted.png; create_file _salvage_gray.png; create_file _wb_grayworld.png

- 2026-12-23 15:52 UTC: create_file _prev_raw.png; create_file _prev_live.png; write config.yaml; write cctv/core/camera.py

- 2026-12-23 15:57 UTC: write config.yaml

- 2026-12-23 16:07 UTC: write cctv/core/tracker.py; write cctv/config.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write cctv/orchestrator.py; write config.yaml; write zani.md
