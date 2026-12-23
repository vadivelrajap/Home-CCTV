# 📷 Raspberry Pi CCTV

A complete self-hosted CCTV system for a **Raspberry Pi 4 + Pi Camera**
(libcamera/`picamera2`). Features live MJPEG streaming, motion-triggered
recording, snapshots, weekly schedules, email alerts and automatic storage
housekeeping — all controlled from a clean web dashboard.

---

## Features

| Feature | Details |
|---|---|
| 🔴 Live view | Low-latency MJPEG stream in the browser |
| 🎥 Recording | Continuous segmented MP4s **and** motion clips with 3 s pre-roll |
| 👁 Motion detection | Background subtraction, tunable sensitivity, ignore-zones, cooldown |
| 📸 Snapshots | Manual button, timed intervals, automatic shot on every motion event |
| ⏰ Schedules | Weekly windows (arm/disarm/record) with midnight wrapping |
| ✉️ Email alerts | Rate-limited alerts with snapshot attachment + daily digest |
| 💾 Storage care | Rolling GB cap + age retention, oldest-first deletion |
| 🖥 Dashboard | Status, controls, media library, event timeline |

---

## Hardware setup

1. Connect the ribbon cable to the **CAMERA/DISPLAY port labelled CAMERA**
   on the Pi 4 (blue side facing the Ethernet ports).
2. Enable the camera interface:
   ```bash
   sudo raspi-config   # Interface Options → Legacy Camera OFF (we use libcamera)
   ```
3. Verify: `libcamera-hello --timeout 3000`

## Getting the code onto the Pi (from GitHub)

The project lives at `https://github.com/vadivelrajap/Home-CCTV.git`.
Clone it straight onto the Pi:

```bash
sudo apt update
sudo apt install -y git
git clone https://github.com/vadivelrajap/Home-CCTV.git ~/CCTV
cd ~/CCTV
```

Later, to pull the newest code after any update:

```bash
cd ~/CCTV
git pull
sudo systemctl restart cctv   # if the service is installed
```

> First-time git user? Set your identity once:
> `git config --global user.name "Your Name"` and
> `git config --global user.email "you@example.com"`.
> Cloning a **public** repo needs no login; a **private** repo will prompt
> for your GitHub username + a Personal Access Token (as the password).

**Seeing `fatal: Unable to read current working directory`?** Your shell is
standing in a folder that was deleted/replaced underneath it (often after a
`tar` extract or `rm`). Reset to a valid directory first, then clone:

```bash
cd ~                 # step out of the broken directory
rm -rf ~/CCTV        # remove the stale folder
git clone https://github.com/vadivelrajap/Home-CCTV.git ~/CCTV
cd ~/CCTV
```

If it persists, open a **fresh terminal**/SSH session and retry — a new shell
starts in a clean `$HOME` with no stale state.

## Software installation (on the Pi)

```bash
sudo apt update
sudo apt install -y python3-opencv python3-picamera2 python3-flask python3-yaml
cd ~/CCTV
python3 main.py
```

Then open **http://\<pi-ip\>:8080** (default login `admin` / `changeme` —
change it in `config.yaml`!).

> Tip: `pip install opencv-python` wheels generally **don't** talk to
> libcamera properly — stick with the apt packages above.

> Note on the bundled `flask/` folder and `cctv/_compat/`: these are
> **offline fallbacks only**. They let the app boot in network-less
> environments (CI/dev boxes) when the real `flask`/`PyYAML` aren't
> installed. On your Pi, installing the genuine packages (above) makes them
> take precedence — the fallbacks are simply never used.

### Try it without a camera first

Set `camera.device: test` in `config.yaml` — a synthetic feed with periodic
movement exercises the entire pipeline (great for checking email alerts).

## Configuration

Everything lives in **`config.yaml`** (comments document every option):

- `camera.*` — resolution, FPS, flips, device selection (`picam` / `usb:0` / `test`)
- `motion.*` — threshold, min blob size, cooldown, ignore rectangles
- `recording.*` — segment length, post-motion tail, hourly clip cap
- `snapshots.*` — timed-interval shots, timestamp overlay
- `schedules:` — list of weekly windows, e.g.
  ```yaml
  schedules:
    - id: night-watch
      days: []            # every day
      start: "22:00"
      end: "06:00"
      actions: { mode: armed }
    - id: shop-hours
      days: [0,1,2,3,4]
      start: "08:00"
      end: "19:00"
      actions: { record_continuous: true }
  ```
- `email.*` — SMTP credentials, recipients, rate limit, daily-digest time
- `storage.*` — `max_gb` budget and `retain_days`
- `stream.*` — port + Basic-auth credentials

Press **⟳ Reload config.yaml** in Settings to apply most changes live.

### Email not sending?
Almost always authentication or TLS. In **Settings → Email alerts** click
**🔍 Check connection** — it probes TCP/TLS/login and prints the exact problem.

> 💬 **Don't want to fight Gmail?** Skip email entirely and get **WhatsApp
> alerts** instead — see the next section. It's far simpler.

### WhatsApp alerts (recommended — easiest)
Uses the free **CallMeBot** gateway: a plain HTTPS request, no Meta/Facebook
Business account, no extra Python packages. Text messages only (the free tier
can't send the photo, so the alert includes a link to your live feed).

**One-time setup (~2 minutes):**
1. On your phone, save this contact: **+34 644 51 95 23** (that's CallMeBot).
2. In WhatsApp, send that contact exactly:
   ```
   I allow callmebot to send me messages
   ```
3. You get an instant reply containing your personal **APIKEY** (some digits).
4. Edit `config.yaml`:
   ```yaml
   whatsapp:
     enabled: true
     phone_number: "14155552671"   # YOUR number, international format, digits only
     apikey: "123456789"           # the digits from step 3
   ```
5. Dashboard → ⚙️ Settings → **⟳ Reload config.yaml** → **📲 Send test message**.

Watch your phone — a "🚨 CCTV motion detected" text arrives on movement.
Rate-limited by `whatsapp.min_interval_minutes` so a busy scene can't spam you.

Tip: set `stream.public_base_url` (e.g. your Cloudflare/Tailscale URL) and the
alert text gains a tap-to-open **live view** link.

#### Step-by-step: getting a Gmail "App Password"

An **App Password** is a special 16-character password Google generates for one
app/device. It is **different from your normal Gmail password** and lets this
program sign in securely. You need Google's extra security ("2-Step
Verification", i.e. phone verification) turned ON first.

1. Sign in to your Google Account at <https://myaccount.google.com>.
2. Left menu → **Security**.
3. Under **How you sign in to Google**, turn ON **2-Step Verification** and
   finish the phone prompt (skip this if it already says "On").
4. Now open <https://myaccount.google.com/apppasswords>
   (or Security → search "**App passwords**").
5. Type a name like `cctv` and click **Create**.
6. Google shows a **16-letter code** (looks like `abcd efgh ijkl mnop`).
   Copy it — spaces don't matter.
7. Put that code in `config.yaml`:

   ```yaml
   email:
     enabled: true
     smtp_server: smtp.gmail.com
     smtp_port: 587
     use_tls: true
     username: "you@gmail.com"            # your full Gmail address
     password: "abcdefghijklmnop"         # the 16-char App Password (spaces ok)
     sender: ""
     recipients: ["you@gmail.com"]        # who receives the alerts
   ```

8. Restart the service (or press **⟳ Reload config.yaml** on the dashboard).
9. Back on the dashboard → **Settings → Email alerts** → click
   **🔍 Check connection**, then **✉️ Send test email**.

#### Seeing *"The setting you are looking for is not available for your account"*?

That Google error page appears when App Passwords aren't unlocked yet. Causes:

- **2-Step Verification is OFF** (most common). Switch it on first at
  <https://myaccount.google.com/signinoptions/two-step-verification>, then
  reopen the App Passwords link.
- **Work/school (Workspace) account** — your admin must allow App Passwords;
  easiest workaround is to use a personal `@gmail.com` account.
- **Supervised child account (Family Link)** or **Advanced Protection
  Program** — App Passwords are not offered; use a different account.

#### Easier alternative: Outlook / Hotmail (no 2FA dance)

Microsoft accounts typically accept your **normal password** for SMTP:

```yaml
email:
  enabled: true
  smtp_server: smtp.office365.com
  smtp_port: 587
  use_tls: true
  username: "you@outlook.com"
  password: "<your normal outlook password>"
  recipients: ["you@outlook.com"]
```

Other common fixes:

- Fill `email.recipients` and set `email.enabled: true`, then **Reload config**.
- Port `465` uses implicit SSL automatically; `587` uses STARTTLS.
- Watch the result box / `logs/cctv.log` for the precise error.

## Getting the code onto the Pi (from GitHub)

Clone the repository, then install dependencies and run:

```bash
sudo apt update
sudo apt install -y git
git clone https://github.com/vadivelrajap/Home-CCTV.git ~/CCTV
cd ~/CCTV
sudo apt install -y python3-opencv python3-picamera2 python3-flask python3-yaml
python3 main.py
```

Later, pull updates with `cd ~/CCTV && git pull` and restart the app/service.

Notes:

- **Public repo** → no login needed. **Private repo** → GitHub no longer accepts
  your account *password* for git over HTTPS. Enter your GitHub **username**, and
  for the password paste a **Personal Access Token** (github.com → Settings →
  Developer settings → Personal access tokens → Tokens (classic) → Generate,
  tick the `repo` scope). Using your normal password fails with
  `Invalid username or token. Password authentication is not supported`.
- If you see `fatal: Unable to read current working directory`, your shell is
  sitting in a folder that was deleted. Recover with:

  ```bash
  cd ~
  rm -rf ~/CCTV
  git clone https://github.com/vadivelrajap/Home-CCTV.git ~/CCTV
  ```

  (or just close the terminal and open a fresh SSH session, then clone).

## Start automatically on boot (autostart)

Easiest — run the included installer from the project folder. It fills in your
username and the real install path, registers the service with systemd, starts
it, and confirms it stayed up:

```bash
cd ~/cctv/CCTV                  # or wherever you extracted the project
bash deploy/install-service.sh
```

Running it through `bash` avoids the common `Permission denied` error that
happens when the script loses its execute-permission after being copied to the
Pi (via scp/USB/git). If you'd rather run `./deploy/install-service.sh`
directly, restore the bit once with `chmod +x deploy/install-service.sh`.

That's it — the CCTV app now launches by itself every time the Pi boots.

Handy commands afterwards:

```bash
sudo systemctl status cctv      # is it running?
sudo systemctl restart cctv     # restart (after editing config.yaml)
sudo systemctl stop cctv        # stop
sudo systemctl disable cctv     # remove from boot
journalctl -u cctv -f           # watch live logs
```

<details><summary>Prefer to install the service manually?</summary>

```bash
sudo cp deploy/cctv.service /etc/systemd/system/
# Replace the placeholders with your user + absolute project path:
sudo sed -i "s#__CCTV_USER__#$USER#g; s#__CCTV_DIR__#$PWD#g" /etc/systemd/system/cctv.service
sudo systemctl daemon-reload
sudo systemctl enable --now cctv
journalctl -u cctv -f
```

</details>

## Web API quick reference

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/stream.mjpeg` | MJPEG live stream |
| GET | `/snapshot.jpg` | Current frame as JPEG |
| POST | `/api/snapshot` | Persist a snapshot |
| POST | `/api/mode/{armed\|disarmed\|recording}` | Set manual mode |
| POST | `/api/recording/{continuous\|motion}/{on\|off}` | Toggle recorders |
| POST | `/api/email/test` | Send test email |
| POST | `/api/email/check` | Probe SMTP connect+auth |
| POST | `/api/whatsapp/test` | Queue a WhatsApp test message |
| POST | `/api/whatsapp/check` | Validate WhatsApp config |
| POST | `/api/reload` | Hot-reload config |
| GET | `/api/status` `/api/events` `/api/media` | JSON feeds |

All endpoints honour the Basic-auth credentials in `config.yaml`.

## Layout

```
├── main.py                 # entry point
├── config.yaml             # ALL settings
├── cctv/
│   ├── config.py           # loader + validation
│   ├── orchestrator.py     # glue: pipeline, signals, status
│   └── core/
│       ├── camera.py       # picamera2 / USB / test-pattern sources
│       ├── motion.py       # MOG2 detector + event tracking
│       ├── recorder.py     # continuous segments + motion clips
│       ├── scheduler.py    # weekly windows evaluator
│       ├── controller.py   # armed/disarmed/recording modes
│       ├── emailer.py      # async SMTP alerts + digests
│       ├── events.py       # SQLite event journal
│       └── storage_manager.py
└── cctv/web/               # Flask app, templates, static assets
storage/                    # recordings/, snapshots/, events.db (runtime)
logs/cctv.log               # rotating log
```

## View from anywhere 🌍

See **[deploy/README-remote-access.md](deploy/README-remote-access.md)** for
full guides. Quickest options:

- **Cloudflare Tunnel (recommended):** `./deploy/setup-cloudflare-tunnel.sh`
  — free, auto-HTTPS, no router changes, works behind CGNAT.
- **Tailscale:** private VPN, nothing publicly exposed.

Both keep the dashboard reachable on your phone/laptop anywhere.

## Security notes

- Runs on LAN by default; **do not** expose port 8080 to the internet without
  one of the methods above (they provide encryption + an access layer), and
  change the default password.
- Credentials sit in plaintext YAML — restrict permissions:
  `chmod 600 config.yaml`.
