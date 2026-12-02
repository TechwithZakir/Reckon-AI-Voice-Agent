/* Operate pages: Dashboard, Live calls, Calls, Review queue, Analytics, Dialer, Try the agent, Ask AI. Every figure comes from the API. */
(() => {
'use strict';
const App = window.App, { PAGES, ACT, INP, C, state, api, esc, tx, badge, card, pageHead, gate, load, loading, problem, selOpts, val, toast, fmtDur, when, hhmm, cap } = App;
const t = App.t;
const shown = (key, build) => { const c = App.ready(key); return !c ? loading() : c.err ? problem(c.err) : build(c.data); };
const pct = v => v == null ? '—' : v + '%';
const dayLabel = iso => { const d = new Date(iso + 'T12:00:00'); return d.toLocaleDateString([], { month: 'short', day: 'numeric' }); };
const outcomeOf = o => cap(o);

/* ---------- Dashboard ---------- */
PAGES.dashboard = {
  min: 'viewer', keys: ['dash:analytics', 'dash:ready', 'dash:live', 'dash:insights'],
  load() {
    load('dash:analytics', () => api('/analytics?days=7')); load('dash:ready', () => api('/ops/readiness'));
    load('dash:live', () => api('/live')); load('dash:insights', () => api('/ai/insights'), { ttl: 60000 });
  },
  view: () => pageHead(t('dashboard'), 'What is happening on your calls, from the call log.', '<button class="btn" data-act="dashRefresh">Refresh</button>') + gate('viewer', () => {
    const a = App.ready('dash:analytics'), r = App.ready('dash:ready');
    if (!a) return loading();
    if (a.err) return problem(a.err);
    const d = a.data, T = d.totals, today = d.today, y = d.yesterday_calls;
    const cs = d.csat || {}, co = d.cost;
    const kpis = [
      ['Calls today', String(today.calls), y == null ? '' : y === 0 ? 'No calls yesterday' : (today.calls - y >= 0 ? '+' : '') + (today.calls - y) + ' vs yesterday', '', d.per_day.map(x => x.calls)],
      ['Containment, 7 days', pct(T.containment), 'Resolved without a person', '', d.per_day.map(x => x.calls ? 100 * x.resolved / x.calls : 0)],
      ['Median first reply', T.latency_p50_s == null ? '—' : T.latency_p50_s + ' s', 'Budget 1.0 s', T.latency_p50_s != null && T.latency_p50_s > 1 ? 'down' : '', []],
      ['Handoffs, 7 days', pct(T.handoff_rate), T.handoff + ' of ' + T.calls + ' calls', '', d.per_day.map(x => x.calls ? 100 * x.handoff / x.calls : 0)],
      ['Satisfaction', cs.average == null ? '—' : cs.average + ' / 5', cs.count ? 'From ' + cs.count + ' rating' + (cs.count === 1 ? '' : 's') : 'Turn on the survey in Agent settings', '', []],
      ['Cost per call', co && co.per_call != null ? co.currency + co.per_call : '—', co ? (co.currency + co.total + ' in 7 days') : 'Enter your prices in Agent settings', '', co ? co.per_day.map(x => x.per_call || 0) : []]];
    const out = [['Resolved', today.resolved, 'var(--good)'], ['Handoff', today.handoff, 'var(--info)'], ['Callback', today.callback, 'var(--c2)'], ['Abandoned', today.abandoned, 'var(--muted)']];
    const live = App.ready('dash:live'), ins = App.ready('dash:insights');
    const checks = r && !r.err ? r.data.items : [];
    const todo = checks.filter(i => !i.ok), reqAll = checks.filter(i => i.need === 'required'), reqTodo = reqAll.filter(i => !i.ok), reqDone = reqAll.length - reqTodo.length;
    const attention = [];
    if (state.kill) attention.push(['crit', 'The kill switch is on: every new call goes to a person.', 'dashboard', 'Turn it off from the top bar']);
    (live && !live.err ? live.data : []).filter(x => x.sent <= -0.6 && !x.human).forEach(x => attention.push(['crit', `${x.name} is upset on a call right now (sentiment ${x.sent.toFixed(2)}). A transfer is suggested.`, 'live-calls', 'Open live calls']));
    if (T.calls >= 5 && T.handoff_rate != null && T.handoff_rate > 40) attention.push(['warn', `${T.handoff_rate}% of calls in the last 7 days were handed to a person.`, 'analytics', 'Open analytics']);
    if (T.latency_p50_s != null && T.latency_p50_s > 1) attention.push(['warn', `The median first reply is ${T.latency_p50_s} s, above the 1.0 s budget.`, 'analytics', 'Open analytics']);
    if (T.negative_calls) attention.push(['info', `${T.negative_calls} call${T.negative_calls === 1 ? '' : 's'} had very negative sentiment in the last 7 days.`, 'calls', 'Open calls']);
    return `<div class="grid g-6">${kpis.map((k, i) => `<div class="card kpi"><span class="label">${k[0]}</span><span class="value">${k[1]}</span><span class="sub ${k[3]}">${esc(k[2])}</span>${App.spark(k[4])}</div>`).join('')}</div>
    <div class="grid g-main"><div style="display:flex;flex-direction:column;gap:16px;min-width:0">
      ${card('Calls by hour today', App.barChart(d.today_by_hour, d.today_by_hour.map((_, h) => String(h)), 'Calls by hour today'), badge(today.calls + ' today'))}
      ${card('Outcomes today', today.calls ? `<div class="stack" role="img" aria-label="Outcomes today">${out.map(o => `<i style="width:${o[1] / today.calls * 100}%;background:${o[2]}" title="${o[0]} ${o[1]}"></i>`).join('')}</div><div class="legend" style="margin-top:12px">${out.map(o => `<span style="--sw:${o[2]}">${o[0]} <b class="num">${o[1]}</b></span>`).join('')}</div>` : '<div class="empty">No calls today.</div>')}
    </div><div style="display:flex;flex-direction:column;gap:16px;min-width:0">
      ${card('Needs attention', attention.length ? `<div class="list" style="margin:-14px -16px -16px">${attention.map(a => `<div class="list-item"><span class="stripe ${a[0]}"></span><div style="flex:1;min-width:0"><div>${esc(a[1])}</div><button class="btn sm ghost" style="padding-left:0;color:var(--accent)" data-act="go" data-to="${a[2]}">${a[3]} →</button></div></div>`).join('')}</div>` : '<p class="muted">Nothing needs attention right now.</p>', attention.length ? badge(String(attention.length), 'warn') : badge('All clear', 'good'))}
      ${card(reqTodo.length ? 'Set up for real calls' : 'Setup', checks.length ? `<div class="list" style="margin:-14px -16px -16px">${checks.map(i => `<div class="list-item"><span class="stripe ${i.ok ? 'good' : i.need === 'required' ? 'warn' : ''}"></span><div style="flex:1;min-width:0"><div class="btn-row" style="gap:6px"><b>${esc(i.label)}</b>${i.need === 'required' ? badge('Required', 'accent') : i.need === 'recommended' ? badge('Recommended') : badge('Optional')}</div><div class="small muted">${esc(i.ok ? i.detail : (i.why ? i.detail + ' ' + i.why : i.detail))}</div>${!i.ok && i.page ? `<button class="btn sm ghost" style="padding-left:0;color:var(--accent)" data-act="go" data-to="${i.page}">Open →</button>` : ''}</div></div>`).join('')}</div>` : '<p class="muted">Loading…</p>', reqTodo.length ? badge((reqDone) + ' of ' + reqAll.length + ' required ready', 'warn') : badge('Ready for calls', 'good'))}
      ${card('Live now', live && !live.err && live.data.length ? `<div class="list" style="margin:-14px -16px -16px">${live.data.slice(0, 5).map(c => `<button class="list-item click" data-act="go" data-to="live-calls"><span class="stripe ${c.sent <= -0.6 ? 'crit' : 'good'}"></span><div style="flex:1;min-width:0">${esc(c.name)}<div class="small muted">${esc(c.intent)}</div></div>${App.sentBadge(c.sent)}</button>`).join('')}</div>` : '<div class="empty">No calls in progress.</div>')}
      ${card('AI insights', ins && !ins.err ? (ins.data.length ? `<ul style="margin:0;padding-left:18px;display:flex;flex-direction:column;gap:8px">${ins.data.map(i => `<li>${esc(i.text)}</li>`).join('')}</ul>` : '<p class="muted">Nothing to flag.</p>') : '<p class="muted">Loading…</p>', '<span class="hint">Suggestions can be wrong. Check before acting.</span>')}
    </div></div>
    <div class="grid g-2">${card('Intent mix, 7 days', App.hbars(Object.entries(d.intents).map(([l, v]) => ({ l, v }))))}${card('Languages, 7 days', App.hbars(Object.entries(d.languages).map(([l, v]) => ({ l: l === 'bn' ? 'Bangla' : l === 'en' ? 'English' : 'Mixed', v }))))}
      ${card('Why calls were handed over', App.hbars(Object.entries(d.handoff_reasons).map(([l, v]) => ({ l: cap(l), v }))))}
      ${card('Time to first reply, median', T.latency_p50_s == null ? '<div class="empty">No timed replies yet.</div>' : `<div class="lat-track" style="height:18px" role="img" aria-label="Median ${T.latency_p50_s} seconds against a 1 second budget"><i class="seg-i" style="left:0;width:${Math.min(T.latency_p50_s, 1.2) / 1.2 * 100}%;background:${T.latency_p50_s > 1 ? 'var(--crit)' : 'var(--accent)'}"></i><i class="budget" style="left:${1 / 1.2 * 100}%"></i></div><div class="row-between small muted" style="margin:6px 0 0"><span>0</span><span>Budget 1.0 s</span><span>1.2 s</span></div>`, T.latency_p50_s == null ? '' : badge(T.latency_p50_s + ' s', T.latency_p50_s > 1 ? 'crit' : 'good'))}</div>`;
  })
};
Object.assign(ACT, { dashRefresh: () => { ['dash:analytics', 'dash:ready', 'dash:live', 'dash:insights'].forEach(k => delete C[k]); App.render(); } });

/* ---------- Live calls ---------- */
state.liveSel = null;
const liveSecs = c => c.started_at ? Math.max(0, (Date.now() - new Date(c.started_at)) / 1000) : 0;
const liveStage = c => c.human ? 'With a person' : /handoff/.test(c.intent) ? 'Handoff' : 'With the agent';
PAGES['live-calls'] = {
  min: 'viewer', badge: () => { const c = App.ready('live-calls'); return c && !c.err ? c.data.filter(x => x.sent <= -0.6 && !x.human).length : 0; },
  load() { load('live-calls', () => api('/live'), { ttl: 4000 }); },
  view: () => pageHead(t('live-calls'), 'Calls in progress right now, as the agent reports them. Select one to follow it.', `<span class="badge good">${(App.ready('live-calls') && !App.ready('live-calls').err) ? App.ready('live-calls').data.length : 0} in progress</span>`) + gate('viewer', () => shown('live-calls', list => {
    if (!list.length) return card('No calls in progress', '<p class="muted">When the agent answers or places a call it appears here within a few seconds, with what is being said. Calls are shown only while they are going on; afterwards they are under Calls.</p>');
    const c = list.find(x => x.id === state.liveSel) || list[0];
    return `<div class="grid g-split"><div class="card"><div id="live-list" class="list">${list.map(x => `<button class="list-item click ${x.id === c.id ? 'sel' : ''}" data-act="liveSel" data-id="${esc(x.id)}"><span class="stripe ${x.sent <= -0.6 ? 'crit' : x.sent < -0.2 ? 'warn' : 'good'}"></span><div style="flex:1;min-width:0"><div class="row-between"><b>${esc(x.name)}</b><span class="mono num" data-live-dur="${esc(x.id)}">${fmtDur(liveSecs(x))}</span></div><div class="small muted">${esc(x.intent)}</div><div class="btn-row" style="margin-top:6px">${badge(liveStage(x), x.human ? 'info' : '')}${x.sent <= -0.6 && !x.human ? badge('Escalation suggested', 'crit') : ''}</div></div></button>`).join('')}</div></div>
      <div class="card"><div class="card-head"><div><h2>${esc(c.name)}</h2><div class="btn-row" style="margin-top:6px">${badge(c.intent)}${badge(liveStage(c), c.human ? 'info' : '')}<span class="mono num muted" data-live-dur="${esc(c.id)}">${fmtDur(liveSecs(c))}</span></div></div></div><div class="card-body" style="display:flex;flex-direction:column;gap:14px">
        <div><div class="row-between small muted" style="margin-bottom:6px"><span>Sentiment</span><span>${c.sent.toFixed(2)}</span></div><div class="meter" role="img" aria-label="Sentiment ${c.sent.toFixed(2)}"><i style="left:${(c.sent + 1) / 2 * 100}%"></i></div></div>
        ${c.sent <= -0.6 && !c.human ? '<div class="banner crit"><div class="grow">Sentiment is below the escalation threshold. The agent offers a transfer on its next turn.</div></div>' : ''}
        ${App.can('qa') ? `<div class="transcript" id="live-tr" aria-live="off">${c.turns.length ? c.turns.map(x => `<div class="turn ${x.who === 'agent' ? 'agent' : 'caller'}"><span class="who">${x.who === 'agent' ? 'Agent' : 'Caller'}</span><div class="bubble">${tx(x.text || '')}</div></div>`).join('') : '<div class="empty">Nothing said yet.</div>'}</div>` : '<p class="muted small">What is being said is shown to QA reviewers and above.</p>'}
        ${App.can('supervisor') ? liveControls(c) : ''}</div></div></div>`;
  }))
};
const LC = state.livectl = { id: null, room: null, mode: null };
const liveControls = c => {
  const mine = LC.room && LC.id === c.id;
  return `<div class="btn-row">${mine ? `<button class="btn ${LC.mode === 'talk' ? 'primary' : ''}" data-act="liveStop">${LC.mode === 'talk' ? 'Hand back to the agent' : 'Stop listening'}</button>${LC.mode === 'talk' ? '<span class="badge info">You are speaking to the caller</span>' : '<span class="badge accent">You are listening. The caller cannot hear you.</span>'}`
    : `<button class="btn" data-act="liveListen" data-id="${esc(c.id)}">Listen in</button><button class="btn primary" data-act="liveTakeoverAsk" data-id="${esc(c.id)}" ${c.human ? 'disabled' : ''}>${t('takeover')}</button>`}<button class="btn" data-act="liveNote" data-id="${esc(c.id)}">Send note to agent</button></div>
    <p class="small muted">Listening is one-way. A note is read by the agent before its next reply and is never heard by the caller. Taking over stops the agent and puts your microphone on the call.</p>`;
};
const leaveLive = () => { try { if (LC.room) LC.room.disconnect(); } catch (e) { /* already gone */ } LC.id = LC.room = LC.mode = null; };
Object.assign(ACT, {
  liveListen: async el => { try { const j = await api(`/live/${encodeURIComponent(el.dataset.id)}/listen`, { method: 'POST' }); leaveLive(); LC.room = await App.joinRoom(j, false); LC.id = el.dataset.id; LC.mode = 'listen'; toast('You are listening in. The caller cannot hear you.'); } catch (e) { toast(App.errText(e, 'listen in')); } App.render(); },
  liveTakeoverAsk: el => App.showModal(`<h2 style="font-size:17px">Take over this call?</h2><p>The agent stops speaking at once and your microphone goes on the call. The agent keeps the transcript and the verified identity, and you can hand the call back.</p><div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="liveTakeover" data-id="${esc(el.dataset.id)}">Take over</button></div>`),
  liveTakeover: async el => { App.closeOverlay(); try { const j = await api(`/live/${encodeURIComponent(el.dataset.id)}/takeover`, { method: 'POST' }); leaveLive(); LC.room = await App.joinRoom(j, true); LC.id = el.dataset.id; LC.mode = 'talk'; toast('You are now speaking. The agent has stopped.'); } catch (e) { toast(App.errText(e, 'take over calls')); } App.render(); },
  liveStop: async () => { const id = LC.id, talk = LC.mode === 'talk'; leaveLive(); if (talk) { try { await api(`/live/${encodeURIComponent(id)}/resume`, { method: 'POST' }); toast('The agent has taken the call back.'); } catch (e) { toast(App.errText(e, 'hand the call back')); } } App.render(); },
  liveNote: el => App.showModal(`<h2 style="font-size:17px">Send a note to the agent</h2><p class="muted">The caller cannot hear this. The agent reads it before its next reply.</p><div class="field"><label for="ln-t">Note</label><textarea id="ln-t" maxlength="500" placeholder="For example: offer a callback from the billing team"></textarea></div><div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="liveNoteSend" data-id="${esc(el.dataset.id)}">Send note</button></div>`),
  liveNoteSend: async el => { const text = val('ln-t').trim(); if (!text) { toast('Write a note first'); return; } try { await api(`/live/${encodeURIComponent(el.dataset.id)}/note`, { method: 'POST', body: { note: text } }); App.closeOverlay(); toast('Note sent to the agent'); } catch (e) { toast(App.errText(e, 'send notes')); } }
});
ACT.liveSel = el => { state.liveSel = el.dataset.id; App.render(); const tr = document.getElementById('live-tr'); if (tr) tr.scrollTop = tr.scrollHeight; };
setInterval(() => { if (state.route === 'live-calls' && App.connected() && !document.hidden) load('live-calls', () => api('/live'), { force: true }).then(() => { const tr = document.getElementById('live-tr'); if (tr) tr.scrollTop = tr.scrollHeight; }); }, 4000);
setInterval(() => { document.querySelectorAll('[data-live-dur]').forEach(el => { const c = ((App.ready('live-calls') || {}).data || []).find(x => x.id === el.dataset.liveDur); if (c) el.textContent = fmtDur(liveSecs(c)); }); }, 1000);

/* ---------- Calls ---------- */
const CF = state.callF = { q: '', lang: 'all', outcome: 'all', intent: 'all' }, callTab = { v: 'transcript' };
const filteredCalls = list => { const q = CF.q.trim().toLowerCase(); return list.filter(c => (CF.lang === 'all' || c.lang === CF.lang) && (CF.outcome === 'all' || cap(c.outcome) === CF.outcome) && (CF.intent === 'all' || c.intent === CF.intent) && (!q || (c.customer + c.caller + c.id + c.intent).toLowerCase().includes(q))); };
const callRows = list => { const rows = filteredCalls(list), pg = App.page('calls', rows, 20); return rows.length ? pg.rows.map(c => `<tr class="clickable" data-act="openCall" data-id="${esc(c.id)}" tabindex="0"><td class="mono">${esc(c.id)}</td><td class="num">${hhmm(c.started_at)}<div class="small muted">${esc((c.started_at || '').slice(0, 10))}</div></td><td>${esc(c.customer)}<div class="mono muted">${esc(c.caller)}</div></td><td>${App.langBadge(c.lang)}</td><td>${esc(c.intent || '—')}</td><td>${App.outcomeBadge(outcomeOf(c.outcome))}</td><td class="r num">${fmtDur(c.dur)}</td><td>${App.sentBadge(c.sent)}</td></tr>`).join('') + pg.row(8) : '<tr><td colspan="8"><div class="empty">No calls match.</div></td></tr>'; };
PAGES.calls = {
  min: 'viewer', keys: ['calls', 'call:detail', 'testset'],
  after(h) { if (!h.startsWith('call-')) { if (PL.audio) PL.audio.pause(); } else updatePlayer(); },
  load(h) { load('calls', () => api('/calls')); if (App.can('qa')) load('testset', () => api('/testset'), { ttl: 5000 }); if (h.startsWith('call-') && App.can('qa')) { const id = h.slice(5); load('call:' + id, () => api('/calls/' + encodeURIComponent(id)), { ttl: 60000 }); } },
  view(h) {
    if (h.startsWith('call-')) return callDetail(h.slice(5));
    return pageHead(t('calls'), 'Every call the agent handled: transcript, tools it used and the outcome.') + gate('viewer', () => shown('calls', list => {
      const intents = [...new Set(list.map(c => c.intent).filter(Boolean))];
      return `<div class="card"><div class="card-body"><div class="toolbar">
        <div class="field"><label for="cf-q">Search</label><input id="cf-q" type="search" placeholder="Name, number, call ID" value="${esc(CF.q)}" data-inp="callQ"></div>
        <div class="field"><label for="cf-l">Language</label><select id="cf-l" data-inp="callLang">${selOpts([['all', 'All'], ['bn', 'Bangla'], ['en', 'English'], ['mix', 'Mixed']], CF.lang)}</select></div>
        <div class="field"><label for="cf-o">Outcome</label><select id="cf-o" data-inp="callOutcome">${selOpts([['all', 'All'], 'Resolved', 'Handoff', 'Callback', 'Abandoned'], CF.outcome)}</select></div>
        <div class="field"><label for="cf-i">Intent</label><select id="cf-i" data-inp="callIntent">${selOpts([['all', 'All'], ...intents], CF.intent)}</select></div></div></div>
        <div class="table-wrap"><table><thead><tr><th>Call</th><th>Time</th><th>Caller</th><th>Language</th><th>Intent</th><th>Outcome</th><th class="r">Duration</th><th>Sentiment</th></tr></thead><tbody id="calls-body">${list.length ? callRows(list) : '<tr><td colspan="8"><div class="empty">No calls yet. Calls appear here when the agent answers or places one.</div></td></tr>'}</tbody></table></div></div>`;
    }));
  }
};
const repaintCalls = () => { App.pgReset('calls'); const c = App.ready('calls'); if (c && !c.err && $b()) $b().innerHTML = callRows(c.data); };
const $b = () => document.getElementById('calls-body');
Object.assign(INP, { callQ: e => { CF.q = e.value; repaintCalls(); }, callLang: e => { CF.lang = e.value; repaintCalls(); }, callOutcome: e => { CF.outcome = e.value; repaintCalls(); }, callIntent: e => { CF.intent = e.value; repaintCalls(); } });
ACT.openCall = el => App.go('call-' + el.dataset.id);
/* the recording: the browser fetches a short-lived signed link, decodes the audio for a real waveform, and follows the transcript */
const PL = state.player = { id: null, audio: null, peaks: null, busy: false };
const playerCard = (id, has) => {
  if (!has) return card('Recording', '<p class="muted small">This call was not recorded. Turn recording on under Agent settings (it also needs a storage bucket on Integrations); it applies to calls that start afterwards.</p>');
  const mine = PL.id === id, bars = mine && PL.peaks ? PL.peaks : Array.from({ length: 64 }, () => 8), playing = mine && PL.audio && !PL.audio.paused;
  return card('Recording', `<div class="player"><button class="round" id="play-btn" data-act="audPlay" data-id="${esc(id)}" aria-label="${playing ? 'Pause' : 'Play'} recording" ${PL.busy ? 'disabled' : ''}>${icon(playing ? 'pause' : 'play', 16)}</button><div class="wave" id="wave" data-act="audSeek" role="slider" aria-label="Recording position" aria-valuemin="0" tabindex="0">${bars.map(h => `<i style="height:${h}px"></i>`).join('')}</div><span class="mono num" id="play-time">0:00</span></div><p class="hint" style="margin-top:8px">Listening to a recording is noted in the audit log.</p>`);
};
function updatePlayer() {
  const a = PL.audio, wave = document.getElementById('wave'); if (!a || !wave || !location.hash.endsWith(PL.id)) return;
  const f = a.duration ? a.currentTime / a.duration : 0, bars = [...wave.querySelectorAll('i')];
  bars.forEach((b, i) => b.classList.toggle('on', (i + 1) / bars.length <= f));
  const tm = document.getElementById('play-time'); if (tm) tm.textContent = fmtDur(a.currentTime) + (a.duration ? ' / ' + fmtDur(a.duration) : '');
  let act = null; document.querySelectorAll('#view .transcript .turn[data-t]').forEach(el => { if (+el.dataset.t <= a.currentTime) act = el; });
  document.querySelectorAll('#view .transcript .turn').forEach(el => el.classList.toggle('active', el === act && !a.paused));
  const pb = document.getElementById('play-btn'); if (pb) pb.innerHTML = icon(a.paused ? 'play' : 'pause', 16);
}
async function peaksOf(url, n = 64) {
  try {
    const buf = await (await fetch(url)).arrayBuffer(), ctx = new (window.AudioContext || window.webkitAudioContext)();
    const data = (await ctx.decodeAudioData(buf)).getChannelData(0), step = Math.floor(data.length / n) || 1, out = [];
    for (let i = 0; i < n; i++) { let m = 0; for (let j = i * step; j < Math.min((i + 1) * step, data.length); j += 16) m = Math.max(m, Math.abs(data[j])); out.push(m); }
    const top = Math.max(...out, 0.01); ctx.close(); return out.map(v => 6 + Math.round(v / top * 30));
  } catch (e) { return null; }  // not decodable here: the plain bar still plays
}
Object.assign(ACT, {
  audPlay: async el => {
    const id = el.dataset.id;
    if (PL.id === id && PL.audio) { if (PL.audio.paused) PL.audio.play(); else PL.audio.pause(); updatePlayer(); return; }
    if (PL.audio) PL.audio.pause();
    PL.busy = true; App.render();
    try {
      const j = await api('/calls/' + encodeURIComponent(id) + '/audio'), a = new Audio(j.url);
      PL.id = id; PL.audio = a; PL.peaks = null;
      a.addEventListener('timeupdate', updatePlayer); a.addEventListener('ended', updatePlayer); a.addEventListener('loadedmetadata', updatePlayer);
      a.addEventListener('error', () => toast('The recording could not be played. The link may have expired: press play again.'));
      await a.play(); PL.busy = false; App.render(); peaksOf(j.url).then(p => { if (p && PL.id === id) { PL.peaks = p; App.render(); } });
    } catch (e) { PL.busy = false; toast(e.status === 404 ? 'This call was not recorded.' : App.errText(e, 'play recordings')); App.render(); }
  },
  audSeek: (el, e) => { const a = PL.audio; if (!a || !a.duration) return; const r = el.getBoundingClientRect(); a.currentTime = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * a.duration; updatePlayer(); }
});
ACT.callTab = el => { callTab.v = el.dataset.tab; App.render(); };
const WRITES = { create_case: 'A case was created', add_case_note: 'A note was added to a case', book_or_reschedule_appointment: 'An appointment was booked, moved or cancelled', handoff_to_human: 'The call was handed to a person', send_otp: 'A verification code was texted' };
const crmChanges = tools => { const w = tools.filter(n => WRITES[n]); return w.length ? `<ul style="margin:0;padding-left:18px;display:flex;flex-direction:column;gap:8px">${w.map(n => `<li>${esc(WRITES[n])} <span class="mono muted">(${esc(n)})</span></li>`).join('')}</ul><p class="hint" style="margin-top:12px">Every write carries the call ID as an idempotency key, so a retry cannot create duplicates.</p>` : '<div class="empty">The agent changed nothing in the CRM on this call.</div>'; };
const latencyTab = l => l.length ? `<div class="legend" style="margin-bottom:12px"><span style="--sw:var(--accent)">Within budget</span><span style="--sw:var(--crit)">Over budget</span></div>${l.map((x, i) => `<div class="lat-row"><span class="small muted">Reply ${i + 1}</span><div class="lat-track"><i class="seg-i" style="left:0;width:${Math.min(x, 1.5) / 1.5 * 100}%;background:${x > 1 ? 'var(--crit)' : 'var(--accent)'}"></i><i class="budget" style="left:${1 / 1.5 * 100}%"></i></div><span class="mono num r">${Math.round(x * 1000)} ms</span></div>`).join('')}<p class="hint">The dark marker is the 1,000 ms budget for the first sound after the caller stops speaking.</p>` : '<div class="empty">No timed replies were recorded for this call.</div>';
function callDetail(id) {
  const back = `<div><button class="btn sm ghost" style="padding-left:0" data-act="go" data-to="calls">← Back to calls</button></div>`;
  if (!App.connected()) return back + gate('viewer', () => '');
  const list = App.ready('calls');
  if (!list) return back + loading();
  const c = (list.data || []).find(x => x.id === id);
  if (!c) return back + card('Call not found', '<p class="muted">That call is not in the log.</p>');
  const det = App.can('qa') ? App.ready('call:' + id) : null;
  const tab = callTab.v;
  const turns = det && !det.err ? (det.data.transcript || []) : [];
  const body = !App.can('qa') ? '<p class="muted">Transcripts are visible to QA reviewers and above.</p>' : !det ? '<p class="muted">Loading…</p>' : det.err ? problem(det.err) :
    tab === 'transcript' ? (turns.length ? `<div class="transcript">${turns.map(x => { const who = x.who === 'agent' || x.who === 'a' ? 'agent' : x.who === 'caller' || x.who === 'c' ? 'caller' : 'system'; return `<div class="turn ${who}" data-t="${x.t || 0}"><span class="who">${fmtDur(x.t || 0)}<br>${who === 'agent' ? 'Agent' : who === 'caller' ? 'Caller' : ''}</span><div class="bubble">${tx(x.text || '')}</div></div>`; }).join('')}</div>` : '<div class="empty">No transcript was stored for this call.</div>') :
      tab === 'crm' ? crmChanges(det.data.tools || []) : tab === 'latency' ? latencyTab(det.data.latency || []) :
      (det.data.tools || []).length ? `<div style="display:flex;flex-direction:column;gap:8px">${det.data.tools.map(n => `<div class="tool-line"><span class="mono num"></span><div style="min-width:0"><b class="mono">${esc(n)}</b></div></div>`).join('')}</div>` : '<div class="empty">The agent used no tools.</div>';
  return back + pageHead('Call ' + esc(id), `${esc(c.customer)} · ${esc(c.caller)} · ${esc(when(c.started_at))}`, `${App.langBadge(c.lang)}${c.intent ? badge(c.intent) : ''}${App.outcomeBadge(outcomeOf(c.outcome))}${App.sentBadge(c.sent)}`) +
    `<div class="grid g-main"><div style="min-width:0"><section class="card"><div class="card-body" style="display:flex;flex-direction:column;gap:14px"><div class="tabs" role="tablist">${[['transcript', 'Transcript'], ['tools', 'Tools used'], ['crm', 'CRM changes'], ['latency', 'Latency']].map(x => `<button role="tab" aria-selected="${tab === x[0]}" data-act="callTab" data-tab="${x[0]}">${x[1]}</button>`).join('')}</div>${body}</div></section></div>
    <div style="display:flex;flex-direction:column;gap:16px;min-width:0">${card('Summary', `<p>${c.summary ? esc(c.summary) : '<span class="muted">No summary was stored.</span>'}</p>`)}
    ${card('Details', `<dl class="kv"><dt>Customer</dt><dd>${esc(c.customer)}</dd><dt>Caller ID</dt><dd class="mono">${esc(c.caller)}</dd><dt>Duration</dt><dd class="num">${fmtDur(c.dur)}</dd><dt>First reply, median</dt><dd class="num">${c.p50 ? c.p50.toFixed(2) + ' s' : '—'}</dd><dt>Intent</dt><dd>${esc(c.intent || '—')}${c.intent_confidence != null ? ` <span class="muted small">(confidence ${c.intent_confidence})</span>` : ''}</dd>${det && !det.err && det.data.csat ? `<dt>Caller's rating</dt><dd>${det.data.csat} / 5</dd>` : ''}${det && !det.err && det.data.cost ? `<dt>Estimated cost</dt><dd class="num">${esc(det.data.cost.currency)}${det.data.cost.total}<div class="small muted">${Object.entries(det.data.cost.parts).filter(x => x[1]).map(x => cap(x[0]) + ' ' + x[1]).join(' · ')}</div></dd>` : ''}</dl>`)}
    ${App.can('qa') ? card('Actions', `<div class="btn-row"><button class="btn" data-act="reviewThis" data-id="${esc(id)}">Review this call</button><button class="btn" data-act="tsToggle" data-id="${esc(id)}">${inTestSet(id) ? 'Remove from test set' : 'Add to test set'}</button></div><p class="hint" style="margin-top:8px">The test set holds good calls to rehearse. Export them as scenarios from the Review queue.</p>`) : ''}
    ${App.can('qa') ? playerCard(id, det && !det.err && det.data.has_audio) : ''}</div></div>`;
}
const inTestSet = id => ((App.ready('testset') || {}).data || []).some(x => x.call_id === id);
ACT.tsToggle = async el => {
  const id = el.dataset.id;
  try { if (inTestSet(id)) await api('/testset/' + encodeURIComponent(id), { method: 'DELETE' }); else await api('/testset/' + encodeURIComponent(id), { method: 'PUT', body: { note: '' } }); toast(inTestSet(id) ? 'Removed from the test set' : 'Added to the test set'); delete C.testset; App.render(); }
  catch (e) { toast(App.errText(e, 'change the test set')); }
};
ACT.reviewThis = el => { rv.sel = el.dataset.id; App.go('review-queue'); };

/* ---------- Review queue ---------- */
const rv = state.rv = { tab: 'queue', sel: null, form: { acc: 0, tone: 0, esc: 'ok', defects: [], comment: '' } };
const tabSeg = () => `<div class="seg" role="group" aria-label="Review queue or test set">${[['queue', 'Queue'], ['testset', 'Test set']].map(x => `<button data-act="rvTab" data-tab="${x[0]}" aria-pressed="${rv.tab === x[0]}">${x[1]}</button>`).join('')}</div>`;
function testSetView() {
  const c = App.ready('testset'); if (!c) return loading(); if (c.err) return problem(c.err);
  if (!c.data.length) return card('The test set is empty', '<p class="muted">Open a call and press <b>Add to test set</b> to keep it as a scenario to rehearse. Good examples and mistakes both help: the agent is tested against them.</p>');
  return card('Calls kept as scenarios', `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Call</th><th>Customer</th><th>Intent</th><th>Outcome</th><th>Added by</th><th></th></tr></thead><tbody>${App.page('testset', c.data).rows.map(x => `<tr class="clickable" data-act="openCall" data-id="${esc(x.call_id)}" tabindex="0"><td class="mono">${esc(x.call_id)}</td><td>${esc(x.customer)}</td><td>${esc(x.intent || '—')}</td><td>${x.outcome ? App.outcomeBadge(cap(x.outcome)) : ''}</td><td>${esc(x.added_by)}<div class="small muted">${esc(when(x.added_at))}</div></td><td class="r"><button class="btn sm" data-act="tsRemove" data-id="${esc(x.call_id)}">Remove</button></td></tr>`).join('')}${App.page('testset', c.data).row(6)}</tbody></table></div>`, '<button class="btn sm" data-act="tsExport">Export scenarios</button>');
}
Object.assign(ACT, {
  rvTab: el => { rv.tab = el.dataset.tab; App.render(); },
  tsRemove: async el => { try { await api('/testset/' + encodeURIComponent(el.dataset.id), { method: 'DELETE' }); delete C.testset; App.render(); } catch (e) { toast(App.errText(e, 'change the test set')); } },
  tsExport: async () => {
    try { const j = await api('/testset/export'), a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(j, null, 2)], { type: 'application/json' })); a.download = 'scenarios.json'; document.body.appendChild(a); a.click(); a.remove(); toast('Exported ' + j.scenarios.length + ' scenario' + (j.scenarios.length === 1 ? '' : 's')); }
    catch (e) { toast(App.errText(e, 'export scenarios')); }
  }
});
const DEFECTS = ['Wrong or unsupported information', 'Speech recognition error', 'Mispronunciation', 'Cut off the caller', 'Late handoff', 'Unnecessary handoff', 'Tone too stiff'];
const why = c => c.sent <= -0.6 ? ['Low sentiment', 'warn'] : c.outcome.toLowerCase() === 'handoff' ? ['Handoff', 'info'] : c.outcome.toLowerCase() === 'callback' ? ['Callback', 'info'] : c.customer === 'Unknown caller' ? ['Unknown caller', ''] : ['Sample', ''];
const flagged = c => why(c)[0] !== 'Sample';
const ESC_UP = { early: 'unnecessary' }, ESC_DOWN = { unnecessary: 'early' };
PAGES['review-queue'] = {
  min: 'qa', keys: ['review', 'call:review', 'testset'], badge: () => { const c = App.ready('review'); return c && !c.err ? c.data.items.filter(x => !c.data.done[x.id]).length : 0; },
  load() {
    load('testset', () => api('/testset'), { ttl: 5000 });
    load('review', async () => {
      const calls = await api('/calls'), items = [...calls.filter(flagged), ...calls.filter(c => !flagged(c))].slice(0, 30), done = {};
      (await Promise.all(items.map(c => api('/reviews/' + encodeURIComponent(c.id)).catch(() => null)))).forEach(r => { if (r) done[r.call_id] = { acc: r.accuracy, tone: r.tone, esc: ESC_DOWN[r.escalation] || r.escalation, defects: r.defects, comment: r.comment || '' }; });
      return { items, done };
    });
    const id = rv.sel; if (id) { load('call:' + id, () => api('/calls/' + encodeURIComponent(id)), { ttl: 60000 }); load('ai:review:' + id, () => api(`/ai/reviews/${encodeURIComponent(id)}/suggestion`), { ttl: 120000 }); }
  },
  view: () => pageHead(t('review-queue'), 'Score calls the agent handled. Flagged calls come first; your scores are saved with your name.', `${tabSeg()}<span class="badge accent">${(App.ready('review') && !App.ready('review').err) ? Object.keys(App.ready('review').data.done).length + ' of ' + App.ready('review').data.items.length + ' reviewed' : ''}</span>`) + gate('qa', () => rv.tab === 'testset' ? testSetView() : shown('review', ({ items, done }) => {
    if (!items.length) return card('Nothing to review yet', '<p class="muted">Calls appear here after the agent has handled some.</p>');
    if (!rv.sel || !items.find(c => c.id === rv.sel)) rv.sel = (items.find(c => !done[c.id]) || items[0]).id;
    const c = items.find(x => x.id === rv.sel), d = done[c.id], f = d || rv.form, det = App.ready('call:' + c.id), sug = App.ready('ai:review:' + c.id);
    const turns = det && !det.err ? (det.data.transcript || []).slice(0, 8) : [];
    const rate = (k, label) => `<div class="field"><span class="label">${label}</span><div class="btn-row" role="group" aria-label="${label}">${[1, 2, 3, 4, 5].map(v => `<button class="chip" data-act="rate" data-k="${k}" data-v="${v}" aria-pressed="${f[k] === v}" ${d ? 'disabled' : ''}>${v}</button>`).join('')}</div></div>`;
    return `<div class="grid g-split"><div class="card"><div class="list">${App.page('review', items, 12).rows.map(x => `<button class="list-item click ${x.id === c.id ? 'sel' : ''}" data-act="reviewSel" data-id="${esc(x.id)}"><span class="stripe ${done[x.id] ? 'good' : why(x)[1]}"></span><div style="flex:1;min-width:0"><div class="row-between"><b>${esc(x.customer)}</b>${done[x.id] ? badge('Reviewed', 'good') : ''}</div><div class="small muted">${esc(x.intent || '—')} · ${fmtDur(x.dur)}</div><div style="margin-top:4px">${badge(why(x)[0], why(x)[1])}</div></div></button>`).join('')}</div>${App.page('review', items, 12).bar}</div>
    <section class="card"><div class="card-head"><h2>${esc(c.customer)} · call ${esc(c.id)}</h2><div class="btn-row">${App.langBadge(c.lang)}${App.outcomeBadge(outcomeOf(c.outcome))}</div></div><div class="card-body" style="display:flex;flex-direction:column;gap:16px">
      <div class="transcript" style="max-height:230px">${turns.length ? turns.map(x => `<div class="turn ${x.who === 'agent' ? 'agent' : 'caller'}"><span class="who">${x.who === 'agent' ? 'Agent' : 'Caller'}</span><div class="bubble">${tx(x.text || '')}</div></div>`).join('') : `<div class="empty">${det ? 'No transcript was stored.' : 'Loading…'}</div>`}</div>
      ${sug && !sug.err && !d ? `<div class="card ai-card" style="box-shadow:none"><div class="card-body"><b>AI suggestion</b> <span class="muted small">(check it)</span><p>Accuracy ${sug.data.accuracy}/5, tone ${sug.data.tone}/5, escalation ${esc(sug.data.escalation)}${sug.data.defects.length ? ', defects: ' + sug.data.defects.map(esc).join(', ') : ''}.</p><button class="btn sm" data-act="reviewAi">Use these scores</button></div></div>` : ''}
      <div class="form-grid">${rate('acc', 'Accuracy of answers')}${rate('tone', 'Tone and clarity')}
        <div class="field"><label for="rv-esc">Escalation decision</label><select id="rv-esc" data-inp="revEsc" ${d ? 'disabled' : ''}>${selOpts([['ok', 'Correct'], ['late', 'Too late'], ['early', 'Not needed'], ['missed', 'Missed']], f.esc)}</select></div>
        <div class="field full"><span class="label">Defects</span><div class="btn-row">${DEFECTS.map(x => `<button class="chip" data-act="defect" data-v="${esc(x)}" aria-pressed="${f.defects.includes(x)}" ${d ? 'disabled' : ''}>${esc(x)}</button>`).join('')}</div></div>
        <div class="field full"><label for="rv-note">Comment</label><textarea id="rv-note" data-inp="revNote" ${d ? 'disabled' : ''} placeholder="What should change?">${esc(f.comment)}</textarea></div></div>
      <div class="btn-row"><button class="btn primary" data-act="saveReview" ${d ? 'disabled' : ''}>Save review</button><button class="btn" data-act="openCall" data-id="${esc(c.id)}">Open full call</button></div></div></section></div>`;
  }))
};
Object.assign(ACT, {
  reviewSel: el => { rv.sel = el.dataset.id; rv.form = { acc: 0, tone: 0, esc: 'ok', defects: [], comment: '' }; App.render(); },
  rate: el => { rv.form[el.dataset.k] = +el.dataset.v; App.render(); },
  defect: el => { const v = el.dataset.v, i = rv.form.defects.indexOf(v); if (i < 0) rv.form.defects.push(v); else rv.form.defects.splice(i, 1); App.render(); },
  reviewAi: () => { const s = App.ready('ai:review:' + rv.sel); if (s && !s.err) { rv.form = { acc: s.data.accuracy, tone: s.data.tone, esc: ESC_DOWN[s.data.escalation] || s.data.escalation, defects: [...s.data.defects], comment: rv.form.comment }; App.render(); } },
  saveReview: async () => {
    const f = rv.form; if (!f.acc || !f.tone) { toast('Score accuracy and tone first'); return; }
    try { await api('/reviews/' + encodeURIComponent(rv.sel), { method: 'POST', body: { accuracy: f.acc, tone: f.tone, escalation: ESC_UP[f.esc] || f.esc, defects: f.defects, comment: f.comment } }); toast('Review saved'); rv.form = { acc: 0, tone: 0, esc: 'ok', defects: [], comment: '' }; delete C.review; App.render(); }
    catch (e) { toast(App.errText(e, 'save reviews')); }
  }
});
Object.assign(INP, { revEsc: e => { rv.form.esc = e.value; }, revNote: e => { rv.form.comment = e.value; } });

/* ---------- Analytics ---------- */
state.range = 7;
PAGES.analytics = {
  min: 'viewer', keys: ['analytics'],
  load() { load('analytics', () => api('/analytics?days=' + state.range), { ttl: 15000 }); },
  view: () => pageHead(t('analytics'), 'Trends from the call log, by Dhaka day, ending today.', `<div class="seg" role="group" aria-label="Date range">${[7, 30].map(n => `<button data-act="range" data-r="${n}" aria-pressed="${state.range === n}">${n} days</button>`).join('')}</div>`) + gate('viewer', () => shown('analytics', d => {
    const lab = d.per_day.map(x => dayLabel(x.date)), T = d.totals;
    const cont = d.per_day.map(x => x.calls ? +(100 * x.resolved / x.calls).toFixed(1) : null), hand = d.per_day.map(x => x.calls ? +(100 * x.handoff / x.calls).toFixed(1) : null);
    if (!T.calls) return card('No calls in this period', '<p class="muted">Charts appear when the agent has handled calls.</p>');
    return `<div class="grid g-6">${[['Calls', T.calls], ['Containment', pct(T.containment)], ['Handoff rate', pct(T.handoff_rate)], ['Average length', T.avg_duration_s == null ? '—' : App.fmtDur(T.avg_duration_s)], ['Median first reply', T.latency_p50_s == null ? '—' : T.latency_p50_s + ' s'], ['Average sentiment', T.avg_sentiment == null ? '—' : T.avg_sentiment]].map(k => `<div class="card kpi"><span class="label">${k[0]}</span><span class="value">${k[1]}</span></div>`).join('')}</div>
    <div class="grid g-2">${card('Containment and handoff rate', App.lineChart([{ values: cont, color: 'var(--accent)' }, { values: hand, color: 'var(--c2)' }], lab, 'Containment and handoff rate, percent', { min: 0, max: 100, fmt: v => Math.round(v * 10) / 10 + '%' }), '<div class="legend"><span style="--sw:var(--accent)">Containment</span><span style="--sw:var(--c2)">Handoff</span></div>')}
    ${card('Calls per day', App.barChart(d.per_day.map(x => x.calls), lab, 'Calls per day'))}
    ${card('Intents', App.hbars(Object.entries(d.intents).map(([l, v]) => ({ l, v }))))}
    ${card('Why calls were handed over', App.hbars(Object.entries(d.handoff_reasons).map(([l, v]) => ({ l: cap(l), v }))))}</div>
    <div class="grid g-2">${card('Outcomes', `<div class="table-wrap" style="margin:-14px -16px -16px"><table><tbody>${['resolved', 'handoff', 'callback', 'abandoned', 'other'].map(k => `<tr><td>${cap(k)}</td><td class="r num">${T[k]}</td><td class="r num muted">${T.calls ? (100 * T[k] / T.calls).toFixed(1) + '%' : ''}</td></tr>`).join('')}</tbody></table></div>`)}
    ${card('Languages', App.hbars(Object.entries(d.languages).map(([l, v]) => ({ l: l === 'bn' ? 'Bangla' : l === 'en' ? 'English' : 'Mixed', v }))))}</div>
    <div class="grid g-2">${d.cost ? card('Cost per call', App.lineChart([{ values: d.cost.per_day.map(x => x.per_call), color: 'var(--c3)' }], lab, 'Cost per call', { min: 0, fmt: v => d.cost.currency + (Math.round(v * 100) / 100) }), badge(d.cost.currency + d.cost.total + ' total', 'accent')) : card('Cost per call', '<p class="muted">An estimate needs your unit prices (what your phone carrier, speech and language-model providers charge you). Enter them under Agent settings, Costs. Until then no figure is shown.</p><button class="btn sm" data-act="go" data-to="agent-settings">Open Agent settings</button>')}
    ${card('Satisfaction', d.csat && d.csat.count ? `<div class="kpi" style="box-shadow:none;border:0;padding:0"><span class="value">${d.csat.average} / 5</span><span class="sub">From ${d.csat.count} rating${d.csat.count === 1 ? '' : 's'} out of ${d.csat.calls} call${d.csat.calls === 1 ? '' : 's'} (${Math.round(100 * d.csat.count / Math.max(d.csat.calls, 1))}% answered)</span></div>` : '<p class="muted">The agent can ask each caller for a rating from 1 to 5 at the end of the call. Switch it on under Agent settings, Recording and survey.</p>')}</div>
    <div class="grid g-2">${card('Speech quality by language', (d.quality || []).length ? `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Language</th><th class="r">Share of calls</th><th class="r">Reviewed</th><th class="r">Speech errors</th><th class="r">First reply</th></tr></thead><tbody>${d.quality.map(q => `<tr><td>${q.lang === 'bn' ? 'Bangla' : q.lang === 'en' ? 'English' : 'Mixed'}</td><td class="r num">${q.share == null ? '—' : q.share + '%'}</td><td class="r num">${q.reviewed}</td><td class="r num">${q.asr_error_pct == null ? '—' : q.asr_error_pct + '%'}</td><td class="r num">${q.latency_p50_s == null ? '—' : q.latency_p50_s + ' s'}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No calls yet.</div>', '<span class="hint">Speech errors: share of reviewed calls a reviewer marked "Speech recognition error"</span>')}
    ${card('Top failure reasons', (d.failures || []).length ? `<div class="list" style="margin:-14px -16px -16px">${d.failures.map(x => `<div class="list-item"><div style="flex:1">${esc(x.reason)}</div><b class="num">${x.count}</b></div>`).join('')}</div>` : '<div class="empty">Nothing recorded. Reviewers\' defect marks and call errors appear here.</div>', `<span class="hint">Last ${state.range} days</span>`)}</div>`;
  }))
};
ACT.range = el => { state.range = +el.dataset.r; delete C.analytics; App.render(); };

/* ---------- Try the agent ---------- */
const TC = state.tc = { custs: null, id: null, log: [], busy: false, dry: true, phone: '', sel: '', st: null, ended: '' };
PAGES['try-agent'] = {
  min: 'supervisor', keys: ['tc:info', 'tc:custs'],
  load() { load('tc:info', () => api('/agent/chat'), { ttl: 3000 }); load('tc:custs', () => api('/crm/customers'), { ttl: 30000 }); },
  view: () => pageHead(t('try-agent'), 'Talk to the agent in text, or by voice from this browser, as a caller would. It uses the same instructions, tools and safety rules as a phone call, with your live settings.') + gate('supervisor', () => voiceTestCard() + tcBody())
};
const VT = state.vt = { room: null, busy: false, phone: '', dry: true, msg: '', roomName: '' };
function voiceTestCard() {
  const live = !!VT.room;
  return `<div style="margin-bottom:16px">${card('Voice test from this browser', `<p class="small muted" style="margin:0 0 10px">Speak to the agent through your microphone, with no phone line. It needs LiveKit and the agent worker running, a language-model key and a speech provider. Allow the microphone when the browser asks.</p>
    <div class="form-grid"><div class="field"><label for="vt-phone">Number you are calling from (optional)</label><input id="vt-phone" type="tel" placeholder="01711000101" value="${esc(VT.phone)}" data-inp="vtPhone" ${live ? 'disabled' : ''}><span class="hint">A customer's number lets the agent identify you; leave empty to test an unknown caller.</span></div>
    <div class="field"><label><input type="checkbox" id="vt-dry" ${VT.dry ? 'checked' : ''} data-inp="vtDry" ${live ? 'disabled' : ''}> Dry run: nothing is saved</label></div></div>
    <div class="btn-row"><button class="btn primary" data-act="vtStart" ${live || VT.busy ? 'disabled' : ''}>${VT.busy ? 'Connecting…' : 'Start voice test'}</button>${live ? '<button class="btn" data-act="vtEnd">End the test</button>' : ''}</div>
    <div class="small" id="vt-msg" aria-live="polite" style="margin-top:8px">${live ? badge('Connected', 'good') + ' Room ' + esc(VT.roomName) + '. Say hello.' : esc(VT.msg)}</div>`)}</div>`;
}
Object.assign(INP, { vtPhone: e => { VT.phone = e.value; }, vtDry: e => { VT.dry = e.checked; } });
Object.assign(ACT, {
  vtStart: async () => {
    VT.busy = true; VT.msg = ''; App.render();
    try { const j = await api('/voicetest', { method: 'POST', body: { phone: VT.phone, dry_run: VT.dry } }); VT.room = await App.joinRoom(j, true); VT.roomName = j.room; VT.room.on('disconnected', () => { VT.room = null; App.render(); }); }
    catch (e) { VT.room = null; VT.msg = e.status ? App.errText(e, 'start a voice test') : 'Could not connect: ' + (e.message || e) + '. Check that LiveKit is reachable from this browser and that the microphone is allowed.'; }
    VT.busy = false; App.render();
  },
  vtEnd: () => { try { if (VT.room) VT.room.disconnect(); } catch (e) { /* already gone */ } VT.room = null; VT.msg = 'The test has ended.'; App.render(); }
});
function tcBody() {
    const info = App.ready('tc:info'); if (!info) return loading(); if (info.err) return problem(info.err);
    if (!info.data.available) return card('The agent needs a language-model key', `<p>${esc(info.data.message)}</p><div class="btn-row"><button class="btn primary" data-act="go" data-to="integrations">Open Integrations</button><button class="btn" data-act="tcRecheck">Check again</button></div>`);
    const cs = App.ready('tc:custs'), custs = cs && !cs.err ? cs.data : [];
    const opts = custs.map(c => `<option value="${esc(c.phone)}" ${TC.sel === c.phone ? 'selected' : ''}>${esc(c.name)} · ${esc(c.phone)}</option>`).join('');
    const setup = `<div class="form-grid"><div class="field"><label for="tc-cust">Caller</label><select id="tc-cust" data-inp="tcCust"><option value="">Choose a customer</option>${opts}<option value="__other" ${TC.sel === '__other' ? 'selected' : ''}>Another number (unknown caller)</option></select></div>
      <div class="field"><label for="tc-phone">Number they ring from</label><input id="tc-phone" type="tel" placeholder="01711000101" value="${esc(TC.phone)}" data-inp="tcPhone"></div>
      <div class="field full"><label><input type="checkbox" id="tc-dry" ${TC.dry ? 'checked' : ''} data-inp="tcDry"> Dry run: cases, notes and bookings are only pretended, nothing is saved</label>${TC.dry ? '' : '<span class="hint" style="color:var(--crit,#b42318)">Live: the agent will really write to the CRM. Only an admin can do this.</span>'}</div></div>
      <div class="btn-row"><button class="btn primary" data-act="tcStart">${TC.id ? 'Start a new conversation' : 'Start conversation'}</button>${TC.id ? '<button class="btn" data-act="tcEnd">End</button>' : ''}</div>`;
    return `<div class="grid g-2" style="align-items:start"><div>${card('Conversation', `<div class="transcript" id="tc-log" aria-live="polite">${tcLogHtml()}</div>
      <div style="display:flex;gap:8px;margin-top:12px"><input id="tc-in" type="text" style="flex:1" placeholder="Type what the caller says (Bangla, English or both)" ${TC.id && !TC.ended ? '' : 'disabled'} maxlength="1000"><button class="btn primary" id="tc-send" data-act="tcSend" ${TC.id && !TC.ended && !TC.busy ? '' : 'disabled'}>Send</button></div>`)}</div>
      <div>${card('Set up', setup)}<div style="margin-top:16px">${card('What the agent sees', `<div id="tc-side">${tcSideHtml()}</div>`)}</div></div></div>`;
}
App.tcBody = tcBody;
function tcLogHtml() {
  return TC.log.map(m => m.k === 'tool' ? `<div class="turn system"><span class="who">tool</span><div class="bubble"><span class="mono">${esc(m.name)}(${esc(Object.entries(m.args || {}).map(([k, v]) => k + '=' + JSON.stringify(v)).join(', '))})</span><div class="mono muted" style="margin-top:4px;word-break:break-word">${esc(JSON.stringify(m.result))}</div></div></div>`
    : m.k === 'sms' ? `<div class="turn system"><span class="who">SMS</span><div class="bubble">Text sent to ${esc(m.to)}: <b class="mono">${esc(m.text)}</b><div class="small">Shown here because this is a test; a real caller reads it on their phone.</div></div></div>`
    : m.k === 'sys' ? `<div class="turn system"><span class="who"></span><div class="bubble">${esc(m.text)}</div></div>`
    : `<div class="turn ${m.k === 'you' ? 'caller' : 'agent'}"><span class="who">${m.k === 'you' ? 'You' : 'Agent'}</span><div class="bubble">${esc(m.text)}</div></div>`).join('') || '<div class="empty">Start a conversation to begin.</div>';
}
function tcSideHtml() {
  const s = TC.st; if (!s) return '<p class="muted">The agent\'s view of the call appears here.</p>';
  const row = (k, v) => `<tr><td class="muted">${k}</td><td>${v}</td></tr>`;
  return `<table><tbody>${row('Phase', esc(s.phase))}${row('Verified', s.verified ? badge('Yes', 'good') : badge('No'))}${row('Customer', esc(s.customer || '—'))}${row('Intent', esc(s.intent ? s.intent + (s.intent_confidence != null ? ' (' + Math.round(s.intent_confidence * 100) + '%)' : '') : '—'))}${row('Sentiment', s.sentiment == null ? '—' : esc(s.sentiment.toFixed(2)))}${row('Writes', esc(s.writes + ' of 3'))}${row('Outcome', esc(s.outcome || '—'))}${row('Mode', s.dry_run ? badge('Dry run', 'info') : badge('Live writes', 'warn'))}</tbody></table>`;
}
function tcPaint() {
  const log = $('#tc-log'); if (log) { log.innerHTML = tcLogHtml(); log.scrollTop = log.scrollHeight; }
  const side = $('#tc-side'); if (side) side.innerHTML = tcSideHtml();
  const b = $('#tc-send'), i = $('#tc-in'); if (b) b.disabled = TC.busy || !TC.id || !!TC.ended; if (i) i.disabled = !TC.id || !!TC.ended;
}
const $ = App.$;
function tcTake(r) {
  (r.tools || []).forEach(c => TC.log.push({ k: 'tool', name: c.name, args: c.args, result: c.result }));
  (r.sms || []).forEach(m => TC.log.push({ k: 'sms', to: m.to, text: m.text }));
  if (r.reply) TC.log.push({ k: 'agent', text: r.reply });
  TC.st = r.state || TC.st;
  if (r.handed_off) { TC.ended = 'handoff'; TC.log.push({ k: 'sys', text: 'The call would now be transferred to a person. The conversation has ended.' }); }
  else if (r.ended) { TC.ended = 'ended'; TC.log.push({ k: 'sys', text: 'The agent ended the call.' }); }
}
const tcFail = e => e.status === 503 ? e.message : e.status === 404 ? 'That conversation has ended. Start a new one.' : App.errText(e, 'do that');
Object.assign(INP, { tcCust: e => { TC.sel = e.value; if (e.value && e.value !== '__other') { TC.phone = e.value; const p = $('#tc-phone'); if (p) p.value = e.value; } }, tcPhone: e => { TC.phone = e.value; }, tcDry: e => { TC.dry = e.checked; App.render(); } });
Object.assign(ACT, {
  tcRecheck: () => { delete C['tc:info']; App.render(); },
  tcStart: async () => {
    const phone = (TC.phone || '').trim(); if (!phone) { toast('Choose a customer or type a number'); return; }
    if (TC.id) { try { await api('/agent/chat/' + TC.id, { method: 'DELETE' }); } catch (e) { /* it may already be gone */ } }
    TC.log = []; TC.st = null; TC.ended = ''; TC.id = null; TC.busy = true; App.render();
    try { const r = await api('/agent/chat', { method: 'POST', body: { phone, dry_run: TC.dry } }); TC.id = r.id; tcTake(r); } catch (e) { TC.log.push({ k: 'sys', text: tcFail(e) }); }
    TC.busy = false; App.render(); const i = $('#tc-in'); if (i && !i.disabled) i.focus();
  },
  tcSend: async () => {
    const i = $('#tc-in'), text = i ? i.value.trim() : ''; if (!text || !TC.id || TC.busy || TC.ended) return;
    i.value = ''; TC.log.push({ k: 'you', text }); TC.busy = true; tcPaint();
    try { tcTake(await api('/agent/chat/' + TC.id, { method: 'POST', body: { text } })); } catch (e) { TC.log.push({ k: 'sys', text: tcFail(e) }); if (e.status === 404) TC.ended = 'gone'; }
    TC.busy = false; tcPaint(); const j = $('#tc-in'); if (j && !j.disabled) j.focus();
  },
  tcEnd: async () => { if (TC.id) { try { await api('/agent/chat/' + TC.id, { method: 'DELETE' }); } catch (e) { /* already gone */ } } TC.id = null; TC.ended = ''; TC.log.push({ k: 'sys', text: 'Conversation ended.' }); App.render(); }
});
document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'tc-in') { e.preventDefault(); ACT.tcSend(); } });

/* ---------- Ask AI ---------- */
const ASK = state.ask = { log: [{ who: 'a', text: 'Ask about calls, customers or the knowledge base, in English or Bangla. I answer only from the sources switched on below and show where each answer came from.', refs: [] }], src: { calls: true, customers: true, kb: true }, busy: false };
PAGES['ask-ai'] = {
  min: 'viewer',
  view: () => pageHead(t('ask-ai'), 'Questions about your own data, answered from facts the system computes. It can read; it cannot change anything.') + gate('viewer', () => card('Conversation', `<div class="transcript" id="ask-log" style="min-height:240px">${askLog()}</div>
    <div class="btn-row" style="margin-top:12px">${['calls', 'customers', 'kb'].map(k => `<label class="chip"><input type="checkbox" data-inp="askSrc" data-k="${k}" ${ASK.src[k] ? 'checked' : ''}> ${k === 'kb' ? 'Knowledge base' : cap(k)}</label>`).join('')}</div>
    <div style="display:flex;gap:8px;margin-top:10px"><input id="ask-in" type="text" style="flex:1" placeholder="For example: Which calls had negative sentiment?" maxlength="500"><button class="btn primary" data-act="askSend" ${ASK.busy ? 'disabled' : ''}>Ask</button></div>
    <div class="btn-row" style="margin-top:10px">${['How many calls were handed to a person today?', 'Which calls had negative sentiment?', 'Which knowledge base articles need attention?', 'What is live right now?'].map(q => `<button class="chip" data-act="askSend" data-q="${esc(q)}">${esc(q)}</button>`).join('')}</div>`))
};
const askLog = () => ASK.log.map(m => `<div class="turn ${m.who === 'a' ? 'agent' : 'caller'}"><span class="who">${m.who === 'a' ? 'AI' : 'You'}</span><div class="bubble">${tx(m.text)}${m.refs && m.refs.length ? `<div class="meta">${m.refs.map(r => `<button class="btn sm" data-act="go" data-to="${esc(r.route)}">${esc(r.label)}</button>`).join(' ')}</div>` : ''}</div></div>`).join('') + (ASK.busy ? '<div class="turn agent"><span class="who">AI</span><div class="bubble typing muted">Thinking…</div></div>' : '');
App.ASK = ASK;
INP.askSrc = e => { ASK.src[e.dataset.k] = e.checked; };
ACT.askSend = async el => {
  const i = $('#ask-in'), q = ((el && el.dataset && el.dataset.q) || (i && i.value) || '').trim(); if (!q || ASK.busy) return;
  if (i) i.value = ''; ASK.log.push({ who: 'c', text: q }); ASK.busy = true; App.render();
  try { const r = await api('/ask', { method: 'POST', body: { question: q, sources: ASK.src } }); ASK.log.push({ who: 'a', text: r.text, refs: r.refs }); }
  catch (e) { ASK.log.push({ who: 'a', text: App.errText(e, 'ask questions'), refs: [] }); }
  ASK.busy = false; App.render(); const l = $('#ask-log'); if (l) l.scrollTop = l.scrollHeight;
};
document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.id === 'ask-in') { e.preventDefault(); ACT.askSend(); } });
})();
