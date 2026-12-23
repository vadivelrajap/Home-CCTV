# View your CCTV from anywhere 🌍

Three safe ways to reach the dashboard when you're away from home, ranked by
recommendation. **Never expose port 8080 to the open internet without one of
these** — the built-in Basic Auth alone is not enough protection.

> ⚠️ First, regardless of method: open `config.yaml` and set a strong
> `stream.password`, and keep `stream.auth_enabled: true`.

---

## ✅ Option 1 — Cloudflare Tunnel (recommended)

Free, encrypted, no router/firewall changes, survives dynamic IPs, and gives
you HTTPS automatically. Works even behind CGNAT/mobile networks.

An installer is included:

```bash
chmod +x deploy/setup-cloudflare-tunnel.sh
./deploy/setup-cloudflare-tunnel.sh
```

It will detect your CPU (arm64/armv7), install `cloudflared`, walk you through
`tunnel login` / `tunnel create`, register a hostname, and optionally install a
systemd service so the tunnel starts on boot.

Or manually:

```bash
# 1. Install (Pi 4 64-bit OS)
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb -o cf.deb
sudo dpkg -i cf.deb

# 2. Authenticate (opens a browser link) and create a tunnel
cloudflared tunnel login
cloudflared tunnel create cctv

# 3. Point a hostname at the local dashboard
cloudflared tunnel route dns cctv cctv.example.com

# 4. Run it
cloudflared tunnel run --url http://localhost:8080 cctv
```

Then visit `https://cctv.example.com` from anywhere. Add **Cloudflare Access**
(a free identity gate in front of the URL) for an extra login layer.

### ❗ Troubleshooting: tunnel connects but the page won't load (502/Bad Gateway)

Symptom: `journalctl -u cloudflared` shows `Registered tunnel connection` ×4
(the connector is HEALTHY), yet `https://cctv.example.com` spins or errors.

**Cause seen in the field — wrong origin scheme.** The dashboard ingress was
saved as `https://localhost:8080`, but this app serves plain **HTTP** locally.
Watch the journal for the active config line:

```
INF Updated to new configuration config="{... \"service\":\"https://localhost:8080\" ...}"
                                                              ^^^^^ WRONG
```

Fix in the Zero-Trust dashboard → Networks → Tunnels → your tunnel →
**Public Hostname** → Edit → set **Service = `HTTP`** and URL `localhost:8080`
(NOT `https://`). Save. Within seconds the journal shows a new config version
with `\"service\":\"http://localhost:8080\"` and the site springs to life.

### ❗ Troubleshooting: `ERR_NAME_NOT_RESOLVED` (IP address could not be found)

Symptom: browser says the server's IP can't be found, even though
`journalctl -u cloudflared` shows 4× `Registered tunnel connection`.

**This is a DNS problem, not a tunnel problem.** The connector is up, but no
public DNS record maps `cctv.example.com` to Cloudflare. Fix by ensuring BOTH:

1. **Public Hostname is published** — Zero-Trust dashboard → Networks →
   Tunnels → your tunnel → **Public Hostname** tab. A row must map
   `cctv.example.com` → `http://localhost:8080`. Adding it here makes
   Cloudflare auto-create the DNS record. If the tab is empty, add it.
2. **Domain's nameservers point at Cloudflare** — dash.cloudflare.com → your
   domain → it must show **Active**. If it says "Pending nameserver update",
   Cloudflare isn't authoritative yet, so no record you create will resolve.
   At your registrar, set NS to the two Cloudflare nameservers shown there and
   wait for activation (minutes–hours).

Verify the record exists (should return Cloudflare IPs like 104.x / 172.x):

```bash
dig +short cctv.example.com        # Linux/macOS
nslookup cctv.example.com          # Windows
```

Empty output = record missing → publish the Public Hostname (step 1) and/or
finish nameserver cutover (step 2). Records appear within ~1–2 min once the
zone is Active.

Confirm the app itself answers locally first (rules out the app being down):

```bash
curl -su admin:YOURPASS http://localhost:8080/api/status | head -c 80
```

Then re-test the public URL in an incognito/private window (browsers cache
aggressively). Allow ~60 s for any freshly-created DNS record to propagate.

### ❗ Troubleshooting: `ERR Failed to write the certificate`

Symptom: after you authorise in the browser, the Pi prints
`Waiting for login…` for minutes, then:

```
ERR Failed to write the certificate.
error="Failed to fetch resource"
```

This means the login **worked**, but the Pi could not download/save
`~/.cloudflared/cert.pem`. Causes, in order of likelihood:

1. **Wrong system clock (very common on a fresh Pi).** TLS fails if the date
   is off by months/years. Fix and re-sync:
   ```bash
   timedatectl                      # check the date/year
   sudo timedatectl set-ntp true
   sleep 5 && timedatectl           # confirm it corrected itself
   ```
2. **Network/DNS blip.** Confirm outbound HTTPS works:
   ```bash
   ping -c2 1.1.1.1
   curl -sS https://www.cloudflare.com >/dev/null && echo NET_OK || echo NET_FAIL
   ```
3. **Missing/unwritable dir.** Create it explicitly:
   ```bash
   mkdir -p ~/.cloudflared
   ```

Then retry with verbose logging so the real error surfaces:

```bash
cloudflared tunnel login --loglevel debug
ls -la ~/.cloudflared/cert.pem && echo CERT_SAVED
```

**Manual fallback — getting `cert.pem` onto the Pi:**

Authorise in the browser regardless — Cloudflare downloads `cert.pem` to
whatever device the browser ran on. Now move it to the Pi. Three ways:

**A. Same-machine case (browser was the Pi's own desktop):**
```bash
mkdir -p ~/.cloudflared
mv ~/Downloads/cert.pem ~/.cloudflared/cert.pem
chmod 600 ~/.cloudflared/cert.pem
```

**B. From another computer via classic scp** (Windows PowerShell / macOS / Linux):
```bash
scp ~/Downloads/cert.pem pi@<PI_LAN_IP>:/tmp/cert.pem
ssh pi@<PI_LAN_IP>
mkdir -p ~/.cloudflared
mv /tmp/cert.pem ~/.cloudflared/cert.pem
chmod 600 ~/.cloudflared/cert.pem
```

**C. Over Tailscale (recommended — you already have it):**
Enable Tailscale SSH once on the Pi:
```bash
sudo tailscale up --ssh
```
Then from your other device (also logged into the same Tailnet):
```bash
tailscale file cp ~/Downloads/cert.pem <pi-tailscale-name>:
# on the Pi afterwards:
mkdir -p ~/.cloudflared
mv ~/cert.pem ~/.cloudflared/cert.pem
chmod 600 ~/.cloudflared/cert.pem
```
(`tailscale file cp` drops incoming transfers into your home dir.)

**Verify it landed correctly:**
```bash
ls -la ~/.cloudflared/cert.pem          # expect: -rw------- ... ~2KB
openssl x509 -in ~/.cloudflared/cert.pem -noout -subject 2>/dev/null \
  && echo VALID_CERT || cat ~/.cloudflared/cert.pem   # PEM text is fine too
```

Continue with `tunnel create` / `route dns` / `run` once the cert verifies.

---

## 🔒 Option 2 — Tailscale (most private)

Creates a private WireGuard mesh between your devices. Nothing is publicly
reachable — only machines you authorise can see the Pi.

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
tailscale ip -4        # note the 100.x.y.z address
```

Install Tailscale on your phone/laptop, sign in with the same account, then
browse to `http://100.x.y.z:8080`. Done — no ports opened, no domain needed.

### 🏷️ Give it a memorable name (MagicDNS)

Stop memorising `100.x.y.z`. Turn on MagicDNS and reach the Pi by name:

1. Open the Tailscale admin console → **DNS** tab:
   https://login.tailscale.com/admin/dns
2. Click **Enable MagicDNS** (one toggle).
3. Optional — rename the Pi to something nicer than `raspberrypi`:
   - Admin console → **Machines** → click the Pi → ⋯ menu → **Edit machine name**
   - e.g. set it to `cctv`
4. Browse to:
   ```
   http://cctv:8080                 ← short name (usually works)
   http://cctv.<tailnet>.ts.net:8080  ← full form, always works
   ```
   Find `<tailnet>` on the DNS page (looks like `tail1234ab.ts.net`).

Any device signed into your Tailnet resolves the name automatically —
phones, laptops, tablets. Still fully private: nobody outside your Tailnet
can resolve or reach it.

> 💡 Pair it with the WhatsApp alerts: set
> `stream.public_base_url: http://cctv.<tailnet>.ts.net:8080` in
> `config.yaml` and the motion texts carry a tap-to-open live link that works
> from your phone wherever you are.

---

## ⚠️ Option 3 — Router port-forwarding (least recommended)

Forward an external port (e.g. 8443) → Pi's `8080`, and use Dynamic DNS if
your ISP IP changes. Because this punches a hole in your firewall:

- Put the app behind a reverse proxy (nginx/Caddy) that terminates **HTTPS**.
- Consider restricting by source IP.
- Keep the Pi OS and this app updated.

Only choose this if you already manage TLS certificates and hardening.

---

### Quick comparison

| Method                | Public exposure | Needs domain | Encryption | Difficulty |
|-----------------------|-----------------|--------------|------------|------------|
| Cloudflare Tunnel     | Via CF edge     | Free subdomain OK | Auto HTTPS | Easy |
| Tailscale             | None (private)  | No           | WireGuard  | Easiest    |
| Port forwarding       | Direct          | DDNS         | DIY        | Harder     |

After any setup, confirm locally first: `curl -u admin:YOURPASS http://localhost:8080/api/status`.
