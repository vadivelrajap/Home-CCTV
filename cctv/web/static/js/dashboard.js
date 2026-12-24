"use strict";

const VALID_TABS = ["live", "library", "activity", "settings"];

// ---------------- hash-based tab routing (survives tunnels/proxies) --------
function activateTab(tab, pushHash = true) {
  if (!VALID_TABS.includes(tab)) tab = "live";
  document.querySelectorAll(".tab-btn").forEach(b =>
    b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach(p =>
    p.classList.toggle("active", p.id === "tab-" + tab));
  if (pushHash && location.hash !== "#/" + tab) history.replaceState(null, "", "#/" + tab);
  if (tab === "library") loadMedia();
  if (tab === "activity") loadEvents();
  if (tab === "settings") { refreshStatus(); loadConfigForm(); }
}

document.querySelectorAll(".tab-btn").forEach(btn =>
  btn.addEventListener("click", () => activateTab(btn.dataset.tab)));
window.addEventListener("hashchange", () =>
  activateTab(location.hash.replace(/^#\/?/, "") || "live", false));

// ---------------- clocks ----------------
setInterval(() => {
  const now = new Date();
  const t = now.toLocaleTimeString();
  const el = document.getElementById("clock");
  if (el) el.textContent = t;
  const oc = document.getElementById("overlay-clock");
  if (oc) oc.textContent = now.toLocaleString(undefined,
    { weekday: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}, 1000);

// ---------------- toast ----------------
let toastTimer = null;
function toast(msg, opts = {}) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.toggle("err", !!opts.err);
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), opts.ms || 2800);
}

async function post(url, btn) {
  if (btn) btn.disabled = true;
  try {
    const r = await fetch(url, { method: "POST" });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.message || ("HTTP " + r.status));
    return data;
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ---------------- status polling ----------------
function fmtUptime(s) {
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600),
        m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : (h ? `${h}h ${m}m` : `${m}m`);
}

async function refreshStatus() {
  try {
    const r = await fetch("/api/status");
    if (!r.ok) return;
    const s = await r.json();
    const ctl = s.controller;

    const modeEl = document.getElementById("st-mode");
    const em = ctl.effective_mode;
    modeEl.innerHTML = `<span class="pill pill-${em}">${em.toUpperCase()}</span>`;

    setText("st-override",
      Object.keys(ctl.scheduled_override).length
        ? JSON.stringify(ctl.scheduled_override) : "none");

    const motionEl = document.getElementById("st-motion");
    motionEl.textContent = !s.motion_enabled ? "disabled"
      : s.motion_active ? "● DETECTED" : "watching";
    motionEl.className = s.motion_active ? "dd-warn" : (s.motion_enabled ? "dd-good" : "dd-dim");

    setBool("st-cont", s.recording_continuous);
    setBool("st-motrec", s.recording_motion);
    setText("st-uptime", fmtUptime(s.uptime_s));
    setText("st-disk", ((s.storage.used_mb ?? 0).toFixed?.(0) ?? s.storage.used_mb ?? 0) + " MB");

    syncToggle("sw-cont", s.recording_continuous);
    syncToggle("sw-mot", s.recording_motion);

    // ----- live: human tracking -----
    if (s.tracking) {
      const tk = s.tracking;
      syncToggle("sw-tracking", tk.enabled);
      setText("tk-count", tk.tracks ?? 0);
      const presEl = document.getElementById("tk-present");
      if (presEl) {
        presEl.textContent = !tk.enabled ? "off" : (tk.person_present ? "YES ●" : "no");
        presEl.className = !tk.enabled ? "dd-dim" : (tk.person_present ? "dd-warn" : "dd-good");
      }
      setText("tk-backend", tk.backend || (tk.enabled ? "init…" : "off"));
    }

    document.querySelectorAll("#mode-seg .seg-btn").forEach(b =>
      b.classList.toggle("selected", b.dataset.mode === ctl.manual_mode));

    const chip = document.getElementById("live-chip");
    if (chip) {
      const live = !!s.camera_running;
      chip.classList.toggle("live", live);
      chip.classList.toggle("idle", !live);
      chip.childNodes[1].nodeValue = live ? "LIVE" : "OFFLINE";
    }

    const errBox = document.getElementById("cam-error");
    if (!s.camera_running) {
      errBox.textContent = "⚠ Camera offline" + (s.camera_error ? ": " + s.camera_error : "");
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }

    // ----- settings: email -----
    const es = document.getElementById("email-status");
    if (es) {
      const e = s.email;
      es.innerHTML =
        `<dt>Enabled</dt><dd class="${e.enabled ? "dd-good" : "dd-dim"}">${e.enabled ? "yes" : "no"}</dd>` +
        `<dt>Server</dt><dd class="mono">${escapeHtml(e.server || "—")}</dd>` +
        `<dt>Recipients</dt><dd>${e.recipients}</dd>` +
        `<dt>Sent</dt><dd class="dd-good">${e.sent}</dd>` +
        `<dt>Failed</dt><dd class="${e.failed ? "dd-bad" : ""}">${e.failed}</dd>` +
        (e.last_error ? `<dt>Last error</dt><dd class="dd-bad mono">${escapeHtml(e.last_error)}</dd>` : "");
    }

    // ----- settings: whatsapp -----
    const wa = document.getElementById("wa-status");
    if (wa && s.whatsapp) {
      const w = s.whatsapp;
      wa.innerHTML =
        `<dt>Enabled</dt><dd class="${w.enabled ? "dd-good" : "dd-dim"}">${w.enabled ? "yes" : "no"}</dd>` +
        `<dt>To number</dt><dd class="mono">${escapeHtml(w.phone || "—")}</dd>` +
        `<dt>Sent</dt><dd class="dd-good">${w.sent}</dd>` +
        `<dt>Failed</dt><dd class="${w.failed ? "dd-bad" : ""}">${w.failed}</dd>` +
        (w.last_error ? `<dt>Last error</dt><dd class="dd-bad mono">${escapeHtml(w.last_error)}</dd>` : "");
    }

    // ----- settings: telegram -----
    const tg = document.getElementById("tg-status");
    if (tg && s.telegram) {
      const t = s.telegram;
      tg.innerHTML =
        `<dt>Enabled</dt><dd class="${t.enabled ? "dd-good" : "dd-dim"}">${t.enabled ? "yes" : "no"}</dd>` +
        `<dt>Recipients</dt><dd class="mono">${typeof t.recipients !== "undefined" ? t.recipients : "—"}${Array.isArray(t.chat_ids_masked) && t.chat_ids_masked.length ? " · " + escapeHtml(t.chat_ids_masked.join(", ")) : ""}</dd>` +
        `<dt>Sent</dt><dd class="dd-good">${t.sent}</dd>` +
        `<dt>Failed</dt><dd class="${t.failed ? "dd-bad" : ""}">${t.failed}</dd>` +
        (t.last_error ? `<dt>Last error</dt><dd class="dd-bad mono">${escapeHtml(t.last_error)}</dd>` : "");
    }

    // ----- settings: schedules -----
    const sl = document.getElementById("schedule-list");
    if (sl) {
      sl.innerHTML = s.schedules.length
        ? s.schedules.map(w =>
            `<li><strong>${escapeHtml(w.id)}</strong> · ${w.start}–${w.end}` +
            ` <span class="dd-dim">(${w.days.length ? "days " + w.days.join(",") : "every day"})</span>` +
            (w.active ? ' <span class="badge-active">● ACTIVE</span>' : "") +
            `<br><span class="dd-dim mono">${escapeHtml(JSON.stringify(w.actions))}</span></li>`
          ).join("")
        : '<li class="dd-dim">No schedules configured — add them under <code>schedules:</code> in config.yaml.</li>';
    }
  } catch (_) { /* transient */ }
}

function setText(id, txt) { const el = document.getElementById(id); if (el) el.textContent = txt; }
function setBool(id, val) {
  const el = document.getElementById(id);
  if (el) { el.textContent = val ? "on" : "off"; el.className = val ? "dd-good" : "dd-dim"; }
}
function syncToggle(id, val) { const el = document.getElementById(id); if (el) el.checked = !!val; }
function escapeHtml(x) {
  return String(x).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------------- actions ----------------
async function takeSnapshot(btn) {
  try { const d = await post("/api/snapshot", btn); toast("📸 Saved " + d.saved); }
  catch (e) { toast("Snapshot failed: " + e.message, { err: true }); }
}

async function setMode(mode, btn) {
  try { await post(`/api/mode/${mode}`, btn); toast("Mode → " + mode.toUpperCase()); refreshStatus(); }
  catch (e) { toast(e.message, { err: true }); }
}

async function toggleRecording(kind, on) {
  try { await post(`/api/recording/${kind}/${on ? "on" : "off"}`); toast(`${kind} recording ${on ? "enabled" : "disabled"}`); }
  catch (e) { toast(e.message, { err: true }); refreshStatus(); }
}

async function toggleTracking(on) {
  try {
    const d = await post(`/api/tracking/${on ? "on" : "off"}`);
    toast(`Human tracking ${on ? "enabled" : "disabled"}`);
    refreshStatus();
  } catch (e) { toast(e.message, { err: true }); refreshStatus(); }
}

async function sendTestEmail(btn) {
  showEmailResult(null, "Sending test email…");
  try {
    const d = await post("/api/email/test", btn);
    showEmailResult(true, "✅ Queued. Watch your inbox (and spam folder).\n" + (d.message || ""));
    toast("Test email queued ✔");
  } catch (e) {
    showEmailResult(false, "❌ " + e.message);
    toast("Email: " + e.message, { err: true });
  }
  setTimeout(refreshStatus, 1500);
}

async function checkEmail(btn) {
  showEmailResult(null, "Connecting to SMTP server…");
  try {
    const d = await post("/api/email/check", btn);
    showEmailResult(true, "✅ " + d.message);
  } catch (e) {
    showEmailResult(false, "❌ " + e.message);
  }
}

function showEmailResult(ok, msg) {
  const box = document.getElementById("email-result");
  if (!box) return;
  box.classList.remove("hidden", "ok", "err");
  if (ok === true) box.classList.add("ok");
  if (ok === false) box.classList.add("err");
  box.textContent = msg;
}

async function sendTestWhatsapp(btn) {
  showWaResult(null, "Queuing WhatsApp test…");
  try {
    const d = await post("/api/whatsapp/test", btn);
    showWaResult(true, "✅ Sent. Check WhatsApp on your phone.\n" + (d.message || ""));
    toast("WhatsApp test queued ✔");
  } catch (e) {
    showWaResult(false, "❌ " + e.message);
    toast("WhatsApp: " + e.message, { err: true });
  }
  setTimeout(refreshStatus, 1500);
}

async function checkWhatsapp(btn) {
  showWaResult(null, "Checking configuration…");
  try {
    const d = await post("/api/whatsapp/check", btn);
    showWaResult(true, "✅ " + d.message);
  } catch (e) {
    showWaResult(false, "❌ " + e.message);
  }
}

function showWaResult(ok, msg) {
  const box = document.getElementById("wa-result");
  if (!box) return;
  box.classList.remove("hidden", "ok", "err");
  if (ok === true) box.classList.add("ok");
  if (ok === false) box.classList.add("err");
  box.textContent = msg;
}

async function sendTestTelegram(btn) {
  showTgResult(null, "Queuing Telegram test…");
  try {
    const d = await post("/api/telegram/test", btn);
    showTgResult(true, "✅ Sent. Check Telegram on your phone.\n" + (d.message || ""));
    toast("Telegram test queued ✔");
  } catch (e) {
    showTgResult(false, "❌ " + e.message);
    toast("Telegram: " + e.message, { err: true });
  }
  setTimeout(refreshStatus, 1500);
}

async function checkTelegram(btn) {
  showTgResult(null, "Validating bot token with Telegram…");
  try {
    const d = await post("/api/telegram/check", btn);
    showTgResult(true, "✅ " + d.message);
  } catch (e) {
    showTgResult(false, "❌ " + e.message);
  }
}

async function detectTelegramChat(btn) {
  showTgResult(null, "Asking Telegram who's messaged the bot…");
  try {
    const d = await post("/api/telegram/getupdates", btn);
    const chats = d.chats || [];
    if (!chats.length) {
      showTgResult(false, "No chats found. Open Telegram, press Start / send any message to your bot, then try again.");
      return;
    }
    const lines = ["✅ Found chat(s). Add the numeric ID(s) under telegram.chat_ids:"];
    chats.forEach(c => {
      lines.push(`• ${c.label ? c.label + " — " : ""}${c.chat_id}`);
    });
    showTgResult(true, lines.join("\n"));
    toast("Detected " + chats.length + " chat(s)");
  } catch (e) {
    showTgResult(false, "❌ " + e.message +
      "\nTip: press Start / send a message to your bot first, then retry.");
  }
}

function showTgResult(ok, msg) {
  const box = document.getElementById("tg-result");
  if (!box) return;
  box.classList.remove("hidden", "ok", "err");
  if (ok === true) box.classList.add("ok");
  if (ok === false) box.classList.add("err");
  box.textContent = msg;
}

async function reloadConfig(btn) {
  try { await post("/api/reload", btn); toast("Configuration reloaded"); refreshStatus(); }
  catch (e) { toast(e.message, { err: true }); }
}

// ---------------- configuration editor ----------------
let cfgOriginal = {};

function _cfgGet(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
}

async function loadConfigForm(force) {
  try {
    const r = await fetch("/api/config");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const d = await r.json();
    cfgOriginal = d.config || {};
    document.querySelectorAll("[data-cfg]").forEach(el => {
      const path = el.dataset.cfg;
      let val = _cfgGet(cfgOriginal, path);
      if (Array.isArray(val)) val = val.join(", ");
      if (el.type === "checkbox") el.checked = !!val;
      else el.value = (val === undefined || val === null) ? "" : val;
    });
    if (force) toast("Configuration loaded");
  } catch (e) {
    toast("Could not load config: " + e.message, { err: true });
  }
}

async function saveConfigForm(btn) {
  const out = {};
  document.querySelectorAll("[data-cfg]").forEach(el => {
    const path = el.dataset.cfg;
    const [sect, key] = path.split(".");
    if (!out[sect]) out[sect] = {};
    let val;
    if (el.type === "checkbox") val = el.checked;
    else if (el.type === "number") val = el.value.trim();
    else val = el.value;
    out[sect][key] = val;
  });

  showCfgResult(null, "Saving configuration…");
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ config: out }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
    cfgOriginal = d.config || cfgOriginal;
    // reflect masked secrets back into the inputs
    document.querySelectorAll("[data-cfg]").forEach(el => {
      const v = _cfgGet(cfgOriginal, el.dataset.cfg);
      if (el.type !== "checkbox" && typeof v === "string" &&
          (v === "__KEEP__" || el.dataset.cfg.endsWith("password") ||
           el.dataset.cfg.endsWith("token") || el.dataset.cfg.endsWith("apikey"))) {
        el.value = v === "__KEEP__" ? "__KEEP__" : el.value;
      }
    });
    showCfgResult(true, "✅ Saved to config.yaml and applied (hot-reload)." +
      " Camera/port changes need: sudo systemctl restart cctv");
    toast("💾 Configuration saved");
    refreshStatus();
  } catch (e) {
    showCfgResult(false, "❌ " + e.message);
    toast("Save failed: " + e.message, { err: true });
  } finally {
    if (btn) btn.disabled = false;
  }
}

function showCfgResult(ok, msg) {
  const box = document.getElementById("cfg-result");
  if (!box) return;
  box.classList.remove("hidden", "ok", "err");
  if (ok === true) box.classList.add("ok");
  if (ok === false) box.classList.add("err");
  box.textContent = msg;
}

function copyPublicUrl() {
  const inp = document.getElementById("public-url");
  inp.select();
  navigator.clipboard?.writeText(inp.value).then(
    () => toast("Copied to clipboard"),
    () => { document.execCommand("copy"); toast("Copied"); });
}

// ---------------- library ----------------
let mediaItems = [];
async function loadMedia(force) {
  if (!force && mediaItems.length) { renderMedia(); return; }
  try {
    const r = await fetch("/api/media");
    const d = await r.json();
    mediaItems = d.items || [];
    renderMedia();
  } catch (_) { toast("Could not load media", { err: true }); }
}

function renderMedia() {
  const kind = document.getElementById("filter-kind").value;
  const grid = document.getElementById("media-grid");
  const items = mediaItems.filter(i => !kind || i.kind === kind);
  grid.innerHTML = items.length ? items.map(i => `
    <div class="media-item" onclick="window.open('/media/${i.path}','_blank')">
      ${i.kind === "video"
        ? `<video class="media-thumb" preload="metadata" muted src="/media/${i.path}#t=0.5"></video>`
        : `<img class="media-thumb" loading="lazy" src="/media/${i.path}" alt="">`}
      <div class="media-meta"><strong>${escapeHtml(i.name)}</strong>${i.mtime} · ${i.size_kb} KB</div>
    </div>`).join("")
    : '<p class="empty-note">Nothing captured yet — trigger motion or take a snapshot.</p>';
}

// ---------------- events ----------------
async function loadEvents() {
  try {
    const r = await fetch("/api/events?limit=100");
    const d = await r.json();
    const tbody = document.querySelector("#events-table tbody");
    tbody.innerHTML = (d.events || []).map(ev => `
      <tr><td class="dd-dim">${escapeHtml(String(ev.ts).replace("T", " ").slice(0, 19))}</td>
          <td><span class="tag tag-${escapeHtml(ev.type)}">${escapeHtml(ev.type)}</span></td>
          <td>${escapeHtml(ev.detail)}</td></tr>`).join("") ||
      '<tr><td colspan="3" class="empty-note">No events yet.</td></tr>';
  } catch (_) { /* ignore */ }
}

// ---------------- boot ----------------
(function init() {
  const pu = document.getElementById("public-url");
  if (pu) pu.value = location.origin;
  activateTab(location.hash.replace(/^#\/?/, "") || "live", false);
  refreshStatus();
  setInterval(refreshStatus, 3000);
})();
