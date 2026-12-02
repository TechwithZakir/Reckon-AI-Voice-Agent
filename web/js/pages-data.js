/* Data pages: Customers, Orders, Cases, Appointments, Knowledge base. The built-in CRM is the source; staff edit it here and the agent reads exactly what is saved. */
(() => {
'use strict';
const App = window.App, { PAGES, ACT, INP, C, state, api, esc, tx, badge, card, pageHead, gate, load, loading, problem, selOpts, val, toast, when, cap } = App;
const t = App.t, $ = App.$;
const shown = (key, build) => { const c = App.ready(key); return !c ? loading() : c.err ? problem(c.err) : build(c.data); };
const reload = (...keys) => { keys.forEach(k => delete C[k]); App.render(); };
const crmDo = async (fn, done) => { try { await fn(); toast(done); return true; } catch (e) { toast(e.status === 501 ? 'The built-in CRM is not the active adapter on this server.' : App.errText(e, 'manage CRM data')); return false; } };

/* ---------- Customers ---------- */
const CU = state.cust = { q: '', drawer: null };
PAGES.customers = {
  min: 'viewer', keys: ['customers'],
  load() {
    load('customers', async () => {
      const masked = await api('/customers');
      if (!App.can('supervisor')) return masked.map(c => ({ ...c, phone: '—', email: '—', editable: false }));
      // staff see the CRM itself: it is the source of truth for who exists, with the call and case history added where the log knows it
      const by = Object.fromEntries(masked.map(c => [c.id, c]));
      return (await api('/crm/customers')).map(c => ({ cases: [], appts: [], call_ids: [], since: '', ...(by[c.id] || {}), id: c.id, name: c.name, tier: c.tier || (by[c.id] || {}).tier || 'Standard', phone: c.phone || '—', email: c.email || '—', editable: true }));
    });
  },
  view: () => pageHead(t('customers'), App.can('supervisor') ? 'The people the agent talks to, from the built-in CRM. The agent identifies a caller by the phone number saved here.' : 'The people the agent talks to. Phone numbers and emails are hidden for your role.', App.can('supervisor') ? '<button class="btn primary" data-act="custNew">New customer</button>' : '') +
    gate('viewer', () => shown('customers', list => `<div class="card"><div class="card-body"><div class="toolbar"><div class="field"><label for="cu-q">Search</label><input id="cu-q" type="search" placeholder="Name, phone or customer ID" value="${esc(CU.q)}" data-inp="custQ"></div></div></div>
      <div class="table-wrap"><table><thead><tr><th>Customer</th><th>Phone</th><th>Tier</th><th class="r">Open cases</th><th>Next appointment</th><th>Calls with the agent</th></tr></thead><tbody id="cust-body">${custRows(list)}</tbody></table></div></div>`))
};
function custRows(list) {
  const q = CU.q.trim().toLowerCase(), rows = list.filter(c => !q || (c.name + c.phone + c.id).toLowerCase().includes(q));
  if (!rows.length) return `<tr><td colspan="6"><div class="empty">${list.length ? 'No customers match this search.' : 'No customers yet.' + (App.can('supervisor') ? ' Add the first one with New customer.' : '')}</div></td></tr>`;
  const pg = App.page('customers', rows, 15);
  return pg.rows.map(c => `<tr class="clickable" data-act="openCust" data-id="${esc(c.id)}" tabindex="0"><td><b>${esc(c.name)}</b><div class="mono muted">${esc(c.id)}</div></td><td class="mono">${esc(c.phone)}</td><td>${badge(c.tier, c.tier === 'Premium' ? 'accent' : '')}</td><td class="r num">${c.cases.filter(x => x.status !== 'Closed').length}</td><td>${c.appts[0] ? esc(c.appts[0].when) : '<span class="muted">None</span>'}</td><td>${c.call_ids.length} call${c.call_ids.length === 1 ? '' : 's'}</td></tr>`).join('') + pg.row(6);
}
INP.custQ = e => { CU.q = e.value; App.pgReset('customers'); const c = App.ready('customers'); if (c && !c.err) $('#cust-body').innerHTML = custRows(c.data); };
function custDrawer(id) {
  const c = ((App.ready('customers') || {}).data || []).find(x => x.id === id); if (!c) return '';
  const brief = App.can('supervisor') ? App.ready('ai:brief:' + id) : null;
  return `<div class="row-between"><div><h2 style="font-size:18px">${esc(c.name)}</h2><span class="mono muted">${esc(c.id)}</span></div><button class="btn sm ghost" data-act="closeOverlay" aria-label="Close">${App.icon('x', 16)}</button></div>
  <dl class="kv"><dt>Phone</dt><dd class="mono">${esc(c.phone)}</dd><dt>Email</dt><dd class="mono">${esc(c.email)}</dd><dt>Customer since</dt><dd>${esc(c.since)}</dd><dt>Tier</dt><dd>${badge(c.tier, c.tier === 'Premium' ? 'accent' : '')}</dd></dl>
  ${c.editable ? `<div class="btn-row"><button class="btn" data-act="custEdit" data-id="${esc(id)}">Edit customer</button></div>` : ''}
  ${card('Cases', c.cases.length ? `<div style="display:flex;flex-direction:column;gap:8px">${c.cases.map(x => `<div class="row-between"><span><span class="mono">${esc(x.id)}</span> ${tx(x.subject)}</span>${badge(x.status, x.status === 'Escalated' ? 'crit' : x.status === 'Open' ? 'info' : x.status === 'Callback' ? 'warn' : '')}</div>`).join('')}</div>` : '<span class="muted">No cases.</span>')}
  ${card('Appointments', c.appts.length ? c.appts.map(x => `<div class="row-between"><span><span class="mono">${esc(x.id)}</span> ${esc(x.service)}</span><span>${esc(x.when)}</span></div>`).join('') : '<span class="muted">No upcoming appointments.</span>')}
  ${card('Calls with the agent', c.call_ids.length ? c.call_ids.map(cid => `<button class="list-item click" style="padding:8px 0" data-act="openCall" data-id="${esc(cid)}"><div style="flex:1"><span class="mono">${esc(cid)}</span></div></button>`).join('') : '<span class="muted">No calls yet.</span>')}
  ${App.can('supervisor') ? card('AI brief', brief && !brief.err ? `<p>${esc(brief.data.brief)}</p><p><b>Suggested approach:</b> ${esc(brief.data.suggested_approach)}</p><span class="hint">AI suggestions can be wrong. Check them before you act.</span>` : '<p class="muted">Loading…</p>') : ''}`;
}
ACT.openCust = el => {
  CU.drawer = el.dataset.id; App.showDrawer(custDrawer(CU.drawer));
  if (App.can('supervisor')) load('ai:brief:' + CU.drawer, () => api('/ai/customers/' + encodeURIComponent(CU.drawer) + '/brief'), { ttl: 120000 }).then(() => { if (CU.drawer === el.dataset.id && $('#overlay .drawer')) App.showDrawer(custDrawer(CU.drawer)); });
};
ACT.openCall = el => { App.closeOverlay(); App.go('call-' + el.dataset.id); };
const custModal = c => `<h2 style="font-size:17px">${c ? 'Edit ' + esc(c.name) : 'New customer'}</h2><div class="form-grid">
  <div class="field full"><label for="cu-name">Name</label><input id="cu-name" type="text" value="${esc(c ? c.name : '')}"></div>
  <div class="field"><label for="cu-phone">Phone</label><input id="cu-phone" type="tel" placeholder="01711000101" value="${esc(c && /\d/.test(c.phone) ? c.phone : '')}"><span class="hint">The agent identifies callers by this number, so it must be unique.</span></div>
  <div class="field"><label for="cu-email">Email</label><input id="cu-email" type="email" value="${esc(c && c.email && c.email !== '—' ? c.email : '')}"></div>
  <div class="field"><label for="cu-tier">Tier</label><select id="cu-tier">${selOpts(['Standard', 'Premium'], (c && c.tier) || 'Standard')}</select></div></div>
  <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="custSave" data-id="${c ? esc(c.id) : ''}">Save customer</button></div>`;
Object.assign(ACT, {
  custNew: () => App.showModal(custModal(null)),
  custEdit: el => App.showModal(custModal(((App.ready('customers') || {}).data || []).find(c => c.id === el.dataset.id))),
  custSave: async el => {
    const id = el.dataset.id, body = { name: val('cu-name'), phone: val('cu-phone'), email: val('cu-email') || null, tier: val('cu-tier') };
    if (await crmDo(() => id ? api('/crm/customers/' + encodeURIComponent(id), { method: 'PUT', body }) : api('/crm/customers', { method: 'POST', body }), 'Customer saved')) { App.closeOverlay(); reload('customers', 'crm:customers'); }
  }
});

/* ---------- CRM lists ---------- */
const crmCust = () => load('crm:customers', () => api('/crm/customers'), { ttl: 30000 });
const custSelect = (id, cur) => { const l = (App.ready('crm:customers') || {}).data || []; return `<select id="${id}">${selOpts(l.map(c => [c.id, c.name + ' · ' + c.phone]), cur || (l[0] || {}).id)}</select>`; };
const CASE_STATUSES = ['New', 'Open', 'Escalated', 'Callback', 'Closed'], ORDER_STATUSES = ['Processing', 'Shipped', 'Delivered', 'Cancelled'];
const orderBadge = s => badge(s, { Delivered: 'good', Shipped: 'info', Processing: '', Cancelled: 'crit' }[s]);
const caseBadge = s => badge(s, { Closed: 'good', Escalated: 'crit', Callback: 'warn', Open: 'info', New: 'accent' }[s]);

PAGES['crm-orders'] = {
  min: 'supervisor', keys: ['crm:orders', 'crm:customers'], load() { crmCust(); load('crm:orders', () => api('/crm/orders'), { ttl: 5000 }); },
  view: () => pageHead(t('crm-orders'), 'Orders the agent can tell a verified caller about. The status and delivery estimate here are exactly what it reads out.', '<button class="btn primary" data-act="orderNew">New order</button>') +
    gate('supervisor', () => shown('crm:orders', list => `<div class="card"><div class="table-wrap"><table><thead><tr><th>Order</th><th>Customer</th><th>Status</th><th>Delivery estimate</th><th></th></tr></thead><tbody>${App.page('orders', list).rows.map(o => `<tr><td class="mono">${esc(o.ref)}</td><td>${esc(o.customer_name)}<div class="mono muted">${esc(o.customer_id)}</div></td><td>${orderBadge(o.status)}</td><td>${esc(o.eta || '—')}</td><td class="r"><button class="btn sm" data-act="orderEdit" data-ref="${esc(o.ref)}">Edit</button></td></tr>`).join('') || '<tr><td colspan="5"><div class="empty">No orders yet.</div></td></tr>'}${App.page('orders', list).row(5)}</tbody></table></div></div>`))
};
const orderModal = o => `<h2 style="font-size:17px">${o ? 'Edit order ' + esc(o.ref) : 'New order'}</h2><div class="form-grid">
  <div class="field"><label for="o-ref">Order number</label><input id="o-ref" type="text" value="${esc(o ? o.ref : '')}" ${o ? 'disabled' : ''}></div>
  <div class="field"><label for="o-cust">Customer</label>${custSelect('o-cust', o && o.customer_id)}</div>
  <div class="field"><label for="o-status">Status</label><select id="o-status">${selOpts(ORDER_STATUSES, o ? o.status : 'Processing')}</select></div>
  <div class="field"><label for="o-eta">Delivery estimate</label><input id="o-eta" type="text" placeholder="Arrives tomorrow by 13:00" value="${esc(o ? o.eta : '')}"></div></div>
  <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="orderSave" data-ref="${o ? esc(o.ref) : ''}">Save order</button></div>`;
Object.assign(ACT, {
  orderNew: () => { if (!((App.ready('crm:customers') || {}).data || []).length) { toast('Add a customer first'); return; } App.showModal(orderModal(null)); },
  orderEdit: el => App.showModal(orderModal(((App.ready('crm:orders') || {}).data || []).find(o => o.ref === el.dataset.ref))),
  orderSave: async el => {
    const ref = el.dataset.ref, body = { customer_id: val('o-cust'), status: val('o-status'), eta: val('o-eta') };
    if (!ref && !val('o-ref').trim()) { toast('Enter an order number'); return; }
    if (await crmDo(() => ref ? api('/crm/orders/' + encodeURIComponent(ref), { method: 'PUT', body }) : api('/crm/orders', { method: 'POST', body: { ...body, ref: val('o-ref').trim() } }), 'Order saved')) { App.closeOverlay(); reload('crm:orders'); }
  }
});

const CS = state.caseFilter = { v: 'all' };
PAGES['crm-cases'] = {
  min: 'supervisor', keys: ['crm:cases', 'crm:customers'], load() { crmCust(); load('crm:cases', () => api('/crm/cases'), { ttl: 5000 }); },
  view: () => pageHead(t('crm-cases'), 'Support requests: the ones the agent opens during calls and the ones your team adds. Closed cases are no longer read out as open.', '<button class="btn primary" data-act="caseNew">New case</button>') +
    gate('supervisor', () => shown('crm:cases', list => `<div class="card"><div class="card-body"><div class="btn-row" role="group" aria-label="Filter by status">${['all', ...CASE_STATUSES].map(s => `<button class="chip" data-act="caseFilter" data-s="${s}" aria-pressed="${CS.v === s}">${s === 'all' ? 'All' : s}</button>`).join('')}</div></div>
      <div class="table-wrap"><table><thead><tr><th>Case</th><th>Customer</th><th>Subject</th><th>Status</th><th>Opened</th><th></th></tr></thead><tbody>${App.page('cases', list.filter(k => CS.v === 'all' || k.status === CS.v)).rows.map(k => `<tr class="clickable" data-act="caseOpen" data-id="${esc(k.id)}" tabindex="0"><td class="mono">${esc(k.number)}</td><td>${esc(k.customer_name)}</td><td>${tx(k.subject)}${k.call_id ? ' ' + badge('from a call', 'accent') : ''}</td><td>${caseBadge(k.status)}</td><td class="num">${when(k.created_at)}</td><td class="r"><button class="btn sm" data-act="caseOpen" data-id="${esc(k.id)}">Open</button></td></tr>`).join('') || '<tr><td colspan="6"><div class="empty">No cases.</div></td></tr>'}${App.page('cases', list.filter(k => CS.v === 'all' || k.status === CS.v)).row(6)}</tbody></table></div></div>`))
};
const caseModal = k => `<h2 style="font-size:17px">Case ${esc(k.number)}</h2><dl class="kv"><dt>Customer</dt><dd>${esc(k.customer_name)}</dd><dt>Subject</dt><dd>${tx(k.subject)}</dd><dt>Details</dt><dd>${tx(k.description || '—')}</dd></dl>
  <div class="field"><label for="c-status">Status</label><div class="btn-row"><select id="c-status">${selOpts(CASE_STATUSES, k.status)}</select><button class="btn" data-act="caseStatus" data-id="${esc(k.id)}">Update status</button></div></div>
  <div class="field"><span class="label">Notes</span>${k.notes.length ? `<div class="list" style="max-height:180px;overflow:auto">${k.notes.map(n => `<div class="list-item"><div style="flex:1">${tx(n.note)}<div class="small muted">${n.call_id && n.call_id.startsWith('staff:') ? 'Added by staff' : 'From a call'} · ${when(n.at)}</div></div></div>`).join('')}</div>` : '<span class="muted">No notes yet.</span>'}</div>
  <div class="field"><label for="c-note">Add a note</label><textarea id="c-note" placeholder="What was done or agreed?"></textarea></div>
  <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Close</button><button class="btn primary" data-act="caseNote" data-id="${esc(k.id)}">Add note</button></div>`;
const newCaseModal = () => `<h2 style="font-size:17px">New case</h2><div class="form-grid"><div class="field full"><label for="n-cust">Customer</label>${custSelect('n-cust')}</div>
  <div class="field full"><label for="n-subj">Subject</label><input id="n-subj" type="text"></div><div class="field full"><label for="n-desc">Details</label><textarea id="n-desc"></textarea></div></div>
  <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="caseCreate">Create case</button></div>`;
const reopenCase = async id => { try { App.showModal(caseModal(await api('/crm/cases/' + encodeURIComponent(id)))); } catch (e) { toast(App.errText(e, 'open cases')); } };
Object.assign(ACT, {
  caseFilter: el => { CS.v = el.dataset.s; App.pgReset('cases'); App.render(); },
  caseOpen: el => reopenCase(el.dataset.id),
  caseNew: () => { if (!((App.ready('crm:customers') || {}).data || []).length) { toast('Add a customer first'); return; } App.showModal(newCaseModal()); },
  caseCreate: async () => { if (!val('n-subj').trim()) { toast('Enter a subject'); return; } if (await crmDo(() => api('/crm/cases', { method: 'POST', body: { customer_id: val('n-cust'), subject: val('n-subj'), description: val('n-desc') } }), 'Case created')) { App.closeOverlay(); reload('crm:cases'); } },
  caseStatus: async el => { if (await crmDo(() => api(`/crm/cases/${encodeURIComponent(el.dataset.id)}/status`, { method: 'PUT', body: { status: val('c-status') } }), 'Status updated')) { delete C['crm:cases']; await reopenCase(el.dataset.id); App.load('crm:cases', () => api('/crm/cases'), { force: true }); } },
  caseNote: async el => { if (!val('c-note').trim()) { toast('Write a note first'); return; } if (await crmDo(() => api(`/crm/cases/${encodeURIComponent(el.dataset.id)}/notes`, { method: 'POST', body: { note: val('c-note') } }), 'Note added')) await reopenCase(el.dataset.id); }
});

PAGES['crm-appointments'] = {
  min: 'supervisor', keys: ['crm:slots', 'crm:appts'], load() { load('crm:slots', () => api('/crm/slots'), { ttl: 5000 }); load('crm:appts', () => api('/crm/appointments'), { ttl: 5000 }); },
  view: () => pageHead(t('crm-appointments'), 'Bookable times the agent offers, and the appointments it has booked. A booked time cannot be deleted until its appointment is cancelled.', '<button class="btn primary" data-act="slotsNew">Add slots</button>') +
    gate('supervisor', () => shown('crm:slots', slots => shown('crm:appts', appts => `<div class="grid g-main" style="align-items:start"><div class="card"><div class="card-head"><h2>Times</h2></div><div class="table-wrap"><table><thead><tr><th>Start</th><th>Service</th><th>Status</th><th></th></tr></thead><tbody>${App.page('slots', slots, 10).rows.map(s => `<tr><td class="num">${when(s.start)}</td><td>${esc(s.service)}</td><td>${s.appointment_id ? badge('Booked · ' + (s.customer_name || ''), 'info') : badge('Free', 'good')}</td><td class="r">${s.appointment_id ? '' : `<button class="btn sm" data-act="slotDel" data-id="${esc(s.id)}">Delete</button>`}</td></tr>`).join('') || '<tr><td colspan="4"><div class="empty">No slots. Add some so the agent can book.</div></td></tr>'}${App.page('slots', slots, 10).row(4)}</tbody></table></div></div>
      <div class="card"><div class="card-head"><h2>Appointments</h2></div><div class="table-wrap"><table><thead><tr><th>When</th><th>Customer</th><th>Status</th><th></th></tr></thead><tbody>${App.page('appts', appts, 10).rows.map(a => `<tr><td class="num">${when(a.start)}<div class="small muted">${esc(a.service)}</div></td><td>${esc(a.customer_name)}</td><td>${badge(a.status, a.status === 'booked' ? 'good' : '')}</td><td class="r">${a.status === 'booked' ? `<button class="btn sm" data-act="apptCancel" data-id="${esc(a.id)}">Cancel</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="4"><div class="empty">No appointments yet.</div></td></tr>'}${App.page('appts', appts, 10).row(4)}</tbody></table></div></div></div>`)))
};
Object.assign(ACT, {
  slotsNew: () => App.showModal(`<h2 style="font-size:17px">Add slots</h2><div class="form-grid"><div class="field"><label for="sl-service">Service</label><input id="sl-service" type="text" value="consultation"></div>
    <div class="field"><label for="sl-start">First start</label><input id="sl-start" type="datetime-local"></div><div class="field"><label for="sl-min">Minutes each</label><input id="sl-min" type="text" value="30"></div>
    <div class="field"><label for="sl-count">How many, back to back</label><input id="sl-count" type="text" value="4"></div></div>
    <div class="btn-row" style="justify-content:flex-end"><button class="btn" data-act="closeOverlay">Cancel</button><button class="btn primary" data-act="slotsSave">Add slots</button></div>`),
  slotsSave: async () => { if (!val('sl-start')) { toast('Pick the first start time'); return; } if (await crmDo(() => api('/crm/slots', { method: 'POST', body: { service: val('sl-service'), start: val('sl-start'), minutes: +val('sl-min') || 30, count: +val('sl-count') || 1 } }), 'Slots added')) { App.closeOverlay(); reload('crm:slots'); } },
  slotDel: async el => { if (await crmDo(() => api('/crm/slots/' + encodeURIComponent(el.dataset.id), { method: 'DELETE' }), 'Slot deleted')) reload('crm:slots'); },
  apptCancel: async el => { if (await crmDo(() => api('/crm/appointments/' + encodeURIComponent(el.dataset.id) + '/cancel', { method: 'POST' }), 'Appointment cancelled; the time is free again')) reload('crm:slots', 'crm:appts'); }
});

/* ---------- Knowledge base ---------- */
const KF = state.kbF = { q: '', lang: 'all', status: 'all' };
const kbRows = list => {
  const q = KF.q.trim().toLowerCase(), rows = list.filter(k => (KF.lang === 'all' || k.lang === KF.lang) && (KF.status === 'all' || k.status === KF.status) && (!q || (k.title + k.id).toLowerCase().includes(q)));
  const pg = App.page('kb', rows, 15);
  return rows.length ? pg.rows.map(k => `<tr><td class="mono">${esc(k.id)}</td><td>${tx(k.title)}</td><td>${badge(k.lang, 'accent')}</td><td>${badge(k.status, { Published: 'good', 'In review': 'info', Draft: '', Expired: 'crit' }[k.status])}</td><td>${esc(k.owner || '—')}</td><td class="r">${App.can('qa') ? `<button class="btn sm" data-act="kbEdit" data-id="${esc(k.id)}">Edit</button>` : ''}</td></tr>`).join('') + pg.row(6) : `<tr><td colspan="6"><div class="empty">${list.length ? 'No articles match these filters.' : 'No articles yet. The agent answers policy questions only from published articles.'}</div></td></tr>`;
};
PAGES['knowledge-base'] = {
  min: 'viewer', keys: ['kb', 'kb:gaps'], load() { load('kb', () => api('/kb'), { ttl: 5000 }); if (App.can('qa')) load('kb:gaps', () => api('/ai/kb/gaps'), { ttl: 60000 }); },
  view: () => pageHead(t('knowledge-base'), 'Approved answers the agent may use. Only Published, unexpired articles are used, and every answer logs the passage it came from.', App.can('qa') ? '<button class="btn primary" data-act="kbNew">New article</button>' : '') +
    gate('viewer', () => shown('kb', list => {
      const gaps = App.ready('kb:gaps');
      return `<div class="grid g-main"><div class="card"><div class="card-body"><div class="toolbar">
        <div class="field"><label for="kb-q">Search</label><input id="kb-q" type="search" placeholder="Title or ID" value="${esc(KF.q)}" data-inp="kbQ"></div>
        <div class="field"><label for="kb-l">Language</label><select id="kb-l" data-inp="kbLang">${selOpts([['all', 'All'], 'bn', 'en', 'bn + en'], KF.lang)}</select></div>
        <div class="field"><label for="kb-s">Status</label><select id="kb-s" data-inp="kbStatus">${selOpts([['all', 'All'], 'Published', 'In review', 'Draft', 'Expired'], KF.status)}</select></div></div></div>
        <div class="table-wrap"><table><thead><tr><th>ID</th><th>Title</th><th>Language</th><th>Status</th><th>Owner</th><th></th></tr></thead><tbody id="kb-body">${kbRows(list)}</tbody></table></div></div>
        ${App.can('qa') ? card('Questions the agent could not answer', gaps && !gaps.err ? (gaps.data.length ? `<div class="list" style="margin:-14px -16px -16px">${gaps.data.map(g => `<div class="list-item"><div style="flex:1;min-width:0">${tx(g.question)}<div class="small muted">${g.calls} call${g.calls === 1 ? '' : 's'}</div></div><button class="btn sm" data-act="kbFromQ" data-q="${esc(g.question)}">Create article</button></div>`).join('')}</div>` : '<p class="muted">None this week.</p>') : '<p class="muted">Loading…</p>') : ''}</div>`;
    }))
};
const repaintKb = () => { App.pgReset('kb'); const c = App.ready('kb'); if (c && !c.err && $('#kb-body')) $('#kb-body').innerHTML = kbRows(c.data); };
Object.assign(INP, { kbQ: e => { KF.q = e.value; repaintKb(); }, kbLang: e => { KF.lang = e.value; repaintKb(); }, kbStatus: e => { KF.status = e.value; repaintKb(); } });
const kbModal = k => `<h2 style="font-size:17px">${k.id ? 'Edit ' + esc(k.id) : 'New article'}</h2><div class="form-grid">
  <div class="field full"><label for="kb-title">Title</label><input id="kb-title" type="text" value="${esc(k.title || '')}"></div>
  <div class="field"><label for="kb-lang">Language</label><select id="kb-lang">${selOpts(['bn + en', 'bn', 'en'], k.lang || 'bn + en')}</select></div>
  <div class="field"><label for="kb-status">Status</label><select id="kb-status">${selOpts(['Draft', 'In review', 'Published', 'Expired'], k.status || 'Draft')}</select></div>
  <div class="field"><label for="kb-owner">Owner</label><input id="kb-owner" type="text" value="${esc(k.owner || (App.state.me ? App.state.me.name : ''))}"></div>
  <div class="field"><label for="kb-valid">Valid until</label><input id="kb-valid" type="date" value="${esc(k.valid_to || '')}"></div>
  <div class="field full"><label for="kb-sp-bn">Spoken answer in Bangla</label><textarea id="kb-sp-bn" class="bn">${esc(k.spoken_bn || '')}</textarea><span class="hint">One to three short sentences, written to be heard.</span></div>
  <div class="field full"><label for="kb-sp-en">Spoken answer in English</label><textarea id="kb-sp-en">${esc(k.spoken_en || '')}</textarea></div>
  <div class="field full"><label for="kb-body-t">Full text for retrieval</label><textarea id="kb-body-t">${esc(k.body || '')}</textarea></div></div>
  <div class="btn-row" style="justify-content:space-between"><button class="btn" data-act="kbAiDraft" data-id="${esc(k.id || '')}">${App.icon('spark', 14)} Draft spoken answers with AI</button><span><button class="btn" data-act="closeOverlay">Cancel</button> <button class="btn primary" data-act="kbSave" data-id="${esc(k.id || '')}">Save article</button></span></div>`;
Object.assign(ACT, {
  kbNew: () => App.showModal(kbModal({})),
  kbFromQ: el => App.showModal(kbModal({ title: el.dataset.q, body: '' })),
  kbEdit: el => App.showModal(kbModal(((App.ready('kb') || {}).data || []).find(k => k.id === el.dataset.id) || {})),
  kbSave: async el => {
    const title = val('kb-title').trim(); if (!title) { toast('Add a title first'); return; }
    const id = el.dataset.id, body = { title, lang: val('kb-lang'), status: val('kb-status'), owner: val('kb-owner'), valid_to: val('kb-valid') || null, spoken_bn: val('kb-sp-bn'), spoken_en: val('kb-sp-en'), body: val('kb-body-t') };
    try { await api(id ? '/kb/' + encodeURIComponent(id) : '/kb', { method: id ? 'PUT' : 'POST', body }); } catch (e) { toast(App.errText(e, 'edit articles')); return; }
    App.closeOverlay(); toast('Article saved'); reload('kb', 'kb:gaps');
  },
  kbAiDraft: async el => {
    const body = val('kb-body-t'); if (!body.trim()) { toast('Write the full text first; the draft is made from it'); return; }
    try {
      const out = {};
      for (const lang of ['en', 'bn']) { const r = await api('/ai/kb/draft', { method: 'POST', body: { article_id: el.dataset.id || null, body, lang } }); if (r.error) { toast(r.error); return; } out[lang] = r; }
      if (!val('kb-sp-en')) $('#kb-sp-en').value = out.en.draft; if (!val('kb-sp-bn')) $('#kb-sp-bn').value = out.bn.draft;
      toast('Draft added. Edit it before you save.' + (out.bn.needs_native_review ? ' Bangla needs a native writer to check.' : ''));
    } catch (e) { toast(App.errText(e, 'use AI drafts')); }
  }
});
})();
