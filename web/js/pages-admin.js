/* Configure and Admin pages: Agent settings, Numbers and routing, Integrations (API keys), Users and access, Sync, Audit log. */
(() => {
'use strict';
const App = window.App, { PAGES, ACT, INP, C, state, api, esc, badge, card, pageHead, gate, load, loading, problem, selOpts, val, toast, when, cap } = App;
const t = App.t, $ = App.$;
const shown = (key, build) => { const c = App.ready(key); return !c ? loading() : c.err ? problem(c.err) : build(c.data); };
const isAdmin = () => App.can('admin');

/* ---------- Agent settings ---------- */
const ST = state.settings = { draft: null, base: null, tab: 'persona', note: '', saving: false };
const clone = o => JSON.parse(JSON.stringify(o));
const dirty = () => ST.draft && ST.base && JSON.stringify(ST.draft) !== JSON.stringify(ST.base);
const getp = (o, p) => p.split('.').reduce((a, k) => a[k], o), setp = (o, p, v) => { const ks = p.split('.'), last = ks.pop(); ks.reduce((a, k) => a[k], o)[last] = v; };
const range = (path, label, min, max, step, unit, hint) => { const v = getp(ST.draft, path); return `<div class="field"><div class="row-between"><label for="s-${path}">${label}</label><output id="out-${path}" class="mono num">${v}${unit}</output></div><input id="s-${path}" type="range" min="${min}" max="${max}" step="${step}" value="${v}" data-inp="st" data-path="${path}" data-num="1" data-unit="${unit}" ${isAdmin() ? '' : 'disabled'}>${hint ? `<span class="hint">${hint}</span>` : ''}</div>`; };
const LANGS = [['bn', 'Bangla'], ['en', 'English']];
const langsOn = s => LANGS.map(l => l[0]).filter(k => (s.languages || { bn: true, en: true })[k]);
function settingsBody() {
  const s = ST.draft, ro = isAdmin() ? '' : 'disabled', on = langsOn(s);
  if (ST.tab === 'persona') return `<div class="form-grid"><div class="field"><label for="s-name">Assistant name</label><input id="s-name" type="text" value="${esc(s.assistant_name)}" data-inp="st" data-path="assistant_name" ${ro}><span class="hint">What the agent calls itself.</span></div>
    <div class="field full"><span class="label">Languages the agent speaks</span><div class="btn-row" style="gap:18px">${LANGS.map(([k, n]) => `<div class="btn-row" style="gap:8px"><label class="switch"><input id="s-l-${k}" type="checkbox" ${on.includes(k) ? 'checked' : ''} data-inp="st" data-path="languages.${k}" data-rerender="1" aria-label="${n}" ${ro}><span></span></label><span>${n}</span></div>`).join('')}</div><span class="hint">${on.length === 1 ? 'Only ' + LANGS.find(l => l[0] === on[0])[1] + ' is on: the agent answers, listens and speaks only in it. At least one language has to stay on.' : 'Turn a language off and the agent will not listen for it or answer in it. It applies to calls that start after you save.'}</span></div>
    <div class="field"><label for="s-lang">Start the call in</label><select id="s-lang" data-inp="st" data-path="default_language" ${ro}>${selOpts(LANGS.filter(l => on.includes(l[0])), s.default_language)}</select><span class="hint">${on.length > 1 ? "The agent switches to the caller's language." : 'The only language that is on.'}</span></div>
    ${on.includes('bn') ? `<div class="field full"><label for="s-gbn">Opening line in Bangla</label><textarea id="s-gbn" class="bn" data-inp="st" data-path="greeting_bn" ${ro}>${esc(s.greeting_bn)}</textarea><span class="hint">Optional. The agent always says it is an AI assistant and that the call may be recorded; leave this empty to let it phrase the greeting itself.</span></div>` : ''}
    ${on.includes('en') ? `<div class="field full"><label for="s-gen">Opening line in English</label><textarea id="s-gen" data-inp="st" data-path="greeting_en" ${ro}>${esc(s.greeting_en)}</textarea></div>` : ''}
    <div class="field full"><label for="s-voice">Voice</label><input id="s-voice" type="text" data-inp="st" data-path="speech.tts_voice" value="${esc(s.speech.tts_voice)}" ${ro} placeholder="Leave empty for the provider's default voice"><span class="hint">The name of a voice at your speech provider, for example <span class="mono">bn-BD-NabanitaNeural</span> (Azure). Choose the provider on the Speech tab.</span></div></div>`;
  if (ST.tab === 'turn') return `<div class="form-grid">${range('fluency.endpointing_ms', 'Wait after the caller stops', 300, 900, 50, ' ms', 'Lower is faster but cuts people off.')}${range('fluency.barge_in_ms', 'Caller must speak this long to interrupt', 200, 800, 50, ' ms', 'Short sounds like "hmm" are ignored.')}</div>`;
  if (ST.tab === 'escalation') return `<div class="form-grid">${range('escalation.max_unclear_turns', 'Turns not understood before a person takes over', 1, 4, 1, '', '')}${range('escalation.max_failed_verifications', 'Wrong codes before the call goes to a person', 1, 3, 1, '', 'At most 3: more would allow guessing the code.')}${range('escalation.max_otp_sends', 'Verification texts per call', 1, 3, 1, '', 'At most 3 per call. A limit per phone number applies on top (config: otp.limits).')}${range('escalation.max_tool_failures', 'Tool failures before a person takes over', 1, 5, 1, '', '')}${range('escalation.sentiment_floor', 'Sentiment that triggers a transfer', -1, 0, 0.05, '', 'Transfer is offered when the caller sounds worse than this.')}
    <div class="field full"><span class="label">Words that send the call to a person at once</span><div class="btn-row">${s.escalation.keywords.map((k, i) => `<span class="chip">${App.tx(k)}${isAdmin() ? `<button data-act="kwDel" data-i="${i}" aria-label="Remove ${esc(k)}">${App.icon('x', 12)}</button>` : ''}</span>`).join('')}</div>${isAdmin() ? '<div class="btn-row" style="margin-top:6px"><input id="kw-new" type="text" placeholder="Add a word or phrase" style="max-width:260px"><button class="btn" data-act="kwAdd">Add</button></div>' : ''}<span class="hint">For legal action, safety, fraud or emergencies. Matching ignores capital letters.</span></div></div>
    <p class="hint" style="margin-top:12px">Fixed by the project's safety rules and not changeable here: the agent saves at most 3 changes per call, and only after reading the details back and hearing a clear yes.</p>`;
  if (ST.tab === 'speech') return `<div class="form-grid"><div class="field"><label for="s-stt">Speech to text (hears the caller)</label><select id="s-stt" data-inp="st" data-path="speech.stt_provider" ${ro}>${selOpts([['', 'Not chosen'], ['google', 'Google'], ['azure', 'Azure'], ['deepgram', 'Deepgram'], ['openai', 'OpenAI'], ['selfhosted', 'Self-hosted (open source)']], s.speech.stt_provider)}</select></div>
    <div class="field"><label for="s-tts">Text to speech (the agent's voice)</label><select id="s-tts" data-inp="st" data-path="speech.tts_provider" ${ro}>${selOpts([['', 'Not chosen'], ['azure', 'Azure'], ['google', 'Google'], ['elevenlabs', 'ElevenLabs'], ['openai', 'OpenAI'], ['deepgram', 'Deepgram'], ['selfhosted', 'Self-hosted (open source)']], s.speech.tts_provider)}</select></div>
    <div class="field"><label for="s-region">Region for speech</label><select id="s-region" data-inp="st" data-path="speech.region" ${ro}>${selOpts([['', 'Bangladesh (default)'], ['BD', 'Bangladesh'], ['IN', 'India (West Bengal)']], s.speech.region)}</select><span class="hint">Sets the Bangla accent and language code the speech services use: Bangladesh is bn-BD, West Bengal is bn-IN.</span></div>
    <p class="hint" style="grid-column:1/-1">Add the matching key on <a href="#integrations">Integrations</a> and install the speech packages once on the server (<span class="mono">pip install -r requirements-speech.txt</span>). Choose by trying each on your own Bangla recordings (<span class="mono">tools/bakeoff</span>): nothing here picks for you. A call that starts after saving uses the new choice.</p></div>`;
  if (ST.tab === 'hours') {
    const h = s.hours, DAYN = { saturday: 'Saturday', sunday: 'Sunday', monday: 'Monday', tuesday: 'Tuesday', wednesday: 'Wednesday', thursday: 'Thursday', friday: 'Friday' };
    return `<div style="display:flex;flex-direction:column;gap:18px">
      <div class="field"><div class="row-between"><label for="s-hen">Use business hours</label><label class="switch"><input id="s-hen" type="checkbox" ${h.enabled ? 'checked' : ''} data-inp="st" data-path="hours.enabled" data-rerender="1" ${ro}><span></span></label></div><span class="hint">Off: the agent answers at any time. On: outside these hours (Dhaka time) the choice below applies.</span></div>
      ${h.enabled ? `<div class="table-wrap"><table><thead><tr><th>Day</th><th>Open</th><th>From</th><th>To</th></tr></thead><tbody>${Object.keys(DAYN).map(d => `<tr><td>${DAYN[d]}</td><td><label class="switch"><input type="checkbox" ${h.days[d].open ? 'checked' : ''} data-inp="st" data-path="hours.days.${d}.open" data-rerender="1" aria-label="${DAYN[d]} open" ${ro}><span></span></label></td><td><input type="time" value="${esc(h.days[d].from)}" style="max-width:130px" data-inp="st" data-path="hours.days.${d}.from" aria-label="${DAYN[d]} opens" ${h.days[d].open ? ro : 'disabled'}></td><td><input type="time" value="${esc(h.days[d].to)}" style="max-width:130px" data-inp="st" data-path="hours.days.${d}.to" aria-label="${DAYN[d]} closes" ${h.days[d].open ? ro : 'disabled'}></td></tr>`).join('')}</tbody></table></div>
      <div class="form-grid"><div class="field"><label for="s-ah">Outside business hours</label><select id="s-ah" data-inp="st" data-path="hours.after_hours" data-rerender="1" ${ro}>${selOpts([['callback', 'The agent answers and offers a callback'], ['message', 'Play a closing message, then end the call'], ['handoff', 'Transfer to a person (on-call)']], h.after_hours)}</select></div></div>
      ${h.after_hours === 'message' ? `<div class="form-grid">${on.includes('bn') ? `<div class="field full"><label for="s-cbn">Closing message in Bangla</label><textarea id="s-cbn" class="bn" data-inp="st" data-path="hours.closed_message_bn" ${ro} placeholder="Leave empty for the standard message">${esc(h.closed_message_bn)}</textarea></div>` : ''}${on.includes('en') ? `<div class="field full"><label for="s-cen">Closing message in English</label><textarea id="s-cen" data-inp="st" data-path="hours.closed_message_en" ${ro} placeholder="Leave empty for the standard message">${esc(h.closed_message_en)}</textarea></div>` : ''}</div>` : ''}` : ''}
      <div class="form-grid">${range('routing.max_concurrent', 'Most calls the agent takes at once', 0, 50, 1, '', '0 means no limit. Beyond this, callers hear that all assistants are busy and are promised a callback.')}${range('routing.max_call_minutes', 'Longest call before a person is offered', 0, 60, 1, ' min', '0 means no limit.')}</div></div>`;
  }
  if (ST.tab === 'recording') return `<div style="display:flex;flex-direction:column;gap:18px">
    <div class="field"><div class="row-between"><label for="s-rec">Record calls</label><label class="switch"><input id="s-rec" type="checkbox" ${s.recording.enabled ? 'checked' : ''} data-inp="st" data-path="recording.enabled" data-rerender="1" ${ro}><span></span></label></div><span class="hint">Each call's audio is saved to your storage bucket (set it up on <a href="#integrations">Integrations</a>, Call recording storage) and can be played from the call page by QA reviewers and above. The agent tells every caller the call is recorded. Recordings are deleted after the retention period in the config (<span class="mono">retention.audio_days</span>, 90 by default). Confirm the consent wording and the legal basis with counsel before switching this on.</span></div>
    <div class="field"><div class="row-between"><label for="s-sv">Ask callers for a rating</label><label class="switch"><input id="s-sv" type="checkbox" ${s.survey.enabled ? 'checked' : ''} data-inp="st" data-path="survey.enabled" ${ro}><span></span></label></div><span class="hint">At the end of a call the agent asks once for a rating from 1 to 5 and saves it. The Dashboard and Analytics show the average. It is never asked on a call handed to a person.</span></div></div>`;
  if (ST.tab === 'costs') return `<div class="form-grid"><p class="hint" style="grid-column:1/-1;margin:0">Enter what your providers charge you. Cost per call is then <b>estimated</b> from what each call used (its length, the words spoken and the model tokens). With no prices entered, no cost is shown.</p>
    <div class="field"><label for="p-cur">Currency symbol</label><input id="p-cur" type="text" maxlength="8" value="${esc(s.pricing.currency)}" data-inp="st" data-path="pricing.currency" style="max-width:110px" ${ro}></div>
    ${[['telephony_per_min', 'Phone carrier, per minute of call'], ['stt_per_min', 'Speech to text, per minute of speech'], ['tts_per_1k_chars', 'Text to speech, per 1,000 characters'], ['llm_in_per_1m', 'Language model, per million input tokens'], ['llm_out_per_1m', 'Language model, per million output tokens']].map(([k, label]) => `<div class="field"><label for="p-${k}">${label}</label><input id="p-${k}" type="number" min="0" step="0.01" value="${s.pricing[k]}" data-inp="st" data-path="pricing.${k}" data-num="1" ${ro}></div>`).join('')}</div>`;
  if (ST.tab === 'test') return `<p class="hint" style="margin-bottom:14px">This runs the <b>saved</b> version, the same one new calls use. Change something above, save it as a version, then try it here.</p>${App.tcBody()}`;
  if (ST.tab === 'outbound') return `<div class="form-grid"><div class="field"><label for="s-ws">Calls may start from</label><input id="s-ws" type="time" value="${esc(s.outbound.window_start)}" data-inp="st" data-path="outbound.window_start" ${ro}></div><div class="field"><label for="s-we">Calls must end by</label><input id="s-we" type="time" value="${esc(s.outbound.window_end)}" data-inp="st" data-path="outbound.window_end" ${ro}><span class="hint">Dhaka time. Confirm the lawful hours with counsel.</span></div>
    ${range('outbound.max_per_hour', 'Most outbound calls per hour', 1, 500, 1, '', '')}<div class="field full"><label for="s-dnc">Do-not-call list</label><textarea id="s-dnc" data-inp="dnc" ${ro} placeholder="One number per line, for example +8801711000999">${esc(s.outbound.do_not_call.join('\n'))}</textarea><span class="hint">These numbers are never called, by a person or by the agent.</span></div></div>`;
  return `<div class="table-wrap"><table><thead><tr><th>Version</th><th>Saved</th><th>By</th><th>Note</th><th></th></tr></thead><tbody>${(App.page('versions', ((App.ready('settings') || {}).data || { versions: [] }).versions, 10).rows).map(v => `<tr><td class="mono">v${v.v} ${v.live ? badge('Live', 'good') : ''}</td><td class="num">${when(v.at)}</td><td>${esc(v.by)}</td><td>${esc(v.note)}</td><td class="r">${v.live || !isAdmin() ? '' : `<button class="btn sm" data-act="stRestore" data-v="${v.v}">Restore</button>`}</td></tr>`).join('') || '<tr><td colspan="5"><div class="empty">No saved versions yet. The built-in defaults are in use.</div></td></tr>'}${App.page('versions', ((App.ready('settings') || {}).data || { versions: [] }).versions, 10).row(5)}</tbody></table></div>`;
}
PAGES['agent-settings'] = {
  min: 'supervisor', keys: ['settings', 'tc:info', 'tc:custs'],
  load() { if (ST.tab === 'test') { load('tc:info', () => api('/agent/chat'), { ttl: 3000 }); load('tc:custs', () => api('/crm/customers'), { ttl: 30000 }); } load('settings', () => api('/settings/agent'), { ttl: 20000 }).then(c => { if (c.data && !dirty() && !ST.saving) { ST.base = clone(c.data.settings); ST.draft = clone(c.data.settings); } }); },
  view: () => pageHead(t('agent-settings'), 'How the agent behaves on new calls and in Try the agent. Every save is a numbered version you can restore. Calls in progress finish on the version they started with.', `<span class="badge warn" id="dirty" style="${dirty() ? '' : 'display:none'}">Unsaved changes</span>${isAdmin() ? '<button class="btn primary" data-act="stSave">Save as a new version</button>' : ''}`) +
    gate('supervisor', () => shown('settings', () => {
      if (!ST.draft) { ST.base = clone(App.ready('settings').data.settings); ST.draft = clone(ST.base); }
      const tabs = [['persona', 'Persona and voice'], ['turn', 'Turn-taking'], ['escalation', 'Escalation'], ['speech', 'Speech'], ['hours', 'Hours and routing'], ['outbound', 'Outbound calls'], ['recording', 'Recording and survey'], ['costs', 'Costs'], ['test', 'Test console'], ['versions', 'Versions']];
      return `<section class="card"><div class="card-body" style="display:flex;flex-direction:column;gap:18px">${isAdmin() ? '' : '<div class="banner"><div class="grow">You can read these settings. Only an administrator can change them.</div></div>'}<div class="tabs" role="tablist">${tabs.map(x => `<button role="tab" aria-selected="${ST.tab === x[0]}" data-act="stTab" data-tab="${x[0]}">${x[1]}</button>`).join('')}</div><div id="set-body">${settingsBody()}</div>
        ${isAdmin() && ST.tab !== 'versions' ? `<div class="field" style="max-width:520px"><label for="st-note">What changed? (optional)</label><input id="st-note" type="text" value="${esc(ST.note)}" data-inp="stNote" maxlength="200"></div>` : ''}
        <p class="hint">To try a change, save it and then open <a href="#try-agent">Try the agent</a>: it uses the live version.</p></div></section>`;
    }))
};
Object.assign(INP, {
  st: (e) => {
    let v = e.type === 'checkbox' ? e.checked : e.value;
    const again = e.dataset.rerender;
    if (e.dataset.num) { v = +v; const o = $('#out-' + e.dataset.path); if (o) o.textContent = v + (e.dataset.unit || ''); }
    if (e.dataset.path.startsWith('languages.')) {
      const k = e.dataset.path.split('.')[1], next = { ...(ST.draft.languages || { bn: true, en: true }), [k]: v };
      if (!next.bn && !next.en) { toast('At least one language must stay on.'); App.render(); return; }
      ST.draft.languages = next; if (!next[ST.draft.default_language]) ST.draft.default_language = next.bn ? 'bn' : 'en';
      const dd = $('#dirty'); if (dd) dd.style.display = dirty() ? '' : 'none'; App.render(); return;
    }
    setp(ST.draft, e.dataset.path, v); const d = $('#dirty'); if (d) d.style.display = dirty() ? '' : 'none';
    if (again) App.render();
  },
  dnc: e => { ST.draft.outbound.do_not_call = e.value.split(/\r?\n/).map(x => x.trim()).filter(Boolean); const d = $('#dirty'); if (d) d.style.display = dirty() ? '' : 'none'; },
  stNote: e => { ST.note = e.value; }
});
Object.assign(ACT, {
  stTab: el => { ST.tab = el.dataset.tab; if (ST.tab === 'test') { load('tc:info', () => api('/agent/chat'), { ttl: 3000 }); load('tc:custs', () => api('/crm/customers'), { ttl: 30000 }); } App.render(); },
  kwAdd: () => { const w = val('kw-new').trim(); if (!w) return; if (!ST.draft.escalation.keywords.includes(w.toLowerCase())) ST.draft.escalation.keywords.push(w.toLowerCase()); App.render(); },
  kwDel: el => { ST.draft.escalation.keywords.splice(+el.dataset.i, 1); App.render(); },
  stSave: async () => {
    ST.saving = true;
    try { const r = await api('/settings/agent', { method: 'PUT', body: { settings: ST.draft, note: ST.note } }); ST.base = clone(r.settings); ST.draft = clone(r.settings); ST.note = ''; delete C.settings; toast('Saved as version ' + r.version + '. New calls use it now.'); }
    catch (e) { toast(e.status === 422 ? 'Not saved: ' + e.message : App.errText(e, 'change settings')); }
    ST.saving = false; App.render();
  },
  stRestore: async el => {
    try { const r = await api('/settings/agent/rollback/' + el.dataset.v, { method: 'POST' }); ST.base = clone(r.settings); ST.draft = clone(r.settings); delete C.settings; toast('Restored version ' + el.dataset.v + ' as version ' + r.version); }
    catch (e) { toast(App.errText(e, 'restore versions')); }
    App.render();
  }
});

/* ---------- Numbers and routing ---------- */
/* ---- phone lines: add, edit, take out of service, apply to LiveKit ---- */
const LN = state.lineEdit = { id: null, draft: null };
const lines = s => s.split(/\r?\n|,/).map(x => x.trim()).filter(Boolean);
function lineStatus(l) {
  if (!l.enabled) return badge('Out of service', 'warn');
  if (l.health.failing) return badge('Failing', 'crit');
  if (!l.applied) return badge('Not in LiveKit yet', 'warn');
  return badge('In service', 'good');
}
function linesCard(n) {
  const c = App.ready('lines'); if (!c) return card('Phone lines', '<p class="muted">Loading…</p>'); if (c.err) return card('Phone lines', problem(c.err));
  const d = c.data, admin = isAdmin();
  const rows = d.lines.map(l => `<tr><td><b>${esc(l.name)}</b><div class="small muted">${l.kind === 'inbound' ? 'Inbound' : 'Outbound'}${l.note ? ' · ' + esc(l.note) : ''}</div></td>
    <td class="mono">${l.kind === 'inbound' ? l.numbers.map(esc).join('<br>') : esc(l.caller_id)}</td>
    <td class="small">${l.kind === 'inbound' ? (l.allowed_addresses.length ? l.allowed_addresses.map(esc).join('<br>') : badge('Any address', 'warn')) : `<span class="mono">${esc(l.address)}</span>${l.username ? `<div class="muted">login ${esc(l.username)}${l.has_password ? ' · password saved' : ' · no password'}</div>` : ''}`}</td>
    <td class="num">${l.kind === 'outbound' ? l.priority : ''}</td><td>${lineStatus(l)}${l.kind === 'outbound' && l.health.attempts ? `<div class="small muted">24 h: ${l.health.answered} answered, ${l.health.unanswered} not, ${l.health.line_errors} line errors</div>` : ''}${l.health.last_error ? `<div class="small muted" title="${esc(l.health.last_error)}">last error: ${esc(l.health.last_error.slice(0, 60))}</div>` : ''}</td>
    <td class="r">${admin ? `<button class="btn sm" data-act="lineEdit" data-id="${l.id}">Edit</button> <button class="btn sm" data-act="lineService" data-id="${l.id}">${l.enabled ? 'Take out of service' : 'Back in service'}</button> <button class="btn sm" data-act="lineDelete" data-id="${l.id}" data-name="${esc(l.name)}">Delete</button>` : ''}</td></tr>`).join('');
  const yaml = n.inbound.numbers.length ? `<p class="small muted" style="margin-top:10px">The config file also lists inbound numbers (${n.inbound.numbers.map(esc).join(', ')}). Add them as an inbound line here to manage them from the console.</p>` : '';
  return card('Phone lines', `${d.lines.length ? `<div class="table-wrap" style="margin:-14px -16px 0"><table><thead><tr><th>Line</th><th>Number</th><th>Carrier</th><th class="r">Priority</th><th>Status</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<div class="empty">No phone lines yet.' + (admin ? ' Add the line your carrier gives you.' : '') + '</div>'}${yaml}
    <p class="hint" style="margin-top:12px">An <b>inbound</b> line is the numbers your carrier delivers to LiveKit. An <b>outbound</b> line is a caller ID plus your carrier's address and login. With several outbound lines for the same caller ID, the lowest priority number is tried first and the next one takes over if it fails. <b>Out of service</b> really stops using a line: calls go through the next one, or are refused if there is none.</p>`,
    admin ? `<div class="btn-row"><button class="btn primary" data-act="lineNew">Add line</button><button class="btn" data-act="linePreview" ${d.lines.length ? '' : 'disabled'}>Apply to LiveKit</button><button class="btn" data-act="lineVerify" ${d.lines.length ? '' : 'disabled'}>Check against LiveKit</button></div>` : '');
}
const lineModal = () => {
  const x = LN.draft, edit = LN.id != null, ob = x.kind === 'outbound';
  return `<h2 style="font-size:17px">${edit ? 'Edit line' : 'Add a phone line'}</h2><div class="form-grid">
    <div class="field"><label for="ln-kind">Kind</label><select id="ln-kind" data-inp="lnKind" ${edit ? 'disabled' : ''}>${selOpts([['outbound', 'Outbound (calls out)'], ['inbound', 'Inbound (calls in)']], x.kind)}</select></div>
    <div class="field"><label for="ln-name">Name</label><input id="ln-name" type="text" value="${esc(x.name)}" data-inp="ln" data-f="name" placeholder="${ob ? 'Local carrier' : 'Main support line'}"></div>
    ${ob ? `<div class="field"><label for="ln-cid">Caller ID</label><input id="ln-cid" type="tel" value="${esc(x.caller_id)}" data-inp="ln" data-f="caller_id" placeholder="+880 2 5555 0100"><span class="hint">The number the customer sees. Lines with the same caller ID back each other up.</span></div>
    <div class="field"><label for="ln-addr">Carrier address</label><input id="ln-addr" type="text" value="${esc(x.address)}" data-inp="ln" data-f="address" placeholder="sip.carrier.com:5060"></div>
    <div class="field"><label for="ln-user">Carrier login</label><input id="ln-user" type="text" autocomplete="off" value="${esc(x.username)}" data-inp="ln" data-f="username"></div>
    <div class="field"><label for="ln-pass">Carrier password</label><input id="ln-pass" type="password" autocomplete="new-password" placeholder="${x.has_password ? 'Saved. Type to replace.' : 'Leave empty if the carrier uses your IP address'}" data-inp="ln" data-f="password"><span class="hint">Stored encrypted. Never shown again.</span></div>
    <div class="field"><label for="ln-pri">Priority</label><select id="ln-pri" data-inp="ln" data-f="priority">${selOpts([1, 2, 3, 4, 5, 6, 7, 8, 9].map(String), String(x.priority))}</select><span class="hint">1 is tried first.</span></div>
    <div class="field"><label for="ln-nums">Other numbers this carrier may call from</label><textarea id="ln-nums" data-inp="ln" data-f="numbers" placeholder="One per line, optional">${esc(x.numbers)}</textarea></div>`
    : `<div class="field full"><label for="ln-nums">Numbers your carrier delivers to you</label><textarea id="ln-nums" data-inp="ln" data-f="numbers" placeholder="+8802555500100, one per line">${esc(x.numbers)}</textarea></div>
    <div class="field full"><label for="ln-allow">Carrier addresses allowed to send calls</label><textarea id="ln-allow" data-inp="ln" data-f="allowed_addresses" placeholder="The carrier's IP addresses or networks, one per line">${esc(x.allowed_addresses)}</textarea><span class="hint">Leave empty and anyone who can reach LiveKit could send calls to the agent. Ask your carrier for these.</span></div>`}
    <div class="field full"><label for="ln-note">Note</label><input id="ln-note" type="text" value="${esc(x.note)}" data-inp="ln" data-f="note" maxlength="300" placeholder="Optional"></div></div>
    <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="lineSave">${edit ? 'Save line' : 'Add line'}</button></div>`;
};
const lineFail = e => toast(e.status === 422 || e.status === 409 || e.status === 503 || e.status === 502 ? e.message : App.errText(e, 'change phone lines'));
const lineReload = () => { delete C.lines; delete C.numbers; delete C['dial:lines']; App.refreshLines(); App.render(); };
Object.assign(INP, {
  ln: e => { LN.draft[e.dataset.f] = e.value; },
  lnKind: e => { LN.draft.kind = e.value; App.showModal(lineModal()); }
});
Object.assign(ACT, {
  lineNew: () => { LN.id = null; LN.draft = { kind: 'outbound', name: '', caller_id: '', address: '', username: '', password: '', priority: '1', numbers: '', allowed_addresses: '', note: '', has_password: false }; App.showModal(lineModal()); },
  lineEdit: el => { const l = ((App.ready('lines') || {}).data || { lines: [] }).lines.find(x => x.id === +el.dataset.id); if (!l) return; LN.id = l.id; LN.draft = { ...l, priority: String(l.priority), numbers: l.numbers.join('\n'), allowed_addresses: l.allowed_addresses.join('\n'), password: '' }; App.showModal(lineModal()); },
  lineSave: async () => {
    const x = LN.draft, body = { kind: x.kind, name: x.name, caller_id: x.caller_id, address: x.address, username: x.username, priority: +x.priority, note: x.note, numbers: lines(x.numbers), allowed_addresses: lines(x.allowed_addresses), password: x.password || null };
    try { await api(LN.id != null ? '/lines/' + LN.id : '/lines', { method: LN.id != null ? 'PUT' : 'POST', body }); App.closeOverlay(); toast(LN.id != null ? 'Line saved. Use Apply to LiveKit to send the change.' : 'Line added. Use Apply to LiveKit to create it.'); lineReload(); } catch (e) { lineFail(e); }
  },
  lineService: el => {
    const l = ((App.ready('lines') || {}).data || { lines: [] }).lines.find(x => x.id === +el.dataset.id); if (!l) return;
    App.showModal(`<h2 style="font-size:17px">${l.enabled ? 'Take ' + esc(l.name) + ' out of service?' : 'Put ' + esc(l.name) + ' back in service?'}</h2><p>${l.enabled ? (l.kind === 'outbound' ? 'Outbound calls from ' + esc(l.caller_id) + ' will skip this line and use the next line with the same caller ID. If there is none, those calls are refused until it is back. Calls already in progress are not cut off.' : 'The agent stops answering calls on this line: its rule is removed in LiveKit. Calls already in progress are not cut off.') : 'The line is used again straight away.'}</p><div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn ${l.enabled ? 'danger' : 'primary'}" data-act="lineServiceGo" data-id="${l.id}" data-on="${l.enabled ? '' : '1'}">${l.enabled ? 'Take out of service' : 'Back in service'}</button></div>`);
  },
  lineServiceGo: async el => { App.closeOverlay(); try { const r = await api(`/lines/${el.dataset.id}/service`, { method: 'POST', body: { enabled: !!el.dataset.on } }); toast(r.note || (el.dataset.on ? 'The line is back in service.' : 'The line is out of service.')); lineReload(); } catch (e) { lineFail(e); } },
  lineDelete: el => App.showModal(`<h2 style="font-size:17px">Delete ${esc(el.dataset.name)}?</h2><p>It is removed from the console and, if LiveKit is set up, from LiveKit too. This cannot be undone.</p><div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn danger" data-act="lineDeleteGo" data-id="${el.dataset.id}">Delete line</button></div>`),
  lineDeleteGo: async el => { App.closeOverlay(); try { const r = await api('/lines/' + el.dataset.id, { method: 'DELETE' }); toast(['Line deleted.', ...r.notes].join(' ')); lineReload(); } catch (e) { lineFail(e); } },
  linePreview: async () => {
    try {
      const plan = await api('/lines/preview'), open = ((App.ready('lines') || {}).data || { lines: [] }).lines.some(l => l.kind === 'inbound' && l.enabled && !l.allowed_addresses.length);
      App.showModal(`<h2 style="font-size:17px">Apply to LiveKit</h2><p class="muted">This creates or updates the SIP lines and rules in your LiveKit project. Nothing is sent until you press Apply.</p><div class="list" style="max-height:280px;overflow:auto">${plan.map(p => `<div class="list-item"><div style="flex:1;min-width:0"><b>${esc(p.name)}</b><div class="small">${esc(p.action)}</div></div></div>`).join('')}</div>
        ${open ? '<div class="field" style="margin-top:12px"><label><input type="checkbox" id="ln-open"> I accept calls from any address on the inbound line that has no carrier addresses</label></div>' : ''}
        <div class="btn-row" style="justify-content:flex-end;margin-top:12px"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="lineApply">Apply</button></div>`);
    } catch (e) { lineFail(e); }
  },
  lineApply: async () => {
    const open = !!($('#ln-open') && $('#ln-open').checked);
    try { const r = await api('/lines/apply', { method: 'POST', body: { allow_open_inbound: open } }); App.showModal(`<h2 style="font-size:17px">Applied</h2><div class="list" style="max-height:300px;overflow:auto">${r.report.map(x => `<div class="list-item"><span class="stripe ${x.ok ? 'good' : 'crit'}"></span><div style="flex:1;min-width:0"><b>${esc(x.name)}</b><div class="small">${esc(x.message)}</div></div></div>`).join('')}</div><div class="btn-row" style="justify-content:flex-end;margin-top:12px"><button class="btn primary" data-act="closeOverlay">Close</button></div>`); lineReload(); }
    catch (e) { App.closeOverlay(); lineFail(e); }
  },
  lineVerify: async () => {
    try { const r = await api('/lines/verify', { method: 'POST' }); App.showModal(`<h2 style="font-size:17px">Lines in LiveKit</h2><div class="list" style="max-height:300px;overflow:auto">${r.report.map(x => `<div class="list-item"><span class="stripe ${x.ok ? 'good' : 'warn'}"></span><div style="flex:1;min-width:0"><b>${esc(x.name)}</b><div class="small">${esc(x.message)}</div></div></div>`).join('')}</div><div class="btn-row" style="justify-content:flex-end;margin-top:12px"><button class="btn primary" data-act="closeOverlay">Close</button></div>`); }
    catch (e) { lineFail(e); }
  }
});
const carrierCard = () => {
  const c = App.ready('carriers'); if (!c) return card('Phone lines, last 24 hours', '<p class="muted">Loading…</p>'); if (c.err) return card('Phone lines, last 24 hours', problem(c.err));
  const d = c.data, oc = Object.entries(d.outcomes_24h || {});
  return card('Phone lines, last 24 hours', `${d.lines.length ? `<div class="table-wrap" style="margin:-14px -16px 12px"><table><thead><tr><th>Caller ID</th><th class="r">Placed</th><th class="r">Answered</th><th class="r">Not answered</th><th class="r">Answer rate</th></tr></thead><tbody>${d.lines.map(l => `<tr><td class="mono">${esc(l.caller_id)}</td><td class="r num">${l.placed}</td><td class="r num">${l.answered}</td><td class="r num">${l.unanswered}</td><td class="r num">${l.answer_rate == null ? '—' : l.answer_rate + '%'}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted">No outbound calls placed in the last 24 hours.</p>'}
    <div class="btn-row">${badge('Inbound calls handled: ' + d.inbound_24h, d.inbound_24h ? 'good' : '')}${oc.map(([k, v]) => badge(cap(k) + ' ' + v)).join('')}</div>`, badge(d.livekit ? 'LiveKit set' : 'LiveKit not set', d.livekit ? 'good' : 'warn') + '<span class="hint" style="margin-left:8px">Answer rate is people picking up, not line quality</span>');
};
const routingCard = () => {
  const st = App.ready('settings'); if (!st) return card('Routing rules', '<p class="muted">Loading…</p>'); if (st.err) return card('Routing rules', problem(st.err));
  const s = st.data.settings, h = s.hours, r = s.routing, o = s.outbound;
  const rules = [[true, 'An inbound call to any of your numbers', 'Answered by the agent'],
    [h.enabled, 'Outside business hours', h.after_hours === 'message' ? 'Play the closing message, then end the call' : h.after_hours === 'handoff' ? 'Transfer to a person' : 'The agent answers and offers a callback'],
    [r.max_concurrent > 0, 'More than ' + r.max_concurrent + ' calls at once', 'Say all assistants are busy and promise a callback'],
    [true, 'The caller asks for a person, is upset, or mentions legal action or safety', 'Transfer to a person at once'],
    [true, 'Wrong codes or not understood', 'After ' + s.escalation.max_failed_verifications + ' wrong codes or ' + s.escalation.max_unclear_turns + ' misunderstood turns: transfer to a person'],
    [r.max_call_minutes > 0, 'A call longer than ' + r.max_call_minutes + ' minutes', 'Offer a transfer to a person'],
    [!state.kill, 'The kill switch is off', 'The agent answers new calls. When it is on, every new call goes to a person.'],
    [true, 'Outbound calls', 'Only between ' + o.window_start + ' and ' + o.window_end + ', at most ' + o.max_per_hour + ' an hour, never to the do-not-call list']];
  return card('Routing rules', `<div class="list" style="margin:-14px -16px -16px">${rules.map((x, i) => `<div class="list-item"><span class="mono muted">#${i + 1}</span><div style="flex:1;min-width:0"><b>If</b> ${esc(x[1])}<div class="muted"><b>Then</b> ${esc(x[2])}</div></div>${x[0] ? badge('On', 'good') : badge('Off')}</div>`).join('')}</div>`, '<button class="btn sm" data-act="go" data-to="agent-settings">Change in Agent settings</button>');
};
PAGES['numbers-routing'] = {
  min: 'supervisor', keys: ['numbers', 'numbers:ready', 'carriers', 'settings', 'lines'], load() { load('lines', () => api('/lines'), { ttl: 4000 }); load('numbers', () => api('/ops/numbers'), { ttl: 15000 }); load('numbers:ready', () => api('/ops/readiness'), { ttl: 15000 }); load('carriers', () => api('/ops/carriers'), { ttl: 15000 }); load('settings', () => api('/settings/agent'), { ttl: 20000 }); },
  view: () => pageHead(t('numbers-routing'), 'Where calls come in and go out, as configured for this server.') + gate('supervisor', () => shown('numbers', n => {
    const r = App.ready('numbers:ready'), pick = id => r && !r.err ? r.data.items.find(i => i.id === id) : null;
    const status = (label, ok, detail, page) => `<div class="list-item"><span class="stripe ${ok ? 'good' : 'warn'}"></span><div style="flex:1;min-width:0"><b>${label}</b><div class="small muted">${esc(detail)}</div>${!ok && page ? `<button class="btn sm ghost" style="padding-left:0;color:var(--accent)" data-act="go" data-to="${page}">Fix this →</button>` : ''}</div></div>`;
    const sms = pick('sms');
    return `<div class="grid g-2">${card('Connections', `<div class="list" style="margin:-14px -16px -16px">${status('LiveKit (carries the calls)', n.livekit, n.livekit ? 'URL, key and secret are set' : 'Not set. Calls cannot be placed or answered.', 'integrations')}${status('Human hand-off', n.transfer_to, n.transfer_to ? 'A transfer number is configured' : 'No transfer number: the agent promises a callback instead. Set handoff.transfer_to in the config.', '')}${sms ? status('SMS for verification codes', sms.ok, sms.detail, sms.page) : ''}</div>`)}
      ${card('Outbound rules', `<dl class="kv"><dt>Calling hours (Dhaka)</dt><dd>${esc(n.policy.window[0])} to ${esc(n.policy.window[1])}</dd><dt>Most calls per hour</dt><dd>${n.policy.max_per_hour}</dd><dt>Do-not-call numbers</dt><dd>${n.policy.do_not_call}</dd></dl>`, '<button class="btn sm" data-act="go" data-to="agent-settings">Change in Agent settings</button>')}</div>
    ${carrierCard()}${routingCard()}
    ${linesCard(n)}`;
  }))
};

/* ---------- Integrations (API keys) ---------- */
const IG_GLYPH = {
  llm: ['#7c5cff', '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16v4M17 18h4"/>'],
  livekit: ['#0a84f5', '<path d="M3 12h2M7 8v8M11 5v14M15 9v6M19 11v2"/>'],
  sms: ['#12a6d8', '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'],
  deepgram: ['#13a87c', '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4"/>'],
  openai: ['#2f3b4c', '<rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>'],
  elevenlabs: ['#e0701a', '<path d="M11 5L6 9H2v6h4l5 4zM15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/>'],
  azure: ['#0f6cbd', '<path d="M18 10a6 6 0 0 0-11.7-1.5A4.5 4.5 0 0 0 7 18h11a4 4 0 0 0 0-8z"/>'],
  google: ['#d9453a', '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>'],
  recording: ['#c2306b', '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5" fill="currentColor"/>']
};
const igIcon = (id, size = 44) => { const [c, g] = IG_GLYPH[id] || ['#667085', '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>']; return `<span class="ig-ico" style="width:${size}px;height:${size}px;--ig:${c}"><svg width="${Math.round(size * 0.5)}" height="${Math.round(size * 0.5)}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${g}</svg></span>`; };
const igState = state.ig = { open: '' };
const igGroups = () => ((App.ready('integrations') || {}).data || []);
const igPane = g => `<div class="row-between" style="align-items:flex-start"><div style="display:flex;gap:12px;align-items:center;min-width:0">${igIcon(g.id, 48)}<div style="min-width:0"><h2 style="font-size:18px">${esc(g.title)}</h2><span class="btn-row" style="gap:6px;margin-top:4px">${g.need === 'required' ? badge('Required', 'accent') : badge('Optional')}${g.ready ? badge('Ready', 'good') : badge('Incomplete', 'warn')}</span></div></div><button class="btn sm ghost" data-act="closeOverlay" aria-label="Close">${App.icon('x', 16)}</button></div>
  <p class="small muted" style="margin:0">${esc(g.purpose)}</p>${g.why ? `<p class="small" style="margin:0;font-weight:500">${g.need === 'required' ? 'Required: ' : 'Optional: '}${esc(g.why)}</p>` : ''}
  ${g.fields.map(f => `<div class="field"><label for="ig-${f.name}">${esc(f.label)} <span class="mono muted" style="font-weight:400">${f.name}</span></label><div class="btn-row">${f.choices.length ? `<select id="ig-${f.name}" style="flex:1;min-width:160px">${selOpts([['', f.set ? 'Keep ' + (f.choices.find(c => c[0] === f.value) || [0, f.value])[1] : (f.choices[0][1] + ' (default)')], ...f.choices], '')}</select>` : `<input id="ig-${f.name}" type="${f.secret ? 'password' : 'text'}" autocomplete="off" style="flex:1;min-width:160px" placeholder="${f.set ? (f.secret ? 'Saved. Type to replace.' : esc(f.value)) : esc(f.hint || 'Not set')}" value="${f.set && !f.secret ? esc(f.value) : ''}">`}${f.set ? badge(f.source === 'saved' ? 'Saved here' : 'Set on the server', f.source === 'saved' ? 'good' : 'info') : badge(f.optional ? 'Default' : 'Not set', f.optional ? '' : 'warn')}${f.source === 'saved' ? `<button class="btn sm" data-act="igRemove" data-name="${f.name}">Remove</button>` : ''}</div></div>`).join('')}
  <div class="btn-row"><button class="btn primary" data-act="igSave" data-g="${g.id}">Save</button>${g.testable ? `<button class="btn" data-act="igTest" data-g="${g.id}">Test connection</button>` : ''}</div><div class="small muted" id="igres-${g.id}" aria-live="polite"></div>`;
const igShow = id => { const g = igGroups().find(x => x.id === id); if (!g) return; igState.open = id; App.showDrawer(igPane(g)); };
PAGES.integrations = {
  min: 'admin', keys: ['integrations'], load() { load('integrations', () => api('/ops/integrations'), { ttl: 3000 }); },
  view: () => pageHead(t('integrations'), 'Keys for the outside services the agent uses. Select one to set it up. They are stored encrypted, take effect at once, and are never shown again after you save them. <b>Required</b> ones are highlighted: the agent cannot take real calls without them.') + gate('admin', () => shown('integrations', all => {
    const rank = g => g.need === 'required' ? 0 : 1, groups = all.map((g, i) => ({ g, i })).sort((a, b) => rank(a.g) - rank(b.g) || a.i - b.i).map(x => x.g);
    const req = groups.filter(g => g.need === 'required'), done = req.filter(g => g.ready).length;
    const tile = g => `<button class="ig-tile ${g.need === 'required' ? 'req' : ''} ${g.need === 'required' && !g.ready ? 'missing' : ''}" data-act="igOpen" data-g="${g.id}" id="ig-${g.id}" aria-label="${esc(g.title)}: ${g.ready ? 'ready' : 'needs setting up'}">${igIcon(g.id)}<b>${esc(g.title)}</b><span class="btn-row" style="gap:4px;justify-content:center">${g.need === 'required' ? badge('Required', 'accent') : ''}${g.ready ? badge('Ready', 'good') : badge('Incomplete', 'warn')}</span></button>`;
    const sum = `<div class="row-between" style="margin-bottom:10px"><h2 style="font-size:15px">Must-have integrations</h2>${badge(done + ' of ' + req.length + ' ready', done === req.length ? 'good' : 'warn')}</div>`;
    const others = groups.filter(g => g.need !== 'required');
    return `<section style="margin-bottom:22px">${sum}<div class="ig-grid">${req.map(tile).join('')}</div></section><section><h2 style="font-size:15px;margin-bottom:10px">Optional providers</h2><div class="ig-grid">${others.map(tile).join('')}</div></section>`;
  }))
};
const igRefresh = async () => { ['integrations', 'dash:ready', 'numbers:ready', 'tc:info'].forEach(k => delete C[k]); await load('integrations', () => api('/ops/integrations'), { ttl: 3000 }); App.render(); if (igState.open && $('#overlay .drawer')) igShow(igState.open); };
Object.assign(ACT, {
  igOpen: el => igShow(el.dataset.g),
  igSave: async el => {
    const g = igGroups().find(x => x.id === el.dataset.g); if (!g) return;
    let n = 0;
    for (const f of g.fields) {
      const v = val('ig-' + f.name).trim(); if (!v || (!f.secret && f.set && v === f.value)) continue;
      try { await api('/ops/integrations/' + f.name, { method: 'PUT', body: { value: v } }); n++; const i = $('#ig-' + f.name); if (i) i.value = ''; } catch (e) { toast(f.label + ': ' + (e.status === 422 ? e.message : App.errText(e, 'save keys'))); return; }
    }
    toast(n ? 'Saved. It is in use now.' : 'Nothing to save: type a value first.'); if (n) await igRefresh();
  },
  igRemove: async el => { try { await api('/ops/integrations/' + el.dataset.name, { method: 'DELETE' }); toast('Removed'); await igRefresh(); } catch (e) { toast(App.errText(e, 'remove keys')); } },
  igTest: async el => {
    const out = $('#igres-' + el.dataset.g); if (out) out.textContent = 'Testing…';
    try { const r = await api(`/ops/integrations/${el.dataset.g}/test`, { method: 'POST' }); if (out) { out.textContent = (r.ok ? '✓ ' : '✗ ') + r.message; out.style.color = r.ok ? 'var(--good)' : 'var(--crit)'; } }
    catch (e) { if (out) out.textContent = App.errText(e, 'run the test'); }
  }
});

/* ---------- Users and access ---------- */
const ROLES = [['viewer', 'Viewer'], ['qa', 'QA reviewer'], ['supervisor', 'Supervisor'], ['admin', 'Administrator']];
const roleName = r => (ROLES.find(x => x[0] === r) || [r, r])[1];
PAGES['users-roles'] = {
  min: 'admin', keys: ['access', 'users'],
  load() { load('access', () => api('/ops/access'), { ttl: 15000 }); load('users', () => api('/users'), { ttl: 5000 }); },
  view: () => pageHead(t('users-roles'), 'Who can sign in, what each role may do, and who has been using the console.', '<button class="btn primary" data-act="userNew">Add a person</button>') + gate('admin', () => shown('access', a => {
    const u = App.ready('users'), accounts = u && !u.err ? u.data : null;
    const me = state.me ? state.me.username : '';
    return `${accounts ? card('People', `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Person</th><th>Role</th><th>Active</th><th>Last signed in</th><th></th></tr></thead><tbody>${App.page('people', accounts, 10).rows.map(x => `<tr><td><b>${esc(x.name)}</b>${x.username === me ? ' ' + badge('you', 'accent') : ''}<div class="mono muted">${esc(x.username)}</div></td>
      <td><select aria-label="Role for ${esc(x.name)}" data-inp="userRole" data-id="${x.id}" style="max-width:170px">${selOpts(ROLES, x.role)}</select></td>
      <td><label class="switch"><input type="checkbox" ${x.active ? 'checked' : ''} ${x.username === me ? 'disabled' : ''} data-inp="userActive" data-id="${x.id}" aria-label="${esc(x.name)} active"><span></span></label></td>
      <td class="num">${x.last_login ? when(x.last_login) : '<span class="muted">Never</span>'}</td><td class="r"><button class="btn sm" data-act="userReset" data-id="${x.id}" data-name="${esc(x.name)}">Reset password</button></td></tr>`).join('')}${App.page('people', accounts, 10).row(5)}</tbody></table></div>`, '<span class="hint">Changing a role or deactivating someone signs them out at once</span>')
      : card('How people sign in', a.auth_mode === 'oidc' ? '<p>Staff sign in with your company identity provider. Their role comes from their group there. To add or remove someone, change their group in the identity provider.</p>' : '<p>This server uses shared development tokens (<span class="mono">API_TOKENS</span>), so there are no individual accounts. Set <span class="mono">auth.mode: local</span> in the config to give each person their own username, password and role.</p>', badge(a.auth_mode, 'warn'))}
    <div class="grid g-2">${card('Roles', `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Role</th><th>Can</th></tr></thead><tbody>${a.roles.map(r => `<tr><td><b>${esc(roleName(r.role))}</b>${a.you.role === r.role ? ' ' + badge('you', 'accent') : ''}</td><td>${r.can.map(c => `<div>${esc(c)}</div>`).join('')}</td></tr>`).join('')}</tbody></table></div>`)}
    ${card('Recent activity by person', a.people.length ? `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Person</th><th>Last action</th><th>When</th><th class="r">Actions</th></tr></thead><tbody>${App.page('activity', a.people, 10).rows.map(p => `<tr><td><b>${esc(p.name)}</b></td><td class="mono">${esc(p.last_action)}</td><td class="num">${when(p.last_at)}</td><td class="r num">${p.actions}</td></tr>`).join('')}${App.page('activity', a.people, 10).row(4)}</tbody></table></div>` : '<div class="empty">No recorded activity yet.</div>', '<span class="hint">From the audit log</span>')}</div>`;
  }))
};
Object.assign(INP, {
  userRole: async e => { try { await api('/users/' + e.dataset.id, { method: 'PUT', body: { role: e.value } }); toast('Role changed. They are signed out and will see the new role when they sign in again.'); } catch (x) { toast(x.message); } delete C.users; App.render(); },
  userActive: async e => { try { await api('/users/' + e.dataset.id, { method: 'PUT', body: { active: e.checked } }); toast(e.checked ? 'Account turned on' : 'Account turned off and signed out'); } catch (x) { toast(x.message); } delete C.users; App.render(); }
});
Object.assign(ACT, {
  userNew: () => {
    if (!App.ready('users') || App.ready('users').err) { toast('This server does not use individual accounts (auth.mode: local).'); return; }
    App.showModal(`<h2 style="font-size:17px">Add a person</h2><div class="form-grid"><div class="field"><label for="nu-name">Name</label><input id="nu-name" type="text"></div><div class="field"><label for="nu-user">Username</label><input id="nu-user" type="text" autocomplete="off" placeholder="for example: farzana"></div>
      <div class="field"><label for="nu-role">Role</label><select id="nu-role">${selOpts(ROLES, 'viewer')}</select></div><div class="field"><label for="nu-pass">Temporary password</label><input id="nu-pass" type="text" autocomplete="off"><span class="hint">At least 10 characters. Tell them in person; they can change it under their account menu.</span></div></div>
      <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="userSave">Add person</button></div>`);
  },
  userSave: async () => {
    try { await api('/users', { method: 'POST', body: { name: val('nu-name'), username: val('nu-user'), role: val('nu-role'), password: val('nu-pass') } }); App.closeOverlay(); toast('Added'); delete C.users; App.render(); } catch (e) { toast(e.message); }
  },
  userReset: el => App.showModal(`<h2 style="font-size:17px">Reset password for ${esc(el.dataset.name)}</h2><p class="muted">They are signed out everywhere and must use the new password.</p><div class="field"><label for="rp-pass">New temporary password</label><input id="rp-pass" type="text" autocomplete="off"></div>
    <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="userResetGo" data-id="${el.dataset.id}">Reset password</button></div>`),
  userResetGo: async el => { try { await api(`/users/${el.dataset.id}/password`, { method: 'POST', body: { password: val('rp-pass') } }); App.closeOverlay(); toast('Password reset'); } catch (e) { toast(e.message); } }
});

/* ---------- Sync (Frappe and Salesforce, switched off by default) ---------- */
const SYNC_WORDS = { 'call.logged': 'Call log', 'case.created': 'New case', 'case.status': 'Case status', 'case.note': 'Case note', 'appointment.booked': 'Appointment booked', 'appointment.changed': 'Appointment moved', 'appointment.cancelled': 'Appointment cancelled', 'customer.saved': 'Customer saved' };
const SINKS = { salesforce: 'Salesforce', frappe: 'Frappe (Reckon CRM)' };
PAGES.sync = {
  min: 'admin', keys: ['sync'], load() { load('sync', () => api('/ops/sync'), { ttl: 5000 }); },
  view: () => pageHead(t('sync'), 'Whether calls, cases, notes and appointments are copied to Salesforce and Frappe. Nothing a caller waits on depends on this.', '<button class="btn" data-act="syncRefresh">Refresh</button>') + gate('admin', () => shown('sync', d => {
    if (!d.enabled) return card('Sync is off', '<p>This is the normal state. Turn it on in the config (<span class="mono">sync.enabled: true</span>, then enable a sink), set its credentials in the environment and run <span class="mono">python -m agent.sync</span>. Until then nothing is sent anywhere.</p>');
    const sinks = Object.keys(d.sinks);
    return (sinks.length ? `<div class="grid g-2">${sinks.map(s => { const c = d.sinks[s], dead = c.dead || 0; return card(esc(SINKS[s] || s), `<div class="btn-row">${badge((c.pending || 0) + ' waiting', c.pending ? 'warn' : '')}${badge((c.done || 0) + ' delivered', 'good')}${badge(dead + ' gave up', dead ? 'crit' : '')}</div>`); }).join('')}</div>` : card('No events yet', '<p class="muted">Nothing has happened that needs syncing, or the worker has not run yet.</p>')) +
      card('Needs attention', `<div class="table-wrap" style="margin:-14px -16px -16px"><table><thead><tr><th>Event</th><th>Sent to</th><th>What</th><th>Status</th><th>Last error</th><th></th></tr></thead><tbody>${App.page('problems', d.problems, 10).rows.map(p => `<tr><td class="mono">#${p.outbox_id}</td><td>${esc(SINKS[p.sink] || p.sink)}</td><td>${esc(SYNC_WORDS[p.kind] || p.kind)}<div class="mono muted">${esc(p.entity)}</div></td><td>${p.status === 'dead' ? badge('Gave up', 'crit') : badge('Retrying', 'warn')}<div class="small muted">${p.attempts} attempt${p.attempts === 1 ? '' : 's'}</div></td><td class="small">${esc(p.last_error || p.note || '')}</td><td class="r">${p.status === 'dead' ? `<button class="btn sm" data-act="syncRetry" data-id="${p.outbox_id}" data-sink="${esc(p.sink)}">Retry</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="6"><div class="empty">Nothing is stuck.</div></td></tr>'}${App.page('problems', d.problems, 10).row(6)}</tbody></table></div>`);
  }))
};
Object.assign(ACT, {
  syncRefresh: () => { delete C.sync; App.render(); },
  syncRetry: async el => { try { await api(`/ops/sync/${el.dataset.id}/${encodeURIComponent(el.dataset.sink)}/retry`, { method: 'POST' }); toast('Queued for another try'); } catch (e) { toast(e.status === 404 ? 'That event is no longer waiting for a retry.' : e.message); } delete C.sync; App.render(); }
});

/* ---------- Audit log ---------- */
const AU = state.audit = { q: '' };
PAGES.audit = {
  min: 'admin', keys: ['audit'], load() { load('audit', () => api('/audit?limit=300'), { ttl: 8000 }); },
  view: () => pageHead(t('audit'), 'Every change made through the console, with who made it. Secret values are never recorded.', '<button class="btn" data-act="auditRefresh">Refresh</button>') + gate('admin', () => shown('audit', rows => `<div class="card"><div class="card-body"><div class="toolbar"><div class="field"><label for="au-q">Filter</label><input id="au-q" type="search" placeholder="Person or action, for example settings" value="${esc(AU.q)}" data-inp="auQ"></div></div></div><div class="table-wrap"><table><thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Details</th></tr></thead><tbody id="au-body">${auRows(rows)}</tbody></table></div></div>`))
};
const auRows = rows => { const q = AU.q.trim().toLowerCase(), r = rows.filter(x => !q || (x.actor + x.action + x.target).toLowerCase().includes(q)); const pg = App.page('audit', r, 20); return r.length ? pg.rows.map(x => `<tr><td class="num">${when(x.at)}</td><td>${esc(x.actor)}</td><td class="mono">${esc(x.action)}</td><td class="mono">${esc(x.target)}</td><td class="small mono muted">${esc(Object.keys(x.detail || {}).length ? JSON.stringify(x.detail) : '')}</td></tr>`).join('') + pg.row(5) : '<tr><td colspan="5"><div class="empty">Nothing recorded yet.</div></td></tr>'; };
INP.auQ = e => { AU.q = e.value; App.pgReset('audit'); const c = App.ready('audit'); if (c && !c.err) $('#au-body').innerHTML = auRows(c.data); };
ACT.auditRefresh = () => { delete C.audit; App.render(); };

/* the console starts once every page file has registered */
App.start();
})();
