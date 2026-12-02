/* Dialer page and the floating agent dock. The AI agent can place the call, or you can speak on it yourself from this browser with the AI beside you.
   Everything is live: the call goes through the dialer API (LiveKit), the transcript comes from the agent while it talks, and the wrap-up is written from the saved call. */
(() => {
'use strict';
const App = window.App, { PAGES, ACT, INP, C, state, api, esc, tx, badge, card, pageHead, gate, load, selOpts, val, toast, when, fmtDur, icon, isBn } = App;
const t = App.t, $ = App.$;

const REFUSED = { invalid_number: 'That number is not valid. Enter the full number with country code.', do_not_call: 'This number is on the do-not-call list.', unknown_caller_id: 'That caller ID is not set up for outbound calls.', outside_calling_hours: 'Outside the allowed calling hours. Change them under Agent settings.', rate_limited: 'Hourly call limit reached. Try again later.', no_trunk_for_caller_id: 'No phone line is set up for that caller ID. See Numbers and routing.', already_calling_this_number: 'A call to this number is already in progress.', not_connected: 'The call is not connected yet.', not_in_wrapup: 'The call is not ready for wrap-up.', bad_disposition: 'Choose a valid outcome.', already_saved: 'This call was already saved with a different outcome.', kill_switch_on: 'The kill switch is on: every call goes to a person, so the AI agent cannot place calls. Call yourself, or ask an administrator to turn it off.', line_out_of_service: 'Every line for this caller ID is out of service. Bring one back on Numbers and routing, or call from another caller ID.', livekit_not_configured: 'Calls need LiveKit. Add its URL, key and secret on the Integrations page.' };
const refusedText = e => e.refused ? (REFUSED[e.refused] || 'The call was refused: ' + e.refused) : App.errText(e, 'do that');
const D = state.dial = { num: '', from: '', mode: 'ai', call: null, cust: null, disp: 'Resolved', note: '', busy: false, room: null, muted: false, wrap: null, t0: 0, endAt: 0, kbq: '' };
const DK = state.dock = { open: false, tab: 'dial' };
const digits = s => String(s || '').replace(/\D/g, '');
const custs = () => (App.ready('crm:customers') || {}).data || [];
const matchCust = num => { const k = digits(num).slice(-10); return k.length >= 7 ? custs().find(c => digits(c.phone).slice(-10) === k) || null : null; };
const agentName = () => { const s = App.ready('settings'); return (s && !s.err && s.data.settings.assistant_name) || 'Agent'; };
const apiMode = () => D.mode === 'ai' ? 'ai' : 'human';
const liveRow = () => D.call && ((App.ready('live-calls') || {}).data || []).find(x => x.id === D.call.id);
const secs = () => D.t0 ? Math.floor(((D.endAt || Date.now()) - D.t0) / 1000) : 0;
const callName = () => { const c = D.call && custs().find(x => x.id === D.call.customer_id); return c ? c.name : (D.call && D.call.crm_match ? 'CRM customer' : 'Unknown number'); };
const KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '+', '0', '⌫'];

function prime() {
  if (!App.can('supervisor')) return;
  load('crm:customers', () => api('/crm/customers'), { ttl: 30000 }); load('dial:lines', () => api('/ops/numbers'), { ttl: 60000 });
  load('dial:recent', () => api('/dialer/calls'), { ttl: 8000 }); load('settings', () => api('/settings/agent'), { ttl: 60000 });
}
const lines = () => { const l = App.ready('dial:lines'); return l && !l.err ? l.data.caller_ids : []; };
const downIds = () => { const l = App.ready('dial:lines'); return l && !l.err ? (l.data.caller_ids_down || []) : []; };

/* ---------- the dial form (shared by the page and the dock) ---------- */
function dialForm(pre) {
  const busy = !!D.call, ids = lines(), c = matchCust(D.num);
  D.cust = c ? c.id : null;
  if (!D.from && ids.length) D.from = ids[0].caller_id;
  const name = agentName();
  return `<div class="field"><label for="${pre}-from">Call from</label><select id="${pre}-from" data-inp="dialFrom" ${busy ? 'disabled' : ''}>${ids.length || downIds().length ? selOpts([...ids.map(i => i.caller_id), ...downIds()].map(c => [c, downIds().includes(c) ? c + ' (out of service)' : c]), D.from) : '<option value="">No phone line set up yet</option>'}</select>${ids.length ? '' : downIds().length ? '<span class="hint">Every line is out of service. Bring one back on Numbers and routing.</span>' : '<span class="hint">Add an outbound line first: see Numbers and routing.</span>'}</div>
    <div class="field"><span class="label">Who makes the call</span><div class="seg" role="group" aria-label="Who makes the call"><button data-act="dialPickMode" data-m="ai" aria-pressed="${D.mode === 'ai'}" ${busy ? 'disabled' : ''}>AI agent (${esc(name)})</button><button data-act="dialPickMode" data-m="me" aria-pressed="${D.mode === 'me'}" ${busy ? 'disabled' : ''}>Me, with AI copilot</button></div></div>
    <div class="field"><label for="${pre}-num">Number to call</label><input id="${pre}-num" class="mono" type="tel" inputmode="tel" autocomplete="off" placeholder="+8801XXXXXXXXX" value="${esc(D.num)}" data-inp="dialNum" ${busy ? 'disabled' : ''}><span class="hint" data-hint>${hint()}</span></div>
    <div class="keypad" role="group" aria-label="Keypad">${KEYS.map(k => `<button data-act="dialKey" data-k="${k}" aria-label="${k === '⌫' ? 'Delete last digit' : k}" ${busy ? 'disabled' : ''}>${k}</button>`).join('')}</div>
    <button class="btn primary" data-go data-act="dialCall" ${busy || D.busy || digits(D.num).length < 7 ? 'disabled' : ''}>${icon('dialer', 16)} ${D.mode === 'ai' ? 'Let the AI agent call' : 'Call'}</button>`;
}
const hint = () => { const c = matchCust(D.num); return c ? `Matched to ${esc(c.name)} (${esc(c.id)}) in the CRM.` : 'No CRM match. The AI agent will not share account details.'; };
/** after typing or a keypad press: update the fields in place so nobody loses their cursor */
function syncNum(from) {
  $$all('[data-inp="dialNum"]').forEach(i => { if (i !== from && i.value !== D.num) i.value = D.num; });
  $$all('[data-hint]').forEach(h => { h.textContent = hint(); });
  $$all('[data-go]').forEach(b => { b.disabled = !!D.call || D.busy || digits(D.num).length < 7; });
}
const $$all = s => [...document.querySelectorAll(s)];
Object.assign(INP, {
  dialNum: e => { D.num = e.value; syncNum(e); }, dialFrom: e => { D.from = e.value; $$all('[data-inp="dialFrom"]').forEach(i => { i.value = D.from; }); },
  dialDisp: e => { D.disp = e.value; }, dialNote: e => { D.note = e.value; },
  dialKb: e => { D.kbq = e.value; const r = $('#dial-kb-res'); if (r) r.innerHTML = kbResults(); }
});

/* ---------- the Dialer page ---------- */
PAGES.dialer = {
  min: 'supervisor', keys: ['crm:customers', 'dial:lines', 'dial:recent', 'live-calls', 'kb', 'ai:brief', 'settings'],
  load() { prime(); if (D.call) { load('live-calls', () => api('/live'), { ttl: 2500 }); } if (D.mode === 'me') { load('kb', () => api('/kb'), { ttl: 30000 }); } },
  view: () => pageHead(t('dialer'), 'Place a call from the console. Let the AI agent make it, or call yourself with an AI copilot beside you.') + gate('supervisor', () => `<div class="grid g-split"><div style="display:flex;flex-direction:column;gap:16px"><section class="card"><div class="card-body" style="display:flex;flex-direction:column;gap:14px">${dialForm('dial')}</div></section>${pickCard()}${recentCard()}</div><div style="min-width:0">${rightPanel()}</div></div>`)
};
const pickCard = () => card('Pick a customer', custs().length ? `<div class="list" style="margin:-14px -16px -16px">${custs().slice(0, 6).map(c => `<button class="list-item click" data-act="dialPick" data-id="${esc(c.id)}" ${D.call ? 'disabled' : ''}><div style="flex:1"><b>${esc(c.name)}</b><div class="small muted mono">${esc(c.phone)}</div></div>${badge(c.tier || 'Standard', c.tier === 'Premium' ? 'accent' : '')}</button>`).join('')}</div>` : '<div class="empty">No customers yet. Add some on the Customers page.</div>');
const recentCard = () => { const r = App.ready('dial:recent'); return card('Recent calls', r && !r.err && r.data.length ? `<div class="list" style="margin:-14px -16px -16px">${r.data.slice(0, 6).map(x => { const c = custs().find(y => y.id === x.customer_id); return `<div class="list-item"><div style="flex:1;min-width:0"><b>${esc(c ? c.name : 'Unknown number')}</b><div class="small muted mono">${esc(x.to)} · ${esc(when(x.started_at))} · ${x.mode === 'ai' ? 'AI agent' : 'You'}</div></div>${badge(x.disposition || x.state, x.disposition === 'Resolved' ? 'good' : x.disposition === 'No answer' ? '' : 'warn')}</div>`; }).join('')}</div>` : '<div class="empty">No calls placed yet.</div>'); };

function rightPanel() {
  const c = D.call;
  if (!c) return card('Ready to call', `<p class="muted">${D.mode === 'ai' ? `${esc(agentName())} will call, say she is an AI assistant, verify the person by SMS code, and handle the request. You can watch the call here and take over at any time.` : 'You speak, from this browser. The AI copilot shows the customer\'s record and finds answers in your knowledge base. It never speaks on the call.'}</p>${ul(['Pick a customer or type a number.', 'Choose who makes the call.', 'After the call, the AI writes a summary for you to approve before anything is saved.'])}`);
  if (c.state === 'wrap') return wrapCard();
  const ring = c.state === 'dialing', row = liveRow(), turns = row ? row.turns : [];
  return `<section class="card"><div class="card-head"><div><h2>${esc(callName())} <span class="muted small mono">${esc(c.to)}</span></h2><div class="btn-row" style="margin-top:6px">${badge(ring ? 'Ringing…' : c.held ? 'On hold' : 'Connected', ring ? 'warn' : c.held ? 'info' : 'good')}${badge(c.mode === 'ai' ? `${agentName()} (AI) speaking` : 'You speaking')}${ring ? '' : `<span class="mono num muted" data-dial-timer>${fmtDur(secs())}</span>`}</div></div></div>
    <div class="card-body" style="display:flex;flex-direction:column;gap:14px">
      ${ring ? `<p class="muted">Calling from ${esc(c.from)}…</p>` : c.mode === 'ai' ? `<div class="transcript" id="dial-tr" aria-live="off">${turns.length ? turns.map(turnHtml).join('') : '<div class="turn system"><span class="who"></span><div class="bubble">Waiting for the first words…</div></div>'}</div>` : `<div class="banner info"><div class="grow">${D.room ? 'Your microphone is on and you are speaking to the customer.' : 'Press <b>Join with microphone</b> so you can speak to the customer.'}</div></div>`}
      <div class="btn-row">${c.mode === 'human' && !ring ? (D.room ? `<button class="btn" data-act="dialMute" aria-pressed="${D.muted}">${D.muted ? 'Unmute' : 'Mute'}</button>` : '<button class="btn primary" data-act="dialJoin">Join with microphone</button>') : ''}
        <button class="btn" data-act="dialHold" aria-pressed="${!!c.held}" ${ring ? 'disabled' : ''}>${c.held ? 'Resume' : 'Hold'}</button>
        ${c.mode === 'ai' ? `<button class="btn" data-act="dialSwitch" data-m="human" ${ring ? 'disabled' : ''}>Take over from the AI</button>` : `<button class="btn" data-act="dialSwitch" data-m="ai" ${ring ? 'disabled' : ''}>Hand to ${esc(agentName())}</button>`}
        <button class="btn danger" data-act="dialEnd">${icon('dialer', 16)} ${ring ? 'Cancel' : 'End call'}</button></div></div></section>${c.mode === 'human' && !ring ? `<div style="margin-top:16px">${copilot()}</div>` : ''}`;
}
const ul = items => `<ul style="margin:12px 0 0;padding-left:18px;display:flex;flex-direction:column;gap:6px">${items.map(i => `<li>${esc(i)}</li>`).join('')}</ul>`;
const turnHtml = x => { const agent = x.who === 'agent'; return `<div class="turn ${agent ? 'agent' : 'caller'}"><span class="who">${agent ? agentName() : 'Customer'}</span><div class="bubble">${tx(x.text || '')}</div></div>`; };
function copilot() {
  const cu = D.cust ? custs().find(c => c.id === D.cust) : null, b = cu && App.ready('ai:brief:' + cu.id);
  return card(`${icon('spark', 16)} AI copilot`, `<div><b>Customer</b><div>${cu ? `${esc(cu.name)} · ${esc(cu.tier || 'Standard')}` : '<span class="muted">No CRM match for this number.</span>'}</div>${b && !b.err ? `<div style="margin-top:6px">${esc(b.data.brief)}</div><div style="margin-top:6px"><b>Suggested approach:</b> ${esc(b.data.suggested_approach)}</div>` : cu ? '<div class="muted small">Loading the brief…</div>' : ''}</div>
    <div class="field"><label for="dial-kb">Find an answer in the knowledge base</label><input id="dial-kb" type="search" placeholder="For example: refund, opening hours" value="${esc(D.kbq)}" data-inp="dialKb"></div><div id="dial-kb-res" style="display:flex;flex-direction:column;gap:8px">${kbResults()}</div>`, '<span class="badge accent">AI</span>');
}
function kbResults() {
  const q = D.kbq.trim().toLowerCase(), k = App.ready('kb'); if (!q) return '<span class="small muted">Type a word to search published articles.</span>'; if (!k || k.err) return '<span class="small muted">Loading…</span>';
  const hit = k.data.filter(a => a.status === 'Published' && (a.title + ' ' + a.body + ' ' + a.spoken_en + ' ' + a.spoken_bn).toLowerCase().includes(q)).slice(0, 3);
  return hit.length ? hit.map(a => `<div class="banner info"><div class="grow"><b>${esc(a.id)} · ${esc(a.title)}</b><br>${tx(a.spoken_en || a.spoken_bn || a.body)}</div></div>`).join('') : '<span class="small muted">No published article matches. Do not guess: offer a callback.</span>';
}
function wrapCard() {
  const w = D.wrap, ai = D.mode === 'ai';
  return `<section class="card"><div class="card-head"><h2>Call ended · ${fmtDur(secs())}</h2>${badge(callName(), 'accent')}</div><div class="card-body" style="display:flex;flex-direction:column;gap:14px">
    <section class="card ai-card" style="box-shadow:none"><div class="card-head"><h2>${icon('spark', 16)} AI wrap-up</h2><span class="badge accent">AI</span></div><div class="card-body">${!w ? '<p class="muted">Writing the summary…</p>' : w.summary ? `<p>${esc(w.summary)}</p>${w.crm_changes.length ? `<div class="small"><b>Changes the agent made:</b> ${w.crm_changes.map(esc).join(', ')}</div>` : ''}<div class="small muted">Suggested outcome: ${esc(w.suggested_disposition)}.</div>` : `<p class="muted">${ai ? 'No transcript was saved for this call, so there is nothing to summarise.' : 'Calls you speak on are not transcribed, so write the note yourself.'}</p>`}<span class="hint">AI suggestions can be wrong. Check them before you save.</span></div></section>
    <div class="form-grid"><div class="field"><label for="dial-disp">Outcome</label><select id="dial-disp" data-inp="dialDisp">${selOpts(['Resolved', 'Callback', 'No answer', 'Wrong number'], D.disp)}</select></div>
    <div class="field full"><label for="dial-note">Note for the CRM</label><textarea id="dial-note" data-inp="dialNote" placeholder="Optional">${esc(D.note)}</textarea></div></div>
    <div class="btn-row"><button class="btn primary" data-act="dialSave">Save to the call log</button><button class="btn" data-act="dialDiscard">Discard</button></div></div></section>`;
}

/* ---------- call control ---------- */
const redraw = () => { if (state.route === 'dialer') App.render(); drawDock(); };
const callUrl = s => `/dialer/calls/${D.call.id}/${s}`;
async function loadWrap() {
  D.wrap = null; redraw();
  const id = D.call && D.call.id; let det = null;
  for (let i = 0; i < 3 && !det; i++) { try { det = await api('/calls/' + encodeURIComponent(id)); } catch (e) { if (e.status === 403 || e.status === 0) break; await new Promise(r => setTimeout(r, 1500)); } if (!D.call || D.call.id !== id) return; }
  let w = { summary: '', crm_changes: [], suggested_disposition: 'Resolved' };
  if (det && (det.transcript || []).length) { try { w = await api('/ai/wrapup', { method: 'POST', body: { transcript: det.transcript, tools: det.tools || [] } }); } catch (e) { /* write the note by hand */ } }
  if (!D.call || D.call.id !== id) return;
  D.wrap = w; D.disp = w.suggested_disposition || 'Resolved'; redraw();
}
function setCall(c) {
  const was = D.call && D.call.state;
  D.call = c;
  if (c.state === 'connected' && !D.t0) D.t0 = Date.now();
  if (c.state === 'wrap' && was !== 'wrap') { D.endAt = Date.now(); if (!D.t0) D.t0 = D.endAt; leaveRoom(); loadWrap(); }
}
const endCall = msg => { D.call = null; D.t0 = D.endAt = 0; D.wrap = null; D.note = ''; leaveRoom(); delete C['dial:recent']; if (msg) toast(msg); redraw(); };
function leaveRoom() { try { if (D.room) D.room.disconnect(); } catch (e) { /* already gone */ } D.room = null; D.muted = false; }
Object.assign(ACT, {
  dialPickMode: el => { D.mode = el.dataset.m; redraw(); },
  dialKey: el => { const k = el.dataset.k; D.num = k === '⌫' ? D.num.slice(0, -1) : D.num + k; syncNum(); },
  dialPick: el => { const c = custs().find(x => x.id === el.dataset.id); if (c) { D.num = c.phone; D.cust = c.id; syncNum(); const i = $('#dial-num'); if (i) i.value = D.num; if (D.mode === 'me') load('ai:brief:' + c.id, () => api('/ai/customers/' + encodeURIComponent(c.id) + '/brief'), { ttl: 120000 }); } },
  dialCall: async () => {
    const to = D.num.replace(/[^\d+]/g, ''); if (digits(to).length < 7) { toast('Enter the full number'); return; }
    if (!D.from) { toast('No phone line is set up yet. See Numbers and routing.'); return; }
    D.busy = true; syncNum();
    try { const c = await api('/dialer/calls', { method: 'POST', body: { to, from_number: D.from, mode: apiMode() } }); D.t0 = D.endAt = 0; D.wrap = null; setCall(c); DK.open = false; if (D.mode === 'me' && D.cust) load('ai:brief:' + D.cust, () => api('/ai/customers/' + encodeURIComponent(D.cust) + '/brief'), { ttl: 120000 }); }
    catch (e) { toast(refusedText(e)); }
    D.busy = false; redraw();
  },
  dockCall: () => ACT.dialCall(),
  dialEnd: async () => { try { const c = await api(callUrl('hangup'), { method: 'POST' }); if (c.state === 'wrap') setCall(c); else endCall('Call cancelled'); } catch (e) { toast(refusedText(e)); } redraw(); },
  dialHold: async () => { try { setCall(await api(callUrl('hold'), { method: 'POST', body: { on: !D.call.held } })); } catch (e) { toast(refusedText(e)); } redraw(); },
  dialSwitch: async el => { try { setCall(await api(callUrl('mode'), { method: 'POST', body: { mode: el.dataset.m } })); D.mode = el.dataset.m === 'ai' ? 'ai' : 'me'; toast(el.dataset.m === 'human' ? 'You are now speaking. The AI agent has stopped.' : `${agentName()} has taken over the call.`); } catch (e) { toast(refusedText(e)); } redraw(); },
  dialSave: async () => { try { await api(callUrl('wrapup'), { method: 'POST', body: { disposition: D.disp, note: D.note, summary: D.wrap ? D.wrap.summary || '' : '' } }); endCall('Saved to the call log'); } catch (e) { toast(refusedText(e)); } },
  dialDiscard: () => endCall('Discarded here. This call is not logged.'),
  dialMute: () => { D.muted = !D.muted; try { D.room.localParticipant.setMicrophoneEnabled(!D.muted); } catch (e) { /* not joined */ } redraw(); },
  dialJoin: async () => {
    try {
      const j = await api(callUrl('join'), { method: 'POST' });
      const room = await App.joinRoom(j, true);
      D.room = room; toast('Your microphone is on. The customer can hear you.');
    } catch (e) { toast(e.refused || e.status ? refusedText(e) : 'Could not join the call with your microphone: ' + (e.message || e)); }
    redraw();
  }
});
setInterval(async () => {  // follow the call: ringing, answered, held, ended
  if (!D.call || D.polling || !App.connected() || !['dialing', 'connected'].includes(D.call.state)) return;
  D.polling = true;
  try {
    const before = D.call.state + D.call.held + D.call.mode, c = await api('/dialer/calls/' + D.call.id);
    if (c.state === 'ended') { endCall('Call ended'); } else { setCall(c); if (c.state + c.held + c.mode !== before) { D.mode = c.mode === 'ai' ? 'ai' : 'me'; redraw(); } }
    if (D.call && D.call.mode === 'ai') load('live-calls', () => api('/live'), { ttl: 2500 }).then(() => { const tr = $('#dial-tr'); if (tr) tr.scrollTop = tr.scrollHeight; });
  } catch (e) { /* try again next tick */ } finally { D.polling = false; }
}, 2000);

/* ---------- the dock: always one tap away ---------- */
function dockInfo() {
  const c = D.call, live = (((App.ready('live-calls') || {}).data) || []).length;
  if (c && c.state === 'dialing') return { s: 'ring', head: 'Calling ' + callName(), sub: 'Ringing…' };
  if (c && c.state === 'connected') return { s: 'live', head: c.mode === 'ai' ? `${agentName()} is on the call` : 'You are on the call', sub: callName() + ' · ' + fmtDur(secs()) };
  if (c && c.state === 'wrap') return { s: 'wrap', head: 'Call ended', sub: 'Review the AI summary' };
  return { s: 'idle', head: agentName(), sub: 'Ready · ' + live + ' live call' + (live === 1 ? '' : 's') };
}
function dockPanel(info) {
  const x = `<button class="btn sm ghost" data-act="dockClose" aria-label="Close dock">${icon('x', 16)}</button>`;
  if (DK.tab === 'ask') {
    const ask = App.ASK, last = [...ask.log].reverse().find(m => m.who === 'a'), asked = ask.log.length > 1;
    return `<div class="row-between"><b>Ask the AI agent</b>${x}</div>
      <div class="small" style="max-height:150px;overflow:auto">${ask.busy ? 'Thinking…' : esc((asked ? last.text : 'Ask about calls, customers or the knowledge base.').slice(0, 320))}</div>
      <div class="btn-row"><input id="dock-q" type="text" style="flex:1;min-width:0" placeholder="Ask in English or Bangla" aria-label="Question for the AI agent"><button class="btn primary sm" data-act="dockAsk">Ask</button></div>
      <div class="btn-row">${['What is live right now?', 'Which calls had negative sentiment?'].map(q => `<button class="chip" data-act="dockChip" data-q="${esc(q)}">${esc(q)}</button>`).join('')}</div>
      <button class="btn sm ghost" style="align-self:flex-start" data-act="go" data-to="ask-ai">Open full chat</button>`;
  }
  if (D.call && (D.call.state === 'dialing' || D.call.state === 'connected')) {
    const c = D.call, ring = c.state === 'dialing', row = liveRow(), l = row && row.turns[row.turns.length - 1];
    return `<div class="row-between"><b>${esc(info.head)}</b>${x}</div>
      ${l ? `<div class="small ${isBn(l.text) ? 'bn' : ''}"><span class="muted">${l.who === 'agent' ? agentName() : 'Customer'}:</span> ${esc(l.text)}</div>` : `<div class="small muted">${ring ? 'Waiting for the customer to answer…' : c.mode === 'ai' ? 'Waiting for the first words…' : 'You are speaking on this call.'}</div>`}
      <div class="btn-row"><button class="btn sm" data-act="dialHold" aria-pressed="${!!c.held}" ${ring ? 'disabled' : ''}>${c.held ? 'Resume' : 'Hold'}</button>${c.mode === 'ai' ? `<button class="btn sm" data-act="dialSwitch" data-m="human" ${ring ? 'disabled' : ''}>Take over</button>` : `<button class="btn sm" data-act="dialSwitch" data-m="ai" ${ring ? 'disabled' : ''}>Hand to AI</button>`}<button class="btn sm danger" data-act="dialEnd">${ring ? 'Cancel' : 'End'}</button></div>
      <button class="btn sm ghost" style="align-self:flex-start" data-act="go" data-to="dialer">Open full dialer</button>`;
  }
  if (D.call && D.call.state === 'wrap') return `<div class="row-between"><b>Call ended</b>${x}</div><p class="small">The AI wrote a summary. Review it and save.</p><button class="btn primary sm" data-act="go" data-to="dialer">Review and save</button>`;
  return `<div class="row-between"><b>Dialer</b>${x}</div>${dialForm('dock')}<button class="btn sm ghost" style="align-self:flex-start" data-act="go" data-to="dialer">Open full dialer</button>`;
}
function drawDock() {
  const el = $('#dock'); if (!el) return;
  if (!App.connected()) { el.innerHTML = ''; return; }
  const act = document.activeElement, keep = act && (act.id === 'dock-q' || act.id === 'dock-num') ? { id: act.id, v: act.value, p: act.selectionStart } : null;
  const info = dockInfo(), busy = info.s === 'ring' || info.s === 'live', sup = App.can('supervisor');
  el.innerHTML = `${DK.open ? `<div class="dock-panel" id="dock-panel" role="dialog" aria-label="Agent dock">${dockPanel(info)}</div>` : ''}
    <div class="dock-bar" role="group" aria-label="Agent dock"><button class="dock-orb" data-act="dockToggle" aria-expanded="${DK.open}" aria-label="${DK.open ? 'Close' : 'Open'} agent dock"><span class="orb" data-s="${info.s}"></span></button>
      <div class="dock-text" aria-live="polite"><b>${esc(info.head)}</b><span id="dock-sub">${esc(info.sub)}</span></div>
      ${busy ? `<button class="btn sm danger" data-act="dialEnd">${info.s === 'ring' ? 'Cancel' : 'End'}</button>` : info.s === 'wrap' ? '<button class="btn sm primary" data-act="go" data-to="dialer">Review</button>' : `${sup ? `<button class="btn sm" data-act="dockTab" data-tab="dial">${icon('dialer', 14)} Dial</button>` : ''}<button class="btn sm" data-act="dockTab" data-tab="ask">${icon('spark', 14)} Ask</button>`}</div>`;
  if (keep) { const f = $('#' + keep.id); if (f) { if (keep.id === 'dock-q') f.value = keep.v; f.focus(); try { f.setSelectionRange(keep.p, keep.p); } catch (e) { /* tel inputs have no selection */ } } }
}
document.body.insertAdjacentHTML('beforeend', '<div class="dock" id="dock"></div>');
const askNow = async q => {
  const ask = App.ASK; if (!q.trim() || ask.busy) return;
  ask.log.push({ who: 'c', text: q }); ask.busy = true; drawDock();
  try { const r = await api('/ask', { method: 'POST', body: { question: q, sources: ask.src } }); ask.log.push({ who: 'a', text: r.text, refs: r.refs }); } catch (e) { ask.log.push({ who: 'a', text: App.errText(e, 'ask questions'), refs: [] }); }
  ask.busy = false; drawDock(); const f = $('#dock-q'); if (f) f.focus();
};
Object.assign(ACT, {
  dockToggle: () => { DK.open = !DK.open; drawDock(); const f = $('#dock-num') || $('#dock-q'); if (DK.open && f) f.focus(); },
  dockClose: () => { DK.open = false; drawDock(); const o = $('.dock-orb'); if (o) o.focus(); },
  dockTab: el => { DK.tab = el.dataset.tab; DK.open = true; prime(); drawDock(); const f = $('#dock-num') || $('#dock-q'); if (f) f.focus(); },
  dockAsk: () => { const i = $('#dock-q'); if (i && i.value.trim()) { const q = i.value; i.value = ''; askNow(q); } },
  dockChip: el => askNow(el.dataset.q)
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && DK.open && !$('#overlay').innerHTML) ACT.dockClose();
  if (e.key === 'Enter' && e.target.id === 'dock-q') { e.preventDefault(); ACT.dockAsk(); }
  if (e.key === 'Enter' && e.target.id === 'dock-num' && digits(D.num).length >= 7) { e.preventDefault(); ACT.dialCall(); }
});
App.hooks.push(() => { drawDock(); if (App.connected() && !App.C['settings']) prime(); });
setInterval(() => {
  if (!App.connected()) return;
  const sub = $('#dock-sub'); if (sub) sub.textContent = dockInfo().sub;
  const tm = document.querySelector('[data-dial-timer]'); if (tm) tm.textContent = fmtDur(secs());
}, 1000);
setInterval(() => { if (App.connected() && !document.hidden) { load('live-calls', () => api('/live'), { ttl: 4000 }).then(() => { if (!document.activeElement || document.activeElement.tagName === 'BODY') drawDock(); }); } }, 6000);
})();
