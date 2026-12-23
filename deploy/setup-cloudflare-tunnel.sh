#!/usr/bin/env bash
#
# Interactive Cloudflare Tunnel installer for the Pi CCTV dashboard.
# Exposes http://localhost:8080 over a free, auto-HTTPS Cloudflare hostname.
#
set -euo pipefail

PORT="${CCTV_PORT:-8080}"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

need_cmd() { command -v "$1" >/dev/null 2>&1; }

say "Detecting CPU architecture…"
ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) PKG="cloudflared-linux-arm64.deb" ;;
  armv7l|armhf)  PKG="cloudflared-linux-arm.deb"   ;;
  x86_64)        PKG="cloudflared-linux-amd64.deb" ;;
  *) die "Unsupported architecture: $ARCH" ;;
esac
say "Architecture '$ARCH' → package $PKG"

if ! need_cmd cloudflared; then
  say "Downloading cloudflared ($PKG)…"
  TMP_DEB="$(mktemp --suffix=.deb)"
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/$PKG" -o "$TMP_DEB"
  say "Installing…"
  sudo dpkg -i "$TMP_DEB" || sudo apt-get -fy install
  rm -f "$TMP_DEB"
else
  say "cloudflared already installed ($(cloudflared --version 2>/dev/null | head -1))"
fi

need_cmd cloudflared || die "cloudflared installation failed."

cat <<EOF

----------------------------------------------------------------------
Next you'll authenticate with Cloudflare. A URL will be printed — open
it in any browser, log in, and pick the domain you want to use.
----------------------------------------------------------------------
EOF
read -rp "Press ENTER to run 'cloudflared tunnel login'…" _
cloudflared tunnel login

read -rp "Tunnel name [cctv]: " TUNNEL_NAME
TUNNEL_NAME="${TUNNEL_NAME:-cctv}"
if ! cloudflared tunnel list 2>/dev/null | grep -q "$TUNNEL_NAME"; then
  say "Creating tunnel '$TUNNEL_NAME'…"
  cloudflared tunnel create "$TUNNEL_NAME"
else
  warn "Tunnel '$TUNNEL_NAME' already exists — reusing it."
fi

read -rp "Hostname to expose (e.g. cctv.example.com): " HOSTNAME
[ -n "${HOSTNAME:-}" ] || die "A hostname is required."

say "Routing $HOSTNAME → tunnel $TUNNEL_NAME…"
cloudflared tunnel route dns "$TUNNEL_NAME" "$HOSTNAME" || warn "DNS route may already exist."

CRED_FILE="$HOME/.cloudflared/$(cloudflared tunnel list 2>/dev/null | awk -v n="$TUNNEL_NAME" '$0~n{print $1; exit}').json"
CFG_DIR="$HOME/.cloudflared"
mkdir -p "$CFG_DIR"
CONFIG_FILE="$CFG_DIR/config.yml"
say "Writing connector config to $CONFIG_FILE"
cat > "$CONFIG_FILE" <<EOF
tunnel: $TUNNEL_NAME
credentials-file: $CRED_FILE
ingress:
  - hostname: $HOSTNAME
    service: http://localhost:$PORT
  - service: http_status:404
EOF

say "Testing the tunnel for 8 seconds… (Ctrl+C to stop sooner)"
( cloudflared tunnel run "$TUNNEL_NAME" & ) ; RUNPID=$! ; sleep 8 ; kill $RUNPID 2>/dev/null || true

read -rp "Install as a systemd service to start on boot? [y/N]: " INSTALL_SVC
if [[ "${INSTALL_SVC,,}" == "y" ]]; then
  sudo cloudflared service install
  sudo systemctl enable --now cloudflared
  say "cloudflared service enabled."
fi

cat <<EOF

======================================================================
✅  Done!

    Local app : http://localhost:$PORT
    Public URL: https://$HOSTNAME

Give DNS a minute to propagate, then open the public URL from anywhere.
Tip: put Cloudflare Access in front of the hostname for an extra login.
======================================================================
EOF
