#!/usr/bin/env bash
#
# One-shot autostart installer for the Pi CCTV app.
# Copies deploy/cctv.service into systemd, substituting YOUR user + the real
# project path, then enables + starts it and confirms it stayed up.
#
# Usage:  ./deploy/install-service.sh        (run from anywhere; it finds the repo root)
#
set -euo pipefail

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m ✓ \033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m [!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m [x]\033[0m %s\n' "$*" >&2; exit 1; }

# Resolve the repository root (parent of this script's dir), so it works
# regardless of where the project was unpacked (/home/pi/CCTV, ~/cctv, ...).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

SERVICE_TEMPLATE="$REPO_ROOT/deploy/cctv.service"
TARGET="/etc/systemd/system/cctv.service"
UNIT_BASENAME="$(basename "$TARGET" .service)"

[ -f "$SERVICE_TEMPLATE" ] || die "Cannot find $SERVICE_TEMPLATE — run from the project checkout."
[ -f "$REPO_ROOT/main.py" ] || die "Cannot find main.py under $REPO_ROOT — is this the project root?"
command -v systemctl >/dev/null 2>&1 || die "systemd not detected — this installer targets Raspberry Pi OS / Debian."

CURRENT_USER="$(id -un)"
say "Installing CCTV autostart"
echo "    project dir : $REPO_ROOT"
echo "    run as user : $CURRENT_USER"
echo "    service     : $UNIT_BASENAME"

# Sanity: the user we're installing for should be able to traverse the path.
if ! sudo -u "$CURRENT_USER" test -r "$REPO_ROOT/main.py"; then
  warn "User '$CURRENT_USER' may not be able to read $REPO_ROOT — continuing anyway,"
  warn "but if the service fails with Permission denied, check ownership:"
  warn "    sudo chown -R $CURRENT_USER:$CURRENT_USER \"$REPO_ROOT\""
fi

say "Rendering unit with real paths → $TARGET"
sed -e "s#__CCTV_USER__#$CURRENT_USER#g" \
    -e "s#__CCTV_DIR__#$REPO_ROOT#g" \
    "$SERVICE_TEMPLATE" | sudo tee "$TARGET" >/dev/null
ok "Wrote $TARGET"

say "Enabling + starting the service"
sudo systemctl daemon-reload
sudo systemctl enable "$UNIT_BASENAME" >/dev/null 2>&1 || true
sudo systemctl restart "$UNIT_BASENAME"

# Give it a moment, then verify it actually stayed up.
sleep 3
if systemctl is-active --quiet "$UNIT_BASENAME"; then
  ok "Service is ACTIVE and set to start on boot."
else
  warn "Service did not report active yet. Recent logs:"
  sudo journalctl -u "$UNIT_BASENAME" -n 20 --no-pager || true
  die  "Bring-up failed — see logs above (often: camera busy, missing deps, or bad config.yaml)."
fi

IP_HINT="$(hostname -I 2>/dev/null | awk '{print $1}')"
cat <<EOF

======================================================================
✅  Autostart configured.

    Manage it with:
      sudo systemctl status  $UNIT_BASENAME     # is it running?
      sudo systemctl restart $UNIT_BASENAME     # apply config changes
      sudo systemctl stop    $UNIT_BASENAME     # stop
      sudo systemctl disable $UNIT_BASENAME     # remove from boot
      journalctl -u $UNIT_BASENAME -f           # live logs

    Dashboard:  http://${IP_HINT:-<pi-ip>}:$(grep -E '^[[:space:]]*port:' "$REPO_ROOT/config.yaml" | head -1 | tr -dc '0-9' || echo 8080)

    It will now start automatically every time the Pi boots.
======================================================================
EOF
