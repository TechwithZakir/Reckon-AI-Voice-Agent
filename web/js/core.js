/* Reckon AI Voice Agent console: shared core. Everything the console shows comes from the API; there is no sample data.
   Pages register themselves in App.PAGES (js/pages-*.js). The token is kept in memory only. */
(() => {
'use strict';
const App = window.App = { linesDown: [], PAGES: {}, ACT: {}, hooks: [], API: { token: null, user: '', auth: { mode: 'static', oidc: null } }, state: { lang: 'en', route: 'dashboard', theme: 'auto', skin: 'aura', kill: false, me: null, tenant: '' }, C: {} };
const { PAGES, ACT, API, state, C } = App;

/* ---------- helpers ---------- */
const $ = App.$ = (s, r = document) => r.querySelector(s);
const $$ = App.$$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = App.esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
App.fmtDur = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
const isBn = App.isBn = t => /[ঀ-৿]/.test(t);
App.tx = (t, cls = '') => `<span class="${isBn(String(t)) ? 'bn ' : ''}${cls}">${esc(t)}</span>`;
App.val = id => ($('#' + id) || {}).value || '';
App.cap = x => { x = String(x || '').replace(/_/g, ' '); return x.charAt(0).toUpperCase() + x.slice(1); };
App.when = iso => iso ? String(iso).replace('T', ' ').slice(0, 16) : '—';
App.hhmm = iso => { const d = new Date(iso); return isNaN(d) ? '—' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }); };
App.badge = (txt, cls = '') => `<span class="badge ${cls}">${esc(txt)}</span>`;
App.card = (title, body, right = '', cls = '') => `<section class="card ${cls}"><div class="card-head"><h2>${title}</h2>${right}</div><div class="card-body">${body}</div></section>`;
App.pageHead = (title, sub, right = '') => `<div class="page-head"><div><h1>${title}</h1>${sub ? `<p>${sub}</p>` : ''}</div><div class="btn-row">${right}</div></div>`;
App.selOpts = (opts, cur) => opts.map(o => { const [v, l] = Array.isArray(o) ? o : [o, o]; return `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(l)}</option>`; }).join('');
App.field = (label, inner, hint = '', cls = '') => `<div class="field ${cls}"><label>${label}</label>${inner}${hint ? `<span class="hint">${hint}</span>` : ''}</div>`;
App.outcomeBadge = o => App.badge(o, { Resolved: 'good', Handoff: 'info', Callback: 'warn', Abandoned: '' }[o] || '');
App.sentBadge = s => s == null ? '' : s <= -0.6 ? App.badge('Negative ' + s.toFixed(2), 'crit') : s < -0.2 ? App.badge('Uneasy ' + s.toFixed(2), 'warn') : s >= 0.4 ? App.badge('Positive +' + s.toFixed(2), 'good') : App.badge('Neutral ' + (s > 0 ? '+' : '') + s.toFixed(2));
App.langBadge = l => App.badge(l === 'bn' ? 'বাংলা' : l === 'en' ? 'English' : 'Mixed', 'accent');
const { badge, card, pageHead } = App;

/** Paging for long lists. page(key, rows, size) -> { rows: this page's rows, bar: the pager (empty when everything fits), row(cols): the pager as a table row }.
 *  The page number is kept per key; call App.pgReset(key) when a search or filter changes. */
const PG = App.PG = {};
App.pgReset = key => { PG[key] = 0; };
App.page = (key, rows, size = 15) => {
  const n = rows.length, pages = Math.max(1, Math.ceil(n / size)), p = Math.min(Math.max(PG[key] || 0, 0), pages - 1); PG[key] = p;
  const a = p * size, shown = rows.slice(a, a + size);
  const nums = [...new Set([0, p - 1, p, p + 1, pages - 1])].filter(i => i >= 0 && i < pages).sort((x, y) => x - y);
  const btns = nums.map((i, k) => `${k && i - nums[k - 1] > 1 ? '<span class="pg-gap">…</span>' : ''}<button class="btn sm${i === p ? ' primary' : ''}" data-act="pgGo" data-k="${esc(key)}" data-p="${i}" ${i === p ? 'aria-current="page"' : ''} aria-label="Page ${i + 1}">${i + 1}</button>`).join('');
  const bar = n <= size ? '' : `<nav class="pager" aria-label="Pages"><span class="small muted">${a + 1}–${a + shown.length} of ${n}</span><span class="pg-btns"><button class="btn sm" data-act="pgGo" data-k="${esc(key)}" data-p="${p - 1}" ${p === 0 ? 'disabled' : ''} aria-label="Previous page">‹</button>${btns}<button class="btn sm" data-act="pgGo" data-k="${esc(key)}" data-p="${p + 1}" ${p >= pages - 1 ? 'disabled' : ''} aria-label="Next page">›</button></span></nav>`;
  return { rows: shown, bar, row: cols => bar ? `<tr class="pg-row"><td colspan="${cols}">${bar}</td></tr>` : '' };
};

const ICON = App.ICON = {
  dashboard: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
  'live-calls': '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  calls: '<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .4 1.9.7 2.8a2 2 0 0 1-.5 2.1L8.1 9.9a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.8.7a2 2 0 0 1 1.7 2z"/>',
  'review-queue': '<path d="m9 11 3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
  analytics: '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>',
  dialer: '<path d="M15.5 4.5a8 8 0 0 1 4 4"/><path d="M15.5 8.5a4 4 0 0 1 2 2"/><path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7"/>',
  'try-agent': '<path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  'ask-ai': '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
  customers: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.9"/><path d="M16 3.1a4 4 0 0 1 0 7.8"/>',
  'crm-orders': '<path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/>',
  'crm-cases': '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  'crm-appointments': '<rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>',
  'knowledge-base': '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>',
  'agent-settings': '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
  'numbers-routing': '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="12" r="3"/><path d="M9 6h3a3 3 0 0 1 3 3"/><path d="M9 18h3a3 3 0 0 0 3-3"/>',
  integrations: '<path d="M21 2l-2 2m-7.6 7.6a5.5 5.5 0 1 1-7.8 7.8 5.5 5.5 0 0 1 7.8-7.8zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"/>',
  'users-roles': '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  sync: '<path d="M21 12a9 9 0 0 0-15.5-6.2L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 15.5 6.2L21 16"/><path d="M16 16h5v5"/>',
  audit: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/>',
  play: '<polygon points="6 4 20 12 6 20 6 4"/>', pause: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>',
  x: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
  spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>'
};
const icon = App.icon = (n, s = 18) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[n] || ''}</svg>`;

const I18N = App.I18N = {
  en: { dashboard: 'Dashboard', 'live-calls': 'Live calls', calls: 'Calls', 'review-queue': 'Review queue', analytics: 'Analytics', dialer: 'Dialer', 'try-agent': 'Try the agent', 'ask-ai': 'Ask AI',
    customers: 'Customers', 'crm-orders': 'Orders', 'crm-cases': 'Cases', 'crm-appointments': 'Appointments', 'knowledge-base': 'Knowledge base', 'agent-settings': 'Agent settings', 'numbers-routing': 'Numbers and routing',
    integrations: 'Integrations', 'users-roles': 'Users and access', sync: 'Sync', audit: 'Audit log', operate: 'Operate', data: 'Data', configure: 'Configure', admin: 'Admin', kill: 'Route all calls to humans', killOn: 'Kill switch on' },
  bn: { dashboard: 'ড্যাশবোর্ড', 'live-calls': 'চলমান কল', calls: 'কল লগ', 'review-queue': 'রিভিউ তালিকা', analytics: 'বিশ্লেষণ', dialer: 'ডায়ালার', 'try-agent': 'এজেন্টকে পরীক্ষা করুন', 'ask-ai': 'এআইকে জিজ্ঞাসা',
    customers: 'গ্রাহক', 'crm-orders': 'অর্ডার', 'crm-cases': 'কেস', 'crm-appointments': 'অ্যাপয়েন্টমেন্ট', 'knowledge-base': 'জ্ঞানভান্ডার', 'agent-settings': 'এজেন্ট সেটিংস', 'numbers-routing': 'নম্বর ও রাউটিং',
    integrations: 'সংযোগ', 'users-roles': 'ব্যবহারকারী ও অ্যাক্সেস', sync: 'সিঙ্ক', audit: 'অডিট লগ', operate: 'পরিচালনা', data: 'তথ্য', configure: 'কনফিগারেশন', admin: 'অ্যাডমিন', kill: 'সব কল মানুষের কাছে পাঠান', killOn: 'জরুরি সুইচ চালু' }
};
const t = App.t = k => (I18N[state.lang] && I18N[state.lang][k]) || I18N.en[k] || k;

const RANK = App.RANK = { viewer: 0, qa: 1, supervisor: 2, admin: 3 };
const NAV = App.NAV = [['operate', ['dashboard', 'live-calls', 'calls', 'review-queue', 'analytics', 'dialer', 'try-agent', 'ask-ai']], ['data', ['customers', 'crm-orders', 'crm-cases', 'crm-appointments', 'knowledge-base']],
  ['configure', ['agent-settings', 'numbers-routing', 'integrations']], ['admin', ['users-roles', 'sync', 'audit']]];

/* ---------- API client ---------- */
class ApiError extends Error { constructor(status, detail) { super(detail); this.status = status; } }
App.ApiError = ApiError;
const connected = App.connected = () => !!API.token;
async function api(path, opts = {}) {
  if (!API.token) throw new ApiError(401, 'Not connected');
  let res;
  try {
    res = await fetch('/api' + path, { method: opts.method || 'GET', headers: { 'Authorization': 'Bearer ' + API.token, ...(opts.body ? { 'Content-Type': 'application/json' } : {}) }, body: opts.body ? JSON.stringify(opts.body) : undefined });
  } catch (e) { throw new ApiError(0, 'The server did not answer. Is it still running?'); }
  if (res.status === 401) { API.token = null; state.me = null; try { sessionStorage.removeItem('va-session'); } catch (e) { /* ignore */ } apiBadge(); render(); throw new ApiError(401, local() ? 'Your session ended. Sign in again.' : 'Your session ended. Connect again.'); }
  if (!res.ok) {
    let d = res.statusText, refused = null;
    try { const j = await res.json(); refused = j.detail && j.detail.refused; d = typeof j.detail === 'string' ? j.detail : refused ? 'refused: ' + refused : JSON.stringify(j.detail || j); } catch (e) { /* keep statusText */ }
    const err = new ApiError(res.status, d); err.refused = refused; throw err;
  }
  return res.status === 204 ? null : res.json();
}
App.api = api;
App.errText = (e, what = 'do that') => e.status === 403 ? `Your role cannot ${what}.` : e.status === 0 ? e.message : e.message;

/* ---------- shell: modal, drawer, toast ---------- */
const closeOverlay = App.closeOverlay = () => { $('#overlay').innerHTML = ''; };
App.showModal = html => { $('#overlay').innerHTML = `<div class="scrim modal-scrim" data-act="scrimClose"><div class="modal" role="dialog" aria-modal="true">${html}</div></div>`; const f = $('#overlay input, #overlay textarea, #overlay select, #overlay .btn.primary'); if (f) f.focus(); };
App.showDrawer = html => { $('#overlay').innerHTML = `<div class="scrim" data-act="scrimClose"><aside class="drawer" role="dialog" aria-modal="true">${html}</aside></div>`; const f = $('#overlay .btn'); if (f) f.focus(); };
const toast = App.toast = msg => { const el = document.createElement('div'); el.className = 'toast'; el.textContent = msg; $('#toasts').appendChild(el); setTimeout(() => el.remove(), 3600); };

/** Join a LiveKit room with a token from the API. mic=false listens only. The returned room has disconnect(). */
App.joinRoom = async (j, mic) => {
  const lk = await import('https://cdn.jsdelivr.net/npm/livekit-client@2.9.0/+esm');
  const room = new lk.Room();
  room.on(lk.RoomEvent.TrackSubscribed, track => { if (track.kind === 'audio') document.body.appendChild(track.attach()); });
  await room.connect(j.url, j.token);
  if (mic) await room.localParticipant.setMicrophoneEnabled(true);
  return room;
};

/* ---------- gating ---------- */
const local = () => API.auth.mode === 'local';
const pwField = (id, label, hint = '', cls = '') => `<div class="field ${cls}"><label for="${id}">${label}</label><input id="${id}" type="password" autocomplete="${id.startsWith('su') || id.startsWith('pw') ? 'new-password' : 'current-password'}">${hint ? `<span class="hint">${hint}</span>` : ''}</div>`;
const connectCard = () => {
  const pw = (id, label, extra = '') => `<div class="field full"><label for="${id}">${label}</label><div class="pw-row"><input id="${id}" type="password" autocomplete="${id.startsWith('su') ? 'new-password' : 'current-password'}"><button type="button" class="btn" data-act="pwToggle" data-for="${id}" aria-label="Show or hide the password">Show</button></div>${extra ? `<span class="hint">${extra}</span>` : ''}</div>`;
  if (local() && API.auth.needs_setup) return card('Create the administrator', `<p>This is the first time the console is opened, so there are no accounts yet. Create the administrator account. You will use it to add everyone else.</p>
    <div class="form-grid"><div class="field full"><label for="su-name">Your name</label><input id="su-name" type="text" autocomplete="name"></div><div class="field full"><label for="su-user">Username</label><input id="su-user" type="text" autocomplete="username" placeholder="for example: zakir" autocapitalize="none"><span class="hint">Letters, digits, dot, dash or underscore.</span></div>
    ${pw('su-pass', 'Password', 'At least 10 characters. It is stored only as a one-way hash.')}${pw('su-pass2', 'Repeat the password')}</div>
    <div class="btn-row"><button class="btn primary" data-act="setupGo">Create administrator and sign in</button></div>`, '', 'landing-card');
  if (local()) return card('Sign in', `<div class="form-grid"><div class="field full"><label for="lg-user">Username</label><input id="lg-user" type="text" autocomplete="username" autocapitalize="none"></div>${pw('lg-pass', 'Password')}</div>
    <div class="btn-row"><button class="btn primary" data-act="loginGo" style="flex:1;justify-content:center">Sign in</button></div><p class="hint" style="margin-top:12px">Forgot your password? Ask an administrator to reset it.</p>`, '', 'landing-card');
  if (API.auth.mode === 'oidc' && API.auth.oidc) return card('Sign in', '<p>Use your company account.</p><div class="btn-row"><button class="btn primary" data-act="connectApi" style="flex:1;justify-content:center">Sign in with your company account</button></div>', '', 'landing-card');
  return card('Connect to the server', `<p>Enter the access token for this console to load your data. It is kept in this browser tab's memory only.</p><div class="field"><label for="tok">Access token</label><input id="tok" type="password" autocomplete="off" placeholder="Paste your access token"></div><div class="btn-row"><button class="btn primary" data-act="connectGo" style="flex:1;justify-content:center">Connect</button></div>`, '', 'landing-card');
};
const FEATURES = [['Verifies callers first', 'A code by SMS before any account detail is shared.', 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z'], ['Answers from your own data', 'Your customers, orders, appointments and approved articles.', 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z'],
  ['Knows when to hand over', 'Refunds, complaints, legal threats and upset callers go to a person.', 'M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z'], ['Every call is logged', 'Transcript, tools used, timing and outcome, ready to review.', 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h8'],
  ['You stay in control', 'Listen in, take over, send notes, or switch the agent off.', 'M22 12h-4l-3 9L9 3l-3 9H2'], ['Runs on your own server', 'Your data and keys stay with you, encrypted.', 'M5 12h14M5 12a7 7 0 0 1 14 0M5 12a7 7 0 0 0 14 0M12 5v14']];
const THEME_ICONS = { light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>', auto: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>', dark: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>' };
const THEME_LABELS = { light: 'Light theme', auto: 'Match system theme', dark: 'Dark theme' };
const landingHtml = () => `<div class="landing"><div class="landing-bar"><div class="brand"><img class="brand-logo" src="img/logo.png" alt="Reckon logo" width="34" height="34" onerror="this.onerror=null;this.src='img/logo.svg'"><div><b>Reckon AI Voice Agent</b><span>${esc(state.tenant || 'Voice agent')}</span></div></div>
  <div class="landing-tools"><div class="seg lang" role="group" aria-label="Interface language"><button data-act="setLang" data-lang="en" aria-pressed="${state.lang === 'en'}" title="English">EN</button><button data-act="setLang" data-lang="bn" aria-pressed="${state.lang === 'bn'}" class="bn" title="বাংলা">বা</button></div>
  <div class="seg" role="group" aria-label="Colour theme">${['light', 'auto', 'dark'].map(t => `<button class="theme-ico" data-act="setTheme" data-t="${t}" aria-pressed="${state.theme === t}" aria-label="${THEME_LABELS[t]}" title="${THEME_LABELS[t]}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${THEME_ICONS[t]}</svg></button>`).join('')}</div></div></div>
  <div class="landing-body"><div class="landing-hero"><span class="eyebrow">Reckon AI Voice Agent</span><h1>Answer every call, in Bangla and English.</h1>
    <p class="lead">An AI assistant that picks up your phone line, checks who is calling, answers from your own knowledge base, and hands over to your team when it should. This console is where you run it.</p>
    <ul class="landing-features">${FEATURES.map(f => `<li><span class="ico"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${f[2]}"/></svg></span><div><b>${f[0]}</b><span>${f[1]}</span></div></li>`).join('')}</ul></div>
  <div class="landing-card-wrap">${connectCard()}</div></div><div class="landing-foot">Sign in with the account your administrator gave you.<div class="maker">Reckon AI Voice Agent · Developed by <a href="https://www.reckon.tech" target="_blank" rel="noopener noreferrer">Reckon Technologies Ltd.</a></div></div></div>`;
App.refreshLines = async () => { if (!App.can('supervisor')) { App.linesDown = []; return; } try { App.linesDown = await api('/lines/status'); } catch (e) { App.linesDown = []; } try { drawBanners(); } catch (e) { /* the page is gone */ } };
App.can = min => connected() && state.me && RANK[state.me.role] >= RANK[min];
/** Wraps a page: not connected -> the connect card; role too low -> a plain explanation; otherwise the page. */
App.gate = (min, build) => {
  if (!connected()) return connectCard();
  if (state.me && RANK[state.me.role] < RANK[min]) return card('This page needs a higher role', `<p>It is for ${min === 'admin' ? 'administrators' : min + 's and above'}. You are signed in as <b>${esc(state.me.role)}</b>.</p>`);
  return build();
};
App.loading = () => card('Loading', '<p class="muted">Loading…</p>');
App.problem = msg => `<div class="banner crit problem"><div class="grow">${esc(msg)}</div></div>`;

/** Load data for a page into App.C[key], then repaint if that page is still open. `fn` returns the data; an error becomes C[key].err. */
App.load = async (key, fn, { force = false, ttl = 10000 } = {}) => {
  const c = C[key] || (C[key] = {});
  if (c.busy || (!force && c.at && Date.now() - c.at < ttl)) return c;
  c.busy = true;
  try { c.data = await fn(); c.err = null; } catch (e) { c.err = e.status === 403 ? 'Your role cannot see this.' : e.message; }
  c.busy = false; c.at = Date.now();
  const mine = PAGES[state.route] && (state.route === key || (PAGES[state.route].keys || []).some(k => k === key || key.startsWith(k.split(':')[0] + ':')));
  let typing = false;
  try { const ae = document.activeElement; typing = !!(ae && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName) && $('#view').contains(ae)); } catch (e) { return c; }  // the page is gone
  if (mine && !typing) render();  // never repaint under someone who is typing
  return c;
};
App.ready = key => C[key] && C[key].at && !C[key].busy ? C[key] : null;

/* ---------- nav, banners, render ---------- */
function visibleRoute(id) { const p = PAGES[id]; return p && (!state.me || RANK[state.me.role] >= RANK[p.min || 'viewer']); }
function drawNav() {
  if (!connected()) { $('#nav').innerHTML = ''; return; }  // nothing about the system is shown before sign-in
  $('#nav').innerHTML = NAV.map(g => { const items = g[1].filter(visibleRoute); return items.length ? `<div class="nav-group" style="margin-bottom:14px"><div class="nav-title">${t(g[0])}</div>${items.map(r => { const n = (PAGES[r].badge && PAGES[r].badge()) || 0; return `<a class="nav-link ${state.lang === 'bn' ? 'bn' : ''}" href="#${r}" data-act="navLink" ${state.route === r ? 'aria-current="page"' : ''}>${icon(r)}<span>${t(r)}</span>${n ? `<span class="nav-count">${n}</span>` : ''}</a>`; }).join('')}</div>` : ''; }).join('');
}
function drawBanners() {
  const b = [];
  if (state.kill) b.push(`<div class="banner crit"><div class="grow"><b>${t('killOn')}.</b> Every new call goes straight to a person. The agent is not answering.</div><button class="btn sm" data-act="killAsk">Turn off</button></div>`);
  App.linesDown.forEach(l => b.push(`<div class="banner ${l.state === 'failing' ? 'crit' : 'warn'}"><div class="grow"><b>Line ${esc(l.name)} is ${l.state === 'failing' ? 'failing' : 'out of service'}.</b> ${l.state === 'failing' ? 'Several calls in a row failed because of the line, not the customer.' : ''} ${l.covered_by.length ? (l.kind === 'inbound' ? 'Calls on other lines are unaffected: ' : 'Outbound calls use ') + esc(l.covered_by.join(', ')) + '.' : (l.kind === 'outbound' ? 'No other line has this caller ID: calls from it are refused.' : 'No other inbound line is in service.')}</div><button class="btn sm" data-act="go" data-to="numbers-routing">Open lines</button></div>`));
  $('#banners').innerHTML = b.join(''); $('#banners').style.display = b.length ? 'flex' : 'none';
  $('#tenant-dot').className = 'dot' + (state.kill ? ' crit' : connected() ? ' good' : ' warn');
  $('#kill-label').textContent = state.kill ? t('killOn') : t('kill');
  $('#kill-btn').style.display = connected() && state.me && RANK[state.me.role] >= RANK.admin ? '' : 'none';
}
function apiBadge() {
  const b = $('#api-btn'); if (!b) return;
  const on = connected(), oidc = API.auth.mode === 'oidc' && !!API.auth.oidc;
  b.textContent = on ? (local() ? 'Signed in' : 'API connected') + (API.user ? ' · ' + API.user : '') : (oidc || local()) ? 'Sign in' : 'Connect';
  b.title = on && local() ? 'Your account: change password or sign out' : on && oidc ? 'Click to sign out' : on ? 'Click to disconnect' : oidc ? 'Sign in with your company account' : 'Connect with an access token';
  b.setAttribute('aria-pressed', on);
  const av = $('.avatar'); if (av) { const who = API.user || (state.me && state.me.name) || ''; av.textContent = who ? (who.split(/[@\s.:_-]/)[0] || '?').slice(0, 2).toUpperCase() : '?'; av.title = who ? `Signed in as ${who}${state.me ? ', ' + state.me.role : ''}` : 'Not connected'; }
  const ts = $('#tenant-name'); if (ts) ts.textContent = state.tenant || 'Console';
}
let renderSeq = 0;
function render() {
  const h = (location.hash.slice(1) || 'dashboard');
  const route = h.startsWith('call-') ? 'calls' : PAGES[h] ? h : 'dashboard';
  const changed = route !== state.route || h !== state.hash;
  state.route = route; state.hash = h;
  if (changed) closeOverlay();
  const p = PAGES[route];
  const signedOut = !connected();
  document.body.classList.toggle('signed-out', signedOut);
  if (signedOut) {
    const typing = document.activeElement && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName) && $('#view').contains(document.activeElement);
    if (!typing || !$('#view .landing')) { $('#view').innerHTML = landingHtml(); const f = $('#lg-user') || $('#su-name') || $('#tok'); if (f && changed !== undefined && !('ontouchstart' in window)) f.focus({ preventScroll: true }); }
    drawNav(); drawBanners(); apiBadge(); $('#rail').classList.remove('open'); $('#rail-scrim').classList.remove('show'); document.body.classList.remove('nav-open'); App.hooks.forEach(f => f()); return;
  }
  const keep = changed ? 0 : window.scrollY;
  if (changed && connected()) Object.keys(C).forEach(k => { if (C[k].at && Date.now() - C[k].at > 3000 && (p.keys || []).some(pk => k === pk || k.startsWith(pk.split(':')[0] + ':'))) delete C[k]; });  // coming back to a page shows fresh data
  $('#view').innerHTML = p.view(h);
  drawNav(); drawBanners(); apiBadge();
  if (changed) { $('#rail').classList.remove('open'); $('#rail-scrim').classList.remove('show'); document.body.classList.remove('nav-open'); }  // the menu closes when you go somewhere, not when data arrives
  if (changed) { window.scrollTo(0, 0); $('#view').focus({ preventScroll: true }); } else window.scrollTo(0, keep);
  if (connected() && p.load) p.load(h);
  if (p.after) p.after(h);
  App.hooks.forEach(f => f());
  renderSeq++;
}
App.render = render;
const go = App.go = to => { if (location.hash.slice(1) === to) render(); else location.hash = to; };
window.addEventListener('hashchange', render);

/* ---------- actions shared by every page ---------- */
Object.assign(ACT, {
  go: el => go(el.dataset.to), navLink: () => { $('#rail').classList.remove('open'); $('#rail-scrim').classList.remove('show'); document.body.classList.remove('nav-open'); document.body.classList.remove('nav-open'); }, toggleRail: () => { const o = $('#rail').classList.toggle('open'); $('#rail-scrim').classList.toggle('show', o); document.body.classList.toggle('nav-open', o); },
  pwToggle: el => { const i = document.getElementById(el.dataset.for); if (!i) return; const show = i.type === 'password'; i.type = show ? 'text' : 'password'; el.textContent = show ? 'Hide' : 'Show'; },
  pgGo: el => { PG[el.dataset.k] = +el.dataset.p; App.render(); },
  closeOverlay, scrimClose: (el, e) => { if (e.target === el) closeOverlay(); },
  setLang: el => { state.lang = el.dataset.lang; document.documentElement.lang = state.lang === 'bn' ? 'bn' : 'en'; $$('[data-act="setLang"]').forEach(b => b.setAttribute('aria-pressed', b.dataset.lang === state.lang)); render(); },
  setTheme: el => { state.theme = el.dataset.t; applyTheme(); saveTheme(); },
  setSkin: () => { state.skin = state.skin === 'aura' ? 'classic' : 'aura'; applyTheme(); saveTheme(); },
  connectApi: () => {
    if (local()) { if (connected()) ACT.account(); else render(); return; }
    if (API.auth.mode === 'oidc' && API.auth.oidc) { if (connected()) { const out = API.auth.oidc.logout_url; if (out) location.assign(out); else location.reload(); } else signIn(); return; }
    if (connected()) { API.token = null; API.user = ''; state.me = null; Object.keys(C).forEach(k => delete C[k]); apiBadge(); render(); return; }
    App.showModal(`<h2 style="font-size:17px">Connect to the server</h2><p class="muted">The token is kept in this browser tab's memory only. Reloading the page asks again.</p>
      <div class="field"><label for="tok">Access token</label><input id="tok" type="password" autocomplete="off" placeholder="Paste your access token"></div>
      <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="connectGo">Connect</button></div>`);
  },
  accountAvatar: () => { if (connected() && local()) ACT.account(); },
  connectGo: async () => { const tok = App.val('tok').trim(); if (!tok) { toast('Paste a token first'); return; } API.token = tok; if (await afterConnect()) closeOverlay(); },
  killAsk: () => App.showModal(`<h2 style="font-size:17px">${state.kill ? 'Turn the kill switch off?' : 'Route all calls to humans?'}</h2><p>${state.kill ? 'The agent will start answering new calls again.' : 'Every new call will go straight to a person and the agent will stop answering. Calls in progress are not interrupted.'}</p><div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn ${state.kill ? 'primary' : 'danger'}" data-act="killSet">${state.kill ? 'Turn off' : 'Route to humans'}</button></div>`),
  killSet: async () => {
    try { const r = await api('/ops/kill-switch', { method: 'POST', body: { on: !state.kill } }); state.kill = r.on; closeOverlay(); drawBanners(); toast(state.kill ? 'Kill switch on: new calls go to people' : 'Kill switch off: the agent is answering again'); }
    catch (e) { toast(App.errText(e, 'change the kill switch')); }
  }
});
/* accounts (auth.mode: local) */
const session = tok => { API.token = tok; try { sessionStorage.setItem('va-session', tok); } catch (e) { /* the session then lasts until reload */ } };
async function accountPost(path, body) {
  let res; try { res = await fetch('/api' + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }); } catch (e) { throw new ApiError(0, 'The server did not answer. Is it still running?'); }
  let j = {}; try { j = await res.json(); } catch (e) { /* no body */ }
  if (!res.ok) throw new ApiError(res.status, typeof j.detail === 'string' ? j.detail : 'Request failed (' + res.status + ')');
  return j;
}
const enter = async j => { session(j.token); API.user = j.user.name; if (!(await afterConnect())) toast('Could not sign in. Try again.'); };
Object.assign(ACT, {
  loginGo: async () => {
    const u = App.val('lg-user').trim(), p = App.val('lg-pass'); if (!u || !p) { toast('Enter your username and password'); return; }
    try { await enter(await accountPost('/auth/login', { username: u, password: p })); } catch (e) { toast(e.message); const f = $('#lg-pass'); if (f) f.value = ''; }
  },
  setupGo: async () => {
    const name = App.val('su-name').trim(), u = App.val('su-user').trim(), p = App.val('su-pass');
    if (!name || !u) { toast('Enter your name and a username'); return; }
    if (p !== App.val('su-pass2')) { toast('The two passwords are different'); return; }
    try { await enter(await accountPost('/auth/setup', { username: u, name, password: p })); API.auth.needs_setup = false; } catch (e) { toast(e.message); if (e.status === 409) { API.auth.needs_setup = false; render(); } }
  },
  account: () => App.showModal(`<h2 style="font-size:17px">${esc(API.user || (state.me && state.me.name) || 'Account')}</h2><p class="muted">Signed in as <b>${esc(state.me ? state.me.username : '')}</b>, role <b>${esc(state.me ? state.me.role : '')}</b>.</p>
    <h3 style="font-size:14px;margin:14px 0 6px">Change your password</h3><div class="form-grid">${pwField('pw-cur', 'Current password')}${pwField('pw-new', 'New password', 'At least 10 characters.')}${pwField('pw-new2', 'Repeat the new password')}</div>
    <div class="btn-row" style="justify-content:space-between;margin-top:12px"><button class="btn danger" data-act="signOut">Sign out</button><span><button class="btn" data-act="closeOverlay">Close</button> <button class="btn primary" data-act="pwSave">Change password</button></span></div>`),
  pwSave: async () => {
    if (App.val('pw-new') !== App.val('pw-new2')) { toast('The two new passwords are different'); return; }
    try { await api('/auth/password', { method: 'POST', body: { current: App.val('pw-cur'), new: App.val('pw-new') } }); closeOverlay(); toast('Password changed. Your other sign-ins were ended.'); } catch (e) { toast(e.message); }
  },
  signOut: async () => {
    try { await api('/auth/logout', { method: 'POST' }); } catch (e) { /* the session may already be gone */ }
    API.token = null; API.user = ''; state.me = null; state.kill = false; Object.keys(C).forEach(k => delete C[k]);
    try { sessionStorage.removeItem('va-session'); } catch (e) { /* ignore */ }
    closeOverlay(); apiBadge(); render(); toast('Signed out');
  }
});
document.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.target.id === 'lg-user' || e.target.id === 'lg-pass')) { e.preventDefault(); ACT.loginGo(); } });
document.addEventListener('click', e => { const el = e.target.closest('[data-act]'); if (!el || el.disabled) return; const fn = ACT[el.dataset.act]; if (!fn) return; if (el.tagName === 'A' && el.dataset.act === 'navLink') return; fn(el, e); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && $('#overlay').innerHTML) { closeOverlay(); return; }
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('tr.clickable[data-act]')) { e.preventDefault(); e.target.click(); }
  if (e.key === 'Enter' && e.target.id === 'tok') { e.preventDefault(); ACT.connectGo(); }
});

/* typed input on any control with data-inp="name" goes to App.INP[name](element) */
const INP = App.INP = {};
const onInput = e => { const k = e.target.dataset && e.target.dataset.inp; if (k && INP[k]) INP[k](e.target, e); };
document.addEventListener('input', onInput);
document.addEventListener('change', onInput);

/* ---------- connect, sign-in (OIDC authorization code with PKCE; the token stays in memory) ---------- */
async function afterConnect() {
  try { state.me = await api('/me'); } catch (e) { API.token = null; state.me = null; apiBadge(); toast(e.status === 401 ? 'That token was not accepted.' : e.message); return false; }
  API.user = API.user || state.me.name;
  try { state.kill = (await api('/ops/kill-switch')).on; } catch (e) { /* needs viewer: always allowed once connected */ }
  Object.keys(C).forEach(k => delete C[k]);
  apiBadge(); render(); App.refreshLines();
  return true;
}
App.afterConnect = afterConnect;
const b64url = buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const jwtClaims = tk => { try { return JSON.parse(decodeURIComponent(escape(atob(tk.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))))); } catch (e) { return {}; } };
async function signIn() {
  const o = API.auth.oidc, rnd = n => b64url(crypto.getRandomValues(new Uint8Array(n)));
  const verifier = rnd(48), st = rnd(24), redirect = location.origin + location.pathname;
  const challenge = b64url(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)));
  sessionStorage.setItem('pkce', JSON.stringify({ verifier, state: st, redirect, route: location.hash.slice(1) }));  // only needed to survive the round trip to the identity provider
  const q = new URLSearchParams({ response_type: 'code', client_id: o.client_id, redirect_uri: redirect, scope: o.scope, state: st, code_challenge: challenge, code_challenge_method: 'S256' });
  (window.__signinRedirect || (u => location.assign(u)))(o.authorize_url + (o.authorize_url.includes('?') ? '&' : '?') + q);
}
async function finishSignIn(q) {
  const saved = JSON.parse(sessionStorage.getItem('pkce') || 'null');
  sessionStorage.removeItem('pkce');
  history.replaceState(null, '', location.pathname + (saved && saved.route ? '#' + saved.route : ''));  // the one-time code must not stay in the address bar
  if (q.get('error')) { toast('Sign-in was not completed: ' + (q.get('error_description') || q.get('error'))); return; }
  if (!saved || saved.state !== q.get('state')) { toast('Sign-in could not be checked. Try again.'); return; }
  const o = API.auth.oidc;
  try {
    const r = await fetch(o.token_url, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ grant_type: 'authorization_code', code: q.get('code'), redirect_uri: saved.redirect, client_id: o.client_id, code_verifier: saved.verifier }) });
    if (!r.ok) throw new Error('token endpoint ' + r.status);
    const tk = await r.json(), tok = tk[o.use_token] || tk.access_token || tk.id_token;
    if (!tok) throw new Error('no token in the response');
    const who = jwtClaims(tk.id_token || tok);
    API.token = tok; API.user = who.email || who.name || who.sub || '';
    await afterConnect();
  } catch (e) { toast('Sign-in failed. Try again, or ask an admin for a token.'); }
}

/* ---------- theme ---------- */
try { const th = localStorage.getItem('va-theme'), sk = localStorage.getItem('va-skin'); if (['light', 'auto', 'dark'].includes(th)) state.theme = th; if (['aura', 'classic'].includes(sk)) state.skin = sk; } catch (e) { /* storage can be unavailable */ }
function applyTheme() {
  const r = document.documentElement;
  if (state.theme === 'auto') r.removeAttribute('data-theme'); else r.setAttribute('data-theme', state.theme);
  r.setAttribute('data-skin', state.skin);
  $$('[data-act="setTheme"]').forEach(b => b.setAttribute('aria-pressed', b.dataset.t === state.theme));
  $$('[data-act="setSkin"]').forEach(b => { b.setAttribute('aria-pressed', state.skin === 'aura'); b.title = 'Aura AI theme: ' + (state.skin === 'aura' ? 'on' : 'off (Classic)'); });
}
const saveTheme = () => { try { localStorage.setItem('va-theme', state.theme); localStorage.setItem('va-skin', state.skin); } catch (e) { /* ignore */ } };

/* ---------- start ---------- */
App.start = async () => {
  applyTheme();
  try { API.auth = await (await fetch('/api/auth/config')).json(); state.tenant = API.auth.company || API.auth.tenant || ''; } catch (e) { /* the page still opens; connecting will say what is wrong */ }
  const q = new URLSearchParams(location.search);
  if (API.auth.mode === 'oidc' && API.auth.oidc && (q.get('code') || q.get('error'))) await finishSignIn(q);
  if (local()) {
    let saved = null; try { saved = sessionStorage.getItem('va-session'); } catch (e) { /* ignore */ }
    if (saved) { API.token = saved; if (!(await afterConnect())) { try { sessionStorage.removeItem('va-session'); } catch (e) { /* ignore */ } } }
  }
  apiBadge(); render();
};
setInterval(async () => {  // another admin may flip the kill switch: keep the banner honest
  if (!connected() || document.hidden) return;
  try { const r = await api('/ops/kill-switch'); if (r.on !== state.kill) { state.kill = r.on; drawBanners(); } } catch (e) { /* signed out or offline */ }
  App.refreshLines();
}, 30000);
})();
