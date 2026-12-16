/* Shared helpers for the ConveyorGuard × BeltPulse dashboard pages. */
const $ = (s, el = document) => el.querySelector(s);
const esc = v => String(v ?? '—').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const num = (v, d = 1) => v == null || Number.isNaN(+v) ? '—' : (+v).toFixed(d);
const pct = (v, d = 1) => v == null ? '—' : (v * 100).toFixed(d) + '%';
const ms = v => v == null ? '—' : (+v).toFixed(v < 10 ? 2 : 1) + ' ms';
const time = iso => iso ? iso.slice(11, 23) : '—';

// Same key as the Advait site, so the chosen theme (and sign-in below) carries across the two.
const THEME_KEY = 'advait-theme', ACCESS_KEY = 'advait.accessToken', REFRESH_KEY = 'advait.refreshToken', USER_KEY = 'advait.user';
const store = {
  get: k => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* storage blocked: stay signed out */ } },
  del: k => { try { localStorage.removeItem(k); } catch { /* nothing to remove */ } },
};
document.documentElement.dataset.theme = store.get(THEME_KEY) === 'light' ? 'light' : 'dark';
const isLight = () => document.documentElement.dataset.theme === 'light';

// Colours for SVG/canvas drawings, which CSS variables cannot reach.
const PALETTES = {
  dark: {
    zoneFillA: '#0f1830', zoneFillB: '#131f3a', zoneHitFill: '#3a1620', zoneDetFill: '#33260f', zoneStroke: '#25365a',
    zoneHitStroke: '#ff7a88', zoneText: '#c3d2ea', muted: '#8c9ab3', belt: '#41567a', pulley: '#263e5a', onPulley: '#ffffff',
    camOn: '#4da3ff', camOff: '#8c9ab3', fov: '#4da3ff33', detected: '#fbbf24', trackLine: '#f87171', trackText: '#ff9aa5',
    alarm: '#ef4444', alarmFill: '#ef444430', warn: '#f59e0b', signal: '#38bdf8', ok: '#22c55e', dot: '#04060d',
    linkOff: '#4b5d6e', nodeBg: '#0e1626', nodeBgAlarm: '#3b1116', nodeBgDim: '#0a0f1c', strong: '#ffffff', soft: '#d7e1ea',
    soft2: '#9fb3c6', alarmSoft: '#fca5a5', labA: '#7dd3fc', labB: '#c4b5fd', labC: '#fcd34d',
  },
  light: {
    zoneFillA: '#f1f5fb', zoneFillB: '#e6edf6', zoneHitFill: '#f9dbe0', zoneDetFill: '#fff1d9', zoneStroke: '#bfcee0',
    zoneHitStroke: '#a92432', zoneText: '#263e5a', muted: '#4a6078', belt: '#9fb3cb', pulley: '#263e5a', onPulley: '#ffffff',
    camOn: '#1452aa', camOff: '#4a6078', fov: '#38bdf833', detected: '#8a4c02', trackLine: '#f87171', trackText: '#a92432',
    alarm: '#d4263d', alarmFill: '#d4263d30', warn: '#b45309', signal: '#1c7cff', ok: '#16a34a', dot: '#ffffff',
    linkOff: '#9fb3cb', nodeBg: '#ffffff', nodeBgAlarm: '#fde8ea', nodeBgDim: '#f2f6fb', strong: '#0b1426', soft: '#263e5a',
    soft2: '#4a6078', alarmSoft: '#a92432', labA: '#0b5cd6', labB: '#6446b1', labC: '#8a4c02',
  },
};
const P = new Proxy({}, {get: (_, k) => PALETTES[isLight() ? 'light' : 'dark'][k]});

const token = () => store.get(ACCESS_KEY);
// Paths are relative so the dashboard works both at the site root and behind a prefix (e.g. /beltpulse/).
const rel = path => String(path).replace(/^\//, '');
async function api(path, body) {
  const headers = body === undefined ? {} : {'Content-Type': 'application/json'};
  if (token()) headers.Authorization = `Bearer ${token()}`;
  const r = await fetch(rel(path), body === undefined ? {headers} : {method: 'POST', headers, body: JSON.stringify(body)});
  const data = await r.json();
  if (!r.ok) throw Object.assign(new Error(data.error || r.statusText), {status: r.status});
  return data;
}

const ICONS = {
  lock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4.5" y="10.5" width="15" height="10" rx="2.5"/><path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/></svg>',
  moon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
  sun: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
};

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  store.set(THEME_KEY, theme);
  const button = $('#theme');
  if (button) {
    button.innerHTML = isLight() ? ICONS.moon : ICONS.sun;
    button.setAttribute('aria-label', isLight() ? 'Switch to dark theme' : 'Switch to light theme');
    button.title = button.getAttribute('aria-label');
  }
}

const PAGES = [['live', './', 'Live monitor', false], ['model', 'model', 'Model details', true], ['plc', 'plc', 'PLC / SCADA', true]];
function header(active) {
  const key = active === '/model' ? 'model' : active === '/plc' ? 'plc' : 'live';
  const returnUrl = $('meta[name="beltpulse-return-url"]')?.content;
  const home = returnUrl ? ` href="${esc(returnUrl)}" aria-label="Back to Advait CCTV Intelligence"` : ' href="./" aria-label="BeltGuard AI home"';
  document.body.insertAdjacentHTML('afterbegin', `<header><div class="topbar">
    <a class="brand"${home}>
      <span class="logo" aria-hidden="true"><img class="dark" src="assets/advait-mark.webp" alt=""><img class="light" src="assets/advait-mark-light.png" alt=""></span>
      <span class="wordmark" aria-hidden="true">ΛDVΛIT</span><span class="sr-only">Advait</span>
      <span class="brand-product"><b>BeltGuard AI</b><small>CCTV Intelligence</small></span></a>
    <nav aria-label="Dashboard">${PAGES.map(([id, href, text, locked]) => `<a href="${href}"${id === key ? ' class="on" aria-current="page"' : ''}>${text}${locked && !token() ? ICONS.lock : ''}</a>`).join('')}</nav>
    <div class="tools"><div class="chips" id="chips"></div><span class="who" id="who" hidden></span>
      <button type="button" class="icon-btn" id="theme"></button></div></div></header>`);
  $('#theme').onclick = () => setTheme(isLight() ? 'dark' : 'light');
  setTheme(isLight() ? 'light' : 'dark');
}

// ---- sign-in with the same accounts as the Advait console (MineIntelligence) ----
async function checkSession() {
  for (const retry of [true, false]) {
    if (token()) {
      try {
        return (await api('/api/auth/session')).user;
      } catch (e) {
        if (e.status !== 401 && e.status !== 503) throw e;
        if (e.status === 503) return {unavailable: e.message};
      }
    }
    if (!retry || !await refreshTokens()) break;
  }
  return null;
}

async function refreshTokens() {
  if (!store.get(REFRESH_KEY)) return false;
  try {
    const t = await api('/api/auth/refresh', {refreshToken: store.get(REFRESH_KEY)});
    store.set(ACCESS_KEY, t.accessToken);
    store.set(REFRESH_KEY, t.refreshToken);
    return true;
  } catch {
    return false;
  }
}

function signOut() {
  [ACCESS_KEY, REFRESH_KEY, USER_KEY].forEach(store.del);
  location.assign('./');
}

function showWho(user) {
  const who = $('#who');
  who.hidden = false;
  who.innerHTML = `${esc(user.email || user.name)}<button type="button">Sign out</button>`;
  $('button', who).onclick = signOut;
}

// Hides the page content and asks for sign-in until a valid console session exists, then runs `init`.
async function gated(title, init) {
  const main = $('main');
  main.hidden = true;
  const gate = document.createElement('div');
  gate.className = 'gate';
  main.after(gate);
  const open = user => {
    gate.remove(); main.hidden = false; showWho(user);
    setInterval(refreshTokens, 10 * 60 * 1000);  // access tokens last 15 minutes
    init();
  };
  let user;
  try { user = await checkSession(); } catch (e) { user = {unavailable: e.message}; }
  if (user && !user.unavailable) return open(user);
  const note = user?.unavailable ? `<p class="gate-error">${esc(user.unavailable)}</p>` : '';
  const returnUrl = $('meta[name="beltpulse-return-url"]')?.content;
  let demoUrl = 'https://advaitsi.com/contact/';
  try { demoUrl = new URL('/contact/', returnUrl).href; } catch { /* no return URL: use the public site */ }
  gate.innerHTML = `<section class="gate-brand" aria-hidden="true">
      <span class="gate-logo"><img class="dark" src="assets/advait-mark.webp" alt=""><img class="light" src="assets/advait-mark-light.png" alt=""></span>
      <span class="wordmark gate-word">ΛDVΛIT</span>
      <span class="gate-tag">Super Intelligence</span>
      <span class="gate-sub">Vision &nbsp;·&nbsp; Intelligence &nbsp;·&nbsp; Action</span>
      <span class="gate-product">BeltGuard AI &nbsp;·&nbsp; CCTV Intelligence</span></section>
    <section class="gate-form"><div class="gate-card">
      <span class="gate-lock">${ICONS.lock}</span>
      <h2>Sign in</h2>
      <p class="muted">Open ${esc(title)} with your Advait console account, the same one used for MineIntelligence. Accounts are provisioned by an administrator.</p>${note}
      <form id="signin"><label class="field"><span>Email</span><input name="email" type="email" autocomplete="username" placeholder="you@company.com" required></label>
        <label class="field"><span>Password</span><input name="password" type="password" autocomplete="current-password" placeholder="Enter your password" required></label>
        <p class="gate-error" id="signin-error" role="alert"></p>
        <button class="primary" type="submit">Sign in</button></form>
      <div class="gate-demo"><span>Don't have an account?</span><a class="button" href="${esc(demoUrl)}">Book a demo →</a></div>
      <a class="gate-back" href="./">← Back to live monitor</a></div></section>`;
  $('#signin').onsubmit = async e => {
    e.preventDefault();
    const form = e.target, submit = $('button', form), error = $('#signin-error');
    submit.disabled = true;
    error.textContent = '';
    try {
      const t = await api('/api/auth/login', {email: form.email.value.trim(), password: form.password.value});
      store.set(ACCESS_KEY, t.accessToken);
      store.set(REFRESH_KEY, t.refreshToken);
      store.set(USER_KEY, JSON.stringify(t.user));
      location.reload();
    } catch (err) {
      error.textContent = err.message || 'Sign-in failed';
      submit.disabled = false;
    }
  };
}

function chips(s) {
  const alarm = s.scada.mask & 1, acked = !!s.alarm_ack_utc;
  const run = {running: 'ok', loading: 'info', error: 'bad', finished: 'info', stopped: 'warn'}[s.status] || '';
  $('#chips').innerHTML = [
    [`AI: ${s.status}`, run],
    [alarm ? (acked ? 'Alarm acknowledged' : 'Alarm active') : 'No active alarm', alarm ? (acked ? 'warn' : 'bad') : 'ok'],
    ['Simulation only', 'info'],
  ].map(([t, c]) => `<span class="chip ${c}">${esc(t)}</span>`).join('');
}

function poll(fn, every = 500) {
  let busy = false;
  const tick = async () => {
    if (busy) return;
    busy = true;
    try { await fn(); } catch (e) { console.warn(e); } finally { busy = false; }
  };
  tick();
  return setInterval(tick, every);
}

function table(cols, rows, cls = '') {
  return `<table class="${cls}"><thead><tr>${cols.map(c => `<th class="${c.n ? 'n' : ''}">${esc(c.t)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(r => `<tr class="${r._cls || ''}">${cols.map(c => `<td class="${c.n ? 'n' : ''}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join('')}</tr>`).join('') ||
    `<tr><td colspan="${cols.length}" class="muted">No data yet</td></tr>`}</tbody></table>`;
}

function operatorResponse(refresh) {
  const panel = $('#response');
  panel.innerHTML = `<ol class="response-steps">
    <li><b>Detected</b><span></span></li>
    <li><b>Alarm acknowledged</b><span></span></li>
    <li><b>Material found and removed</b><span></span></li>
  </ol><div class="response-actions"><button type="button" class="danger" hidden disabled>Acknowledge alarm</button>
    <span class="muted" role="status"></span></div>`;
  const steps = panel.querySelectorAll('li'), button = $('button', panel), status = $('[role="status"]', panel);
  let state, pending = false;
  const update = s => {
    state = s;
    const ev = s.incident, acked = !!s.alarm_ack_utc, removed = !!ev?.removed_utc;
    [ev?.utc, ev?.ack_utc, ev?.removed_utc].forEach((utc, i) => {
      steps[i].classList.toggle('done', !!utc);
      $('span', steps[i]).textContent = utc ? `${time(utc)} UTC` : 'Pending';
    });
    button.textContent = acked ? 'Confirm found and removed' : 'Acknowledge alarm';
    button.className = acked ? 'primary' : 'danger';
    button.hidden = removed || !ev || !(s.scada.mask & 1);
    button.disabled = pending || !ev || !(s.scada.mask & 1);
    const pendingCount = s.events.filter(e => e.run === s.run && !e.removed_utc && e.receipt?.status === 'ACCEPTED').length;
    const message = removed ? 'All queued removals confirmed. Simulated alarm cleared.' :
      acked ? 'Tracking continues until you confirm removal.' :
      ev ? `${ev.anomaly_id || 'Current alarm'}: acknowledge before confirming removal. ${pendingCount} pending; the shared PLC latch stays set until all are resolved.` : 'Start the camera replay to demonstrate the response.';
    if (status.textContent !== message) status.textContent = message;
  };
  button.onclick = async () => {
    const event_key = state.incident.key;
    const path = state.alarm_ack_utc ? '/api/remove' : '/api/ack';
    pending = true;
    update(state);
    try {
      await api(path, {event_key});
      await refresh();
    } catch (e) {
      alert(e.message);
    } finally {
      pending = false;
      update(state);
    }
  };
  return update;
}

/* Belt diagram: tail (loading) → head (discharge), zones, simulated cameras, detected + current object position. */
function beltStrip(site, s, {height = 205} = {}) {
  const W = 1200, L = site.belt.length_xlsx_m, x0 = 70, x1 = W - 70, y = 110;
  const X = m => x0 + (x1 - x0) * m / L;
  const tracks = s?.tracks || (s?.track ? [s.track] : []), active = s && (s.scada.mask & 1);
  const detected = s?.incident?.position;
  let g = `<svg viewBox="0 0 ${W} ${height}" width="100%">
    <defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="${P.trackLine}"/></marker></defs>`;
  site.zones.forEach((z, i) => {
    const hit = tracks.some(track => track.zone === z.id), det = detected?.zone === z.id;
    g += `<rect x="${X(z.start_m)}" y="${y - 24}" width="${X(z.end_m) - X(z.start_m)}" height="48" fill="${hit ? P.zoneHitFill : det ? P.zoneDetFill : i % 2 ? P.zoneFillB : P.zoneFillA}" stroke="${hit ? P.zoneHitStroke : P.zoneStroke}"/>
      <text x="${(X(z.start_m) + X(z.end_m)) / 2}" y="${y + 42}" text-anchor="middle" fill="${hit ? P.zoneHitStroke : P.zoneText}" font-size="13" font-weight="700">${z.id}</text>
      <text x="${(X(z.start_m) + X(z.end_m)) / 2}" y="${y + 56}" text-anchor="middle" fill="${P.muted}" font-size="11">${z.start_m}–${z.end_m} m</text>`;
  });
  g += `<rect x="${x0}" y="${y - 7}" width="${x1 - x0}" height="14" rx="7" fill="${P.belt}"/>
    <circle cx="${x0}" cy="${y}" r="17" fill="${P.pulley}"/><text x="${x0}" y="${y + 4}" text-anchor="middle" fill="${P.onPulley}" font-size="10">TAIL</text>
    <circle cx="${x1}" cy="${y}" r="17" fill="${P.pulley}"/><text x="${x1}" y="${y + 4}" text-anchor="middle" fill="${P.onPulley}" font-size="10">HEAD</text>
    <text x="${x0 - 4}" y="${y + 40}" text-anchor="middle" fill="${P.muted}" font-size="11">Loading</text>
    <text x="${x1 + 4}" y="${y + 40}" text-anchor="middle" fill="${P.muted}" font-size="11">→ Q1 / R1</text>
    <text x="${x0}" y="14" fill="${P.muted}" font-size="12">${esc(site.belt.id)} · ${L} m · ${site.belt.speed_mps} m/s · ${site.belt.capacity_tph} TPH · material flow →</text>`;
  site.cameras.filter(c => c.belt === site.belt.id).forEach(c => {
    const on = c.footage, cx = X(c.chainage_m);
    g += `<g><rect x="${cx - 9}" y="${y - 52}" width="18" height="11" rx="2" fill="${on ? P.camOn : P.camOff}"/><path d="M${cx + 9} ${y - 49}l6 -3v9l-6 -3z" fill="${on ? P.camOn : P.camOff}"/>
      <text x="${cx}" y="${y - 58}" text-anchor="middle" fill="${on ? P.camOn : P.camOff}" font-size="11" font-weight="${on ? 750 : 500}">${esc(c.name)} · ${c.chainage_m} m${on ? ' · AI' : ''}</text>`;
    if (on) {
      const half = site.fov_m / 2;
      g += `<path d="M${cx} ${y - 41}L${X(c.chainage_m - half) - 5} ${y - 7}L${X(c.chainage_m + half) + 5} ${y - 7}z" fill="${P.fov}"/>`;
    }
    g += '</g>';
  });
  const d = detected ? X(detected.chainage_m) : null;
  if (d !== null) {
    g += `<path d="M${d} ${y + 18}l-7 12h14z" fill="${P.detected}"/><text x="${d}" y="${y + 74}" text-anchor="middle" fill="${P.detected}" font-size="11">detected ${num(detected.chainage_m)} m</text>`;
  }
  tracks.forEach((track, i) => {
    const c = X(track.current_m);
    const ty = y - 10 - (i % 4) * 17;
    g += `<line x1="${c}" y1="${y}" x2="${c}" y2="${ty}" stroke="${P.trackLine}"/>
      <circle cx="${c}" cy="${ty}" r="6" fill="${active ? P.alarm : P.warn}" stroke="${P.dot}" stroke-width="2"><title>${esc(track.anomaly_id || track.key)} · ${esc(track.tracking_status || track.state)}</title><animate attributeName="r" values="5;7;5" dur="1s" repeatCount="indefinite"/></circle>
      <text x="${c + 10}" y="${ty + 4}" fill="${P.trackText}" font-size="11">${esc(track.anomaly_id || track.key)}</text>`;
  });
  return g + '</svg>';
}

function latency(ev) {
  if (!ev || !ev.stages.length) return '<div class="muted">No alarm delivered yet.</div>';
  const max = Math.max(...ev.stages.map(s => s.ms || 0), 1);
  let h = '<div class="bars">' + ev.stages.map(s => `<div class="row"><span>${esc(s.name)}</span>
    <div class="track"><div class="fill ${s.path}" style="width:${100 * (s.ms || 0) / max}%"></div></div><b class="n">${ms(s.ms)}</b></div>`).join('');
  h += `</div><div class="small muted" style="margin:10px 0 4px">Measured vs proposed plant budget (docs/ARCHITECTURE.md)</div><div class="bars">`;
  h += ev.budget.map(b => `<div class="row"><span>${esc(b.name)}</span><div class="track">
    <div class="fill ${b.ms > b.budget_ms ? 'over' : 'vision'}" style="width:${Math.min(100, 100 * b.ms / b.budget_ms)}%"></div></div>
    <b class="n ${b.ms > b.budget_ms ? 'bad' : 'ok'}">${num(b.ms, 1)}/${b.budget_ms}</b></div>`).join('');
  return h + '</div>';
}

function evidence(ev, kinds = [['snapshot', 'Annotated CCTV frame'], ['gradcam', 'Grad-CAM heat-map (model attention)'], ['crop', 'Attention-region crop']]) {
  if (!ev || !ev.evidence || !ev.evidence.length) return '<div class="muted">Evidence is captured when an alarm is raised.</div>';
  return '<div class="evidence">' + kinds.filter(([k]) => ev.evidence.includes(k)).map(([k, t]) =>
    `<figure><img src="api/evidence/${ev.key}/${k}.jpg" alt="${t}" onclick="zoom(this.src)"><figcaption>${t}</figcaption></figure>`).join('') + '</div>';
}

function videoTime(seconds) {
  if (seconds == null) return '—';
  const minutes = Math.floor(seconds / 60), remainder = seconds - minutes * 60;
  return `${String(minutes).padStart(2, '0')}:${remainder.toFixed(3).padStart(6, '0')}`;
}

function renderEvidenceFeed(container, events) {
  if (!events.length) {
    container.textContent = 'Evidence cards appear here as new anomalies are confirmed.';
    return;
  }
  if (!container.querySelector('[data-event-key]')) container.textContent = '';
  events.forEach(ev => {
    let card = container.querySelector(`[data-event-key="${ev.key}"]`);
    if (!card) {
      card = document.createElement('article');
      card.className = 'evidence-card';
      card.dataset.eventKey = ev.key;
      card.innerHTML = `<h3>${esc(ev.anomaly_id || ev.key)} <span class="chip" data-status></span></h3>
        <p class="small">Run ${ev.run} · first seen ${videoTime(ev.first_seen_s ?? ev.frame_s)} (frame ${ev.first_seen_frame ?? ev.frame ?? '—'}) · confirmed ${videoTime(ev.frame_s)} (frame ${ev.frame ?? '—'}) · track ${ev.tracking_id ?? '—'}</p>
        <p class="small">Foreign-material candidate · ${ev.localization === 'verified_object'
          ? `object score ${num(ev.score, 4)} (classifier on the object alone)`
          : `frame score ${num(ev.score, 4)} (approximate attention region, not per-object confidence)`}</p>
        <div data-images></div><p class="small bad" data-error></p>`;
      container.append(card);
    }
    $('[data-status]', card).textContent = ev.removed_utc ? 'Removal confirmed' : ev.tracking_status;
    $('[data-error]', card).textContent = ev.evidence_error ? `Evidence error: ${ev.evidence_error}` : '';
    const images = $('[data-images]', card), signature = ev.evidence.join();
    if (images.dataset.signature !== signature) {
      images.innerHTML = evidence(ev, [['snapshot', ev.localization === 'verified_object' ? 'Detected object' : 'Confirmed attention region (approximate)'],
        ['gradcam', 'Classifier attention, not an object mask'], ['crop', 'Region crop']]);
      images.dataset.signature = signature;
    }
  });
}

function zoom(src) {
  const d = document.createElement('div');
  d.className = 'zoom';
  d.innerHTML = `<img src="${src}">`;
  d.onclick = () => d.remove();
  document.body.append(d);
}

function wire(trace) {
  return (trace || []).map(t => `<div class="${t.direction}">+${num(t.at_ms, 2).padStart(7)} ms  ${esc(t.channel).padEnd(12)} ${t.direction} FC${String(t.fc).padStart(2, '0')}${t.address != null ? ` @${40001 + t.address}×${t.count}` : ''}${t.words ? ` [${t.words.join(',')}]` : ''}  <span class="muted">${esc(t.hex)}</span></div>`).join('') ||
    '<div class="muted">No Modbus frames yet.</div>';
}
