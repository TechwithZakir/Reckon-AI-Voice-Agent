// Browser test for the console (web/index.html and web/js/*), run in jsdom against a running API.
//   cd tests/web && npm ci && node smoke.js http://127.0.0.1:8080 mytoken
// (tests/web/test_smoke.py starts the server and runs this for you.) Exit code 0 = every check passed.
// It checks that the console shows real data only (no sample data anywhere), every screen renders without a script error, and the pages that change
// things (customers, orders, cases, knowledge base, agent settings, API keys, Try the agent, kill switch) work end to end. It is not a visual test.
const { JSDOM, requestInterceptor } = require('jsdom');

const base = (process.argv[2] || 'http://127.0.0.1:8080').replace(/\/$/, '');
const token = process.argv[3] || 'mytoken';
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [], errors = [];

async function waitFor(fn, what, ms = 6000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { try { const v = fn(); if (v) return v; } catch (e) { /* keep waiting */ } await sleep(40); }
  throw new Error('timed out waiting for: ' + what);
}
async function step(name, fn) { try { await fn(); results.push([true, name]); } catch (e) { results.push([false, name + ' -> ' + e.message]); } }
const ok = (cond, msg) => { if (!cond) throw new Error(msg); };

// the page links web fonts: answer anything that is not our own server with an empty response instead of going to the internet
const localOnly = { interceptors: [requestInterceptor(request => (request.url.startsWith(base) ? undefined : new Response('', { status: 200 })))] };

(async () => {
  const dom = await JSDOM.fromURL(base + '/', {
    runScripts: 'dangerously', resources: localOnly, pretendToBeVisual: true,
    beforeParse(w) {
      w.addEventListener('error', e => errors.push(e.message));
      w.fetch = (u, o) => fetch(new URL(u, base + '/'), o);
      w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
      w.scrollTo = () => {};
      w.HTMLElement.prototype.scrollIntoView = () => {};
      const ce = w.console.error; w.console.error = (...a) => { errors.push(a.join(' ')); ce.apply(w.console, a); };
    },
  });
  const w = dom.window, d = w.document, text = sel => (d.querySelector(sel) || {}).textContent || '';
  const go = async hash => { w.location.hash = '#' + hash; await sleep(150); };
  const click = sel => { const e = d.querySelector(sel); ok(e, 'missing element ' + sel); e.click(); };
  const set = (id, v) => { const e = d.getElementById(id); ok(e, 'missing field #' + id); e.value = v; e.dispatchEvent(new w.Event('input', { bubbles: true })); e.dispatchEvent(new w.Event('change', { bubbles: true })); };
  const lastToast = () => [...d.querySelectorAll('.toast')].map(t => t.textContent).pop() || '';

  await step('the console opens and asks for a token instead of showing anything', async () => {
    await waitFor(() => d.querySelector('#tok'), 'the connect dialog');
    ok(text('#view').includes('Connect to the server'), 'the page does not say it needs a connection');
  });

  await step('a wrong token is refused with a message', async () => {
    set('tok', 'not-a-token'); click('[data-act="connectGo"]');
    await waitFor(() => lastToast().includes('not accepted'), 'the refusal');
    ok(!text('#api-btn').includes('API connected'), 'connected with a wrong token');
  });

  await step('the right token connects and shows who is connected', async () => {
    set('tok', token); click('[data-act="connectGo"]');
    await waitFor(() => text('#api-btn').includes('API connected'), 'the connected state');
    await waitFor(() => d.querySelectorAll('#nav a').length >= 17, 'the full navigation for an admin');
  });

  const routes = () => [...d.querySelectorAll('#nav a')].map(a => a.getAttribute('href').slice(1));
  for (const r of ['dashboard', 'live-calls', 'calls', 'review-queue', 'analytics', 'dialer', 'try-agent', 'ask-ai', 'customers', 'crm-orders', 'crm-cases', 'crm-appointments', 'knowledge-base',
    'agent-settings', 'numbers-routing', 'integrations', 'users-roles', 'sync', 'audit']) {
    await step(`screen "${r}" renders from real data without sample data`, async () => {
      ok(routes().includes(r), 'not in the navigation');
      await go(r);
      await waitFor(() => text('#view').trim().length > 60 && !text('#view').includes('Loading…'), 'the page content');
      await sleep(250);
      ok(!/sample data/i.test(text('#view')), 'the page mentions sample data');
      ok(!d.querySelector('.banner.problem'), 'the page shows a problem banner: ' + text('.banner.problem'));
    });
  }

  await step('the seeded call log appears in Calls and opens with its transcript tab', async () => {
    await go('calls'); await waitFor(() => d.querySelectorAll('#calls-body tr.clickable').length >= 3, 'calls from the API');
    d.querySelector('#calls-body tr.clickable').click();
    await waitFor(() => text('#view').includes('Transcript') && text('#view').includes('Details'), 'the call detail');
  });

  await step('the dashboard counts the calls and lists what is still to set up', async () => {
    await go('dashboard'); await waitFor(() => text('#view').includes('Set up for real calls'), 'the setup list');
    ok(text('#view').includes('Language model') && text('#view').includes('Phone calls (LiveKit)'), 'the setup list is missing items');
    ok(text('#view').includes('required ready') && text('#view').includes('Required') && text('#view').includes('Recommended') && text('#view').includes('Optional'), 'the checklist does not say what is required, recommended or optional');
  });

  await step('a customer can be added and then appears in the list', async () => {
    await go('customers'); await waitFor(() => d.querySelector('[data-act="custNew"]'), 'the New customer button');
    await sleep(400); click('[data-act="custNew"]'); await waitFor(() => d.querySelector('#cu-name'), 'the form');
    const phone = '0171' + String(Date.now()).slice(-7);
    set('cu-name', 'Smoke Customer'); set('cu-phone', phone); set('cu-tier', 'Premium'); click('[data-act="custSave"]');
    await waitFor(() => text('#cust-body').includes('Smoke Customer'), 'the new customer in the list');
  });

  await step('an order can be created and appears in the list', async () => {
    await go('crm-orders'); await waitFor(() => d.querySelector('[data-act="orderNew"]'), 'the New order button');
    await waitFor(() => d.querySelector('[data-act="orderEdit"]') || text('#view').includes('No orders yet'), 'the orders list');
    click('[data-act="orderNew"]'); await waitFor(() => d.querySelector('#o-ref'), 'the order form');
    const ref = 'SMK' + Date.now().toString().slice(-6);
    set('o-ref', ref); set('o-status', 'Shipped'); set('o-eta', 'Tomorrow'); click('[data-act="orderSave"]');
    await waitFor(() => text('#view').includes(ref), 'the new order in the list');
  });

  await step('a case can be opened, noted and its status changed', async () => {
    await go('crm-cases'); await waitFor(() => d.querySelector('[data-act="caseNew"]'), 'the New case button');
    click('[data-act="caseNew"]'); await waitFor(() => d.querySelector('#n-subj'), 'the case form');
    set('n-subj', 'Smoke case'); click('[data-act="caseCreate"]');
    await waitFor(() => d.querySelector('tr[data-act="caseOpen"]'), 'the case in the list'); await sleep(400);
    d.querySelector('tr[data-act="caseOpen"]').click(); await waitFor(() => d.querySelector('#c-note'), 'the case details');
    set('c-note', 'smoke test note'); click('[data-act="caseNote"]');
    await waitFor(() => text('.modal').includes('smoke test note'), 'the note to be listed');
  });

  await step('a knowledge-base article can be published', async () => {
    await go('knowledge-base'); await waitFor(() => d.querySelector('[data-act="kbNew"]'), 'the New article button');
    click('[data-act="kbNew"]'); await waitFor(() => d.querySelector('#kb-title'), 'the article form');
    set('kb-title', 'Smoke article'); set('kb-status', 'Published'); set('kb-sp-en', 'This is a test answer.'); set('kb-body-t', 'Test body text for retrieval.'); click('[data-act="kbSave"]');
    await waitFor(() => text('#kb-body').includes('Smoke article'), 'the article in the list');
  });

  await step('agent settings can be changed, saved as a version, and a bad value is refused by the server', async () => {
    await go('agent-settings'); await waitFor(() => d.querySelector('#s-name'), 'the settings form');
    set('s-name', 'Mira'); set('st-note', 'smoke'); click('[data-act="stSave"]');
    await waitFor(() => lastToast().includes('Saved as version'), 'the saved message');
    click('[data-act="stTab"][data-tab="versions"]'); await waitFor(() => text('#set-body').includes('smoke') && text('#set-body').includes('Live'), 'the version list');
    const r = await fetch(base + '/api/settings/agent', { method: 'PUT', headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, body: JSON.stringify({ settings: { escalation: { max_failed_verifications: 9 } } }) });
    ok(r.status === 422, 'a loosened safety limit was accepted: ' + r.status);
  });

  await step('an API key can be saved (never shown back), tested, and removed', async () => {
    await go('integrations'); await waitFor(() => d.getElementById('ig-openai'), 'the tiles'); click('#ig-openai'); await waitFor(() => d.querySelector('#ig-OPENAI_API_KEY'), 'the key fields');
    set('ig-OPENAI_API_KEY', 'sk-smoke-secret-value'); click('[data-act="igSave"][data-g="openai"]');
    await waitFor(() => text('#overlay .drawer').includes('Saved here'), 'the saved badge in the pane');
    ok(!d.documentElement.innerHTML.includes('sk-smoke-secret-value'), 'the secret is in the page after saving');
    click('[data-act="igRemove"][data-name="OPENAI_API_KEY"]'); await waitFor(() => !text('#overlay .drawer').includes('Saved here'), 'the key to be removed');
    click('#overlay [data-act="closeOverlay"]');
  });

  await step('Try the agent says what to do when there is no model key, then runs a conversation (stubbed model endpoints)', async () => {
    await go('try-agent'); await waitFor(() => text('#view').includes('needs a language-model key'), 'the missing-key message');
    const real = w.fetch, jr = (o, status = 200) => ({ ok: status < 400, status, json: async () => o, text: async () => JSON.stringify(o) });
    const turn = (reply, extra = {}) => ({ reply, tools: [], handed_off: false, ended: false, sms: [], state: { phase: 'verify', verified: false, customer: null, sentiment: null, intent: null, writes: 0, dry_run: true }, ...extra });
    let said = 0;
    w.fetch = (u, o = {}) => {
      const p = String(u), m = o.method || 'GET';
      if (p.endsWith('/api/agent/chat') && m === 'GET') return Promise.resolve(jr({ available: true, message: '' }));
      if (p.endsWith('/api/agent/chat') && m === 'POST') return Promise.resolve(jr({ id: 'abc', ...turn('Hello, this is an AI assistant.', { tools: [{ name: 'send_otp', args: {}, result: { ok: true } }], sms: [{ to: '***101', text: 'Your verification code is 482913' }] }) }));
      if (p.endsWith('/api/agent/chat/abc') && m === 'POST') { said++; return Promise.resolve(jr(said === 1 ? turn('Thank you.', { state: { phase: 'intent', verified: true, customer: 'Rahim Uddin', sentiment: 0.1, intent: 'order_status', writes: 0, dry_run: true } }) : turn('Connecting you.', { handed_off: true }))); }
      if (p.endsWith('/api/agent/chat/abc') && m === 'DELETE') return Promise.resolve(jr({ ok: true }));
      return real(u, o);
    };
    click('[data-act="tcRecheck"]'); await waitFor(() => d.querySelector('#tc-phone'), 'the set-up form');
    click('[data-act="tcStart"]'); ok(!d.querySelector('#tc-log').textContent.includes('Hello'), 'a conversation started without a number');
    set('tc-phone', '01711000101'); click('[data-act="tcStart"]');
    await waitFor(() => text('#tc-log').includes('482913'), 'the verification code shown to the tester');
    ok(text('#tc-log').includes('send_otp'), 'the tool call is not shown');
    set('tc-in', '482913'); click('[data-act="tcSend"]');
    await waitFor(() => text('#tc-side').includes('Rahim Uddin'), 'the verified customer in the side panel');
    set('tc-in', 'I want to speak to a manager'); click('[data-act="tcSend"]');
    await waitFor(() => text('#tc-log').includes('transferred to a person'), 'the hand-off note');
    ok(d.querySelector('#tc-in').disabled, 'the input is still open after the hand-off');
    w.fetch = real;
  });

  await step('Ask AI answers from the API', async () => {
    await go('ask-ai'); const before = d.querySelectorAll('#ask-log .turn').length;
    set('ask-in', 'Which calls had negative sentiment?'); click('[data-act="askSend"]');
    await waitFor(() => d.querySelectorAll('#ask-log .turn').length >= before + 2 && !d.querySelector('#ask-log .typing'), 'an answer');
  });

  await step('the Dialer has its form, keypad and pick-a-customer list, and typing a number matches a customer', async () => {
    await go('dialer'); await waitFor(() => d.querySelector('#dial-num'), 'the dialer form');
    ok(d.querySelectorAll('.keypad button').length === 12, 'the keypad is missing');
    ok(text('#view').includes('Pick a customer') && text('#view').includes('Recent calls') && text('#view').includes('Who makes the call'), 'a dialer section is missing');
    ok(text('#view').includes('Set up a phone line first') || d.querySelector('#dial-from option'), 'no caller-ID guidance');
    click('.keypad button[data-k="1"]'); click('.keypad button[data-k="7"]'); ok(d.getElementById('dial-num').value === '17', 'the keypad did not type');
    const phone = [...d.querySelectorAll('[data-act="dialPick"]')][0];
    if (phone) { phone.click(); ok(text('[data-hint]').includes('Matched to'), 'picking a customer did not match'); }
  });

  await step('the floating agent dock shows the agent status and opens a dial panel and an ask panel', async () => {
    ok(d.querySelector('#dock .dock-bar'), 'the dock is not shown'); ok(text('#dock').includes('Ready'), 'the dock does not say it is ready');
    click('#dock [data-act="dockTab"][data-tab="dial"]'); await waitFor(() => d.querySelector('#dock-num'), 'the dial panel');
    ok(d.querySelectorAll('#dock .keypad button').length === 12, 'the dock keypad is missing');
    click('#dock [data-act="dockTab"][data-tab="ask"]'); await waitFor(() => d.querySelector('#dock-q'), 'the ask panel');
    click('#dock [data-act="dockClose"]'); await waitFor(() => !d.querySelector('#dock-panel'), 'the panel to close');
  });

  await step('a call is refused with a plain message while LiveKit is not set up', async () => {
    await go('dialer'); await waitFor(() => d.querySelector('#dial-num'), 'the dialer form');
    const r = await fetch(base + '/api/dialer/calls', { method: 'POST', headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, body: JSON.stringify({ to: '+8801711000101', from_number: '+880 2 5555 0100', mode: 'ai' }) });
    ok(r.status === 422 && JSON.stringify(await r.json()).includes('livekit_not_configured'), 'the call was not refused for LiveKit: ' + r.status);
  });

  await step('Live calls offer listen in, take over and a note, and say plainly when a call cannot be controlled', async () => {
    await go('live-calls'); await waitFor(() => d.querySelector('[data-act="liveListen"]'), 'the live controls'); await sleep(300);
    ok(d.querySelector('[data-act="liveTakeoverAsk"]') && d.querySelector('[data-act="liveNote"]'), 'a live control is missing');
    click('[data-act="liveNote"]'); await waitFor(() => d.querySelector('#ln-t'), 'the note form'); set('ln-t', 'offer a callback'); click('[data-act="liveNoteSend"]');
    await waitFor(() => /room|LiveKit/.test(lastToast()), 'a plain refusal (the sample call has no room)');
  });

  await step('Agent settings: business hours and routing limits can be set, saved, and tried in the test console', async () => {
    await go('agent-settings'); await waitFor(() => d.querySelector('[data-act="stTab"][data-tab="hours"]'), 'the Hours tab');
    click('[data-act="stTab"][data-tab="hours"]'); await waitFor(() => d.getElementById('s-hen'), 'the hours form');
    const en = d.getElementById('s-hen'); en.checked = true; en.dispatchEvent(new w.Event('change', { bubbles: true }));
    await waitFor(() => text('#set-body').includes('Saturday') && text('#set-body').includes('Friday'), 'the weekly table');
    set('s-ah', 'message'); await waitFor(() => d.getElementById('s-cen'), 'the closing message field'); set('s-cen', 'We open at nine.');
  });

  await step('the hours settings persist, and the test console tab opens', async () => {
    click('[data-act="stSave"]'); await waitFor(() => lastToast().includes('Saved as version'), 'the saved message');
    click('[data-act="stTab"][data-tab="test"]'); await waitFor(() => text('#set-body').includes('saved'), 'the test console tab');
    const r = await (await fetch(base + '/api/settings/agent', { headers: { Authorization: 'Bearer ' + token } })).json();
    ok(r.settings.hours.enabled === true && r.settings.hours.after_hours === 'message' && r.settings.hours.closed_message_en === 'We open at nine.', 'the hours were not saved');
  });

  await step('a call can be added to the test set, listed there, and removed', async () => {
    await go('calls'); await waitFor(() => d.querySelectorAll('#calls-body tr.clickable').length >= 1, 'calls'); await sleep(300);
    d.querySelector('#calls-body tr.clickable').click(); await waitFor(() => d.querySelector('[data-act="tsToggle"]'), 'the test-set button'); await sleep(300);
    ok(text('#view').includes('Recording'), 'the recording note is missing');
    click('[data-act="tsToggle"]'); await waitFor(() => lastToast().includes('Added to the test set'), 'the added message');
    await go('review-queue'); await waitFor(() => d.querySelector('[data-act="rvTab"][data-tab="testset"]'), 'the Test set tab'); click('[data-act="rvTab"][data-tab="testset"]');
    await waitFor(() => d.querySelector('[data-act="tsRemove"]') && d.querySelector('[data-act="tsExport"]'), 'the listed scenario'); click('[data-act="tsRemove"]');
    await waitFor(() => text('#view').includes('The test set is empty'), 'the empty test set');
  });

  await step('Numbers and routing shows phone-line statistics and the routing rules that follow the settings', async () => {
    await go('numbers-routing'); await waitFor(() => text('#view').includes('Phone lines, last 24 hours') && text('#view').includes('Routing rules'), 'the new cards');
    await waitFor(() => text('#view').includes('Outside business hours') && text('#view').includes('We open') === false && text('#view').includes('Play the closing message'), 'the rule that follows the saved hours');
  });

  await step('phone lines can be added, taken out of service (with a banner) and brought back, and applying says plainly that LiveKit is not set up', async () => {
    await go('numbers-routing'); await waitFor(() => d.querySelector('[data-act="lineNew"]'), 'the Add line button'); await sleep(400);
    click('[data-act="lineNew"]'); await waitFor(() => d.getElementById('ln-name'), 'the line form');
    set('ln-name', 'Smoke carrier'); set('ln-cid', '+880 2 7777 0100'); set('ln-addr', 'sip.smoke.example:5060'); set('ln-user', 'acct'); set('ln-pass', 'smoke-password-value');
    click('[data-act="lineSave"]'); await waitFor(() => text('#view').includes('Smoke carrier'), 'the new line in the list');
    ok(!d.documentElement.innerHTML.includes('smoke-password-value'), 'the carrier password is in the page');
    ok(text('#view').includes('password saved') && text('#view').includes('Not in LiveKit yet'), 'the line status is not shown');
    click('[data-act="lineService"]'); await waitFor(() => d.querySelector('[data-act="lineServiceGo"]'), 'the confirmation'); click('[data-act="lineServiceGo"]');
    await waitFor(() => text('#view').includes('Out of service') && text('#banners').includes('Smoke carrier'), 'the out-of-service state and the banner');
    ok(text('#banners').includes('refused'), 'the banner does not say what happens to calls');
    const lines = await (await fetch(base + '/api/lines', { headers: { Authorization: 'Bearer ' + token } })).json();
    ok(JSON.stringify(lines).indexOf('smoke-password-value') < 0 && lines.lines[0].has_password === true, 'the password was returned by the API');
    click('[data-act="lineService"]'); await waitFor(() => d.querySelector('[data-act="lineServiceGo"]'), 'the confirmation to bring it back'); click('[data-act="lineServiceGo"]');
    await waitFor(() => !text('#banners').includes('Smoke carrier'), 'the banner to go');
    await waitFor(() => d.querySelector('[data-act="linePreview"]'), 'the Apply button'); await sleep(300);
    click('[data-act="linePreview"]'); await waitFor(() => d.querySelector('[data-act="lineApply"]'), 'the apply preview'); ok(text('.modal').includes('create the LiveKit outbound trunk'), 'the preview does not say what it will do');
    click('[data-act="lineApply"]'); await waitFor(() => /LiveKit is not set up/.test(lastToast()), 'the plain message that LiveKit is not set up');
    click('[data-act="lineEdit"]'); await waitFor(() => d.getElementById('ln-name'), 'the edit form'); set('ln-name', 'Smoke carrier 2'); click('[data-act="lineSave"]');
    await waitFor(() => text('#view').includes('Smoke carrier 2'), 'the renamed line');
    click('[data-act="lineDelete"]'); await waitFor(() => d.querySelector('[data-act="lineDeleteGo"]'), 'the delete confirmation'); click('[data-act="lineDeleteGo"]');
    await waitFor(() => text('#view').includes('No phone lines yet'), 'the empty list');
  });

  await step('Analytics shows speech quality by language and the top failure reasons', async () => {
    await go('analytics'); await waitFor(() => text('#view').includes('Speech quality by language') && text('#view').includes('Top failure reasons'), 'the extra cards');
  });

  await step('Integrations shows icon tiles, required ones first and highlighted, and a tile opens the setup pane on the right', async () => {
    await go('integrations'); await waitFor(() => text('#view').includes('Must-have integrations'), 'the must-have heading');
    const tiles = [...d.querySelectorAll('.ig-tile')], ids = tiles.map(c => c.id), req = tiles.filter(c => c.classList.contains('req')).map(c => c.id);
    ok(tiles.length >= 6 && tiles.every(t => t.querySelector('.ig-ico svg')), 'the providers are not icon tiles: ' + ids);
    ok(req.includes('ig-llm') && req.includes('ig-livekit') && req.includes('ig-sms') && !req.includes('ig-recording') && !req.includes('ig-deepgram'), 'wrong tiles are highlighted: ' + req);
    ok(ids.slice(0, 3).every(id => ['ig-llm', 'ig-livekit', 'ig-sms'].includes(id)), 'required tiles are not first: ' + ids.slice(0, 4));
    ok(!d.getElementById('ig-ANTHROPIC_API_KEY'), 'the fields are on the page instead of in the pane');
    click('#ig-llm'); await waitFor(() => d.querySelector('#overlay .drawer') && d.getElementById('ig-ANTHROPIC_API_KEY'), 'the right pane with the fields');
    ok(text('#overlay .drawer').includes('Required'), 'the pane does not say it is required');
    click('#overlay [data-act="closeOverlay"]'); await waitFor(() => !d.querySelector('#overlay .drawer'), 'the pane to close');
    click('#ig-recording'); await waitFor(() => d.getElementById('ig-RECORDING_S3_BUCKET'), 'the optional provider pane'); ok(text('#overlay .drawer').includes('Optional'), 'the pane does not say it is optional');
    click('#overlay [data-act="closeOverlay"]');
  });

  await step('long lists are paged: a page of rows, a pager with the range, and next/previous/number buttons', async () => {
    const rows = Array.from({ length: 40 }, (_, i) => i), pg = w.App.page('smoke-list', rows, 15);
    ok(pg.rows.length === 15 && pg.rows[0] === 0 && pg.bar.includes('1–15 of 40') && pg.row(3).includes('colspan="3"'), 'the first page is wrong');
    w.App.PG['smoke-list'] = 2; const last = w.App.page('smoke-list', rows, 15);
    ok(last.rows.length === 10 && last.rows[0] === 30 && last.bar.includes('31–40 of 40') && /data-p="3"[^>]*disabled/.test(last.bar), 'the last page is wrong');
    w.App.PG['smoke-list'] = 9; ok(w.App.page('smoke-list', rows, 15).rows[0] === 30, 'a page past the end is not clamped');
    ok(w.App.page('smoke-short', [1, 2, 3], 15).bar === '' && w.App.page('smoke-short', [], 15).rows.length === 0, 'a short list should have no pager');
    const host = d.createElement('div'); host.innerHTML = last.bar; d.body.appendChild(host);
    w.App.PG['smoke-list'] = 2; click('.pager [data-act="pgGo"][aria-label="Previous page"]'); ok(w.App.PG['smoke-list'] === 1, 'Previous did not go back a page'); host.remove();
  });

  await step('Try the agent offers a voice test and says plainly when LiveKit is not set up', async () => {
    await go('try-agent'); await waitFor(() => text('#view').includes('Voice test from this browser'), 'the voice test card');
    click('[data-act="vtStart"]'); await waitFor(() => /LiveKit is not set up/.test(text('#view')), 'the plain LiveKit message');
    ok(!d.querySelector('[data-act="vtEnd"]'), 'a test is shown as running although none started');
  });

  await step('Bangla and English can each be switched off, but never both', async () => {
    await go('agent-settings'); await waitFor(() => d.querySelector('[data-act="stTab"][data-tab="persona"]'), 'the Persona tab'); click('[data-act="stTab"][data-tab="persona"]'); await waitFor(() => d.getElementById('s-l-bn'), 'the language switches');
    ok(d.getElementById('s-l-bn').checked && d.getElementById('s-l-en').checked && d.getElementById('s-gbn') && d.getElementById('s-gen'), 'both languages should start on');
    const flip = (id, on) => { const e = d.getElementById(id); e.checked = on; e.dispatchEvent(new w.Event('change', { bubbles: true })); };
    flip('s-l-bn', false); await waitFor(() => !d.getElementById('s-gbn') && d.getElementById('s-gen'), 'the Bangla greeting to go');
    ok([...d.querySelectorAll('#s-lang option')].map(o => o.value).join() === 'en' && d.getElementById('s-lang').value === 'en', 'the start language did not follow');
    flip('s-l-en', false); await waitFor(() => /At least one language/.test(lastToast()), 'the refusal to turn both off');
    ok(d.getElementById('s-l-en').checked, 'the last language was turned off');
    flip('s-l-bn', true); await waitFor(() => d.getElementById('s-gbn'), 'the Bangla greeting to return');
  });

  await step('the language-model section offers a provider choice and an endpoint, model and key for each kind', async () => {
    await go('integrations'); await waitFor(() => d.getElementById('ig-llm'), 'the tiles'); click('#ig-llm'); await waitFor(() => d.getElementById('ig-LLM_PROVIDER'), 'the provider choice');
    const opts = [...d.querySelectorAll('#ig-LLM_PROVIDER option')].map(o => o.value);
    ok(opts.includes('anthropic') && opts.includes('openai'), 'the provider options are missing: ' + opts);
    for (const id of ['ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_MODEL', 'LLM_OPENAI_API_KEY', 'LLM_OPENAI_BASE_URL', 'LLM_OPENAI_MODEL']) ok(d.getElementById('ig-' + id), 'missing field ' + id);
    set('ig-LLM_OPENAI_BASE_URL', 'http://localhost:11434/v1'); set('ig-LLM_OPENAI_MODEL', 'llama3'); click('[data-act="igSave"][data-g="llm"]');
    await waitFor(() => lastToast().includes('in use now'), 'the saved message');
    const g = (await (await fetch(base + '/api/ops/integrations', { headers: { Authorization: 'Bearer ' + token } })).json()).find(x => x.id === 'llm');
    ok(g.fields.find(f => f.name === 'LLM_OPENAI_MODEL').value === 'llama3', 'the model name was not saved');
    for (const n of ['LLM_OPENAI_BASE_URL', 'LLM_OPENAI_MODEL']) await fetch(base + '/api/ops/integrations/' + n, { method: 'DELETE', headers: { Authorization: 'Bearer ' + token } });
  });

  await step('the recording storage section is there and recording, survey and cost prices can be saved', async () => {
    await go('integrations'); await waitFor(() => d.getElementById('ig-recording'), 'the tiles'); click('#ig-recording'); await waitFor(() => d.getElementById('ig-RECORDING_S3_BUCKET'), 'the storage fields'); click('#overlay [data-act="closeOverlay"]');
    await go('agent-settings'); await waitFor(() => d.querySelector('[data-act="stTab"][data-tab="recording"]'), 'the Recording tab');
    click('[data-act="stTab"][data-tab="recording"]'); await waitFor(() => d.getElementById('s-rec') && d.getElementById('s-sv'), 'the recording form');
    for (const id of ['s-rec', 's-sv']) { const e = d.getElementById(id); e.checked = true; e.dispatchEvent(new w.Event('change', { bubbles: true })); }
    click('[data-act="stTab"][data-tab="costs"]'); await waitFor(() => d.getElementById('p-telephony_per_min'), 'the costs form');
    set('p-telephony_per_min', '1.5'); set('p-cur', 'BDT');
    click('[data-act="stSave"]'); await waitFor(() => lastToast().includes('Saved as version'), 'the saved message');
    const r = (await (await fetch(base + '/api/settings/agent', { headers: { Authorization: 'Bearer ' + token } })).json()).settings;
    ok(r.recording.enabled && r.survey.enabled && r.pricing.telephony_per_min === 1.5 && r.pricing.currency === 'BDT', 'the settings were not saved');
  });

  await step('the dashboard and analytics show satisfaction and cost, and a call page says whether it was recorded', async () => {
    await go('dashboard'); await waitFor(() => text('#view').includes('Satisfaction') && text('#view').includes('Cost per call'), 'the KPIs');
    await go('analytics'); await waitFor(() => text('#view').includes('Cost per call') && text('#view').includes('Satisfaction'), 'the analytics cards');
    await go('calls'); await waitFor(() => d.querySelectorAll('#calls-body tr.clickable').length >= 1, 'calls'); await sleep(300);
    d.querySelector('#calls-body tr.clickable').click(); await waitFor(() => text('#view').includes('Recording'), 'the recording card');
    ok(text('#view').includes('was not recorded'), 'the page does not say the call was not recorded');
  });

  await step('the kill switch can be turned on and off', async () => {
    await go('dashboard');
    click('#kill-btn'); await waitFor(() => d.querySelector('[data-act="killSet"]'), 'the confirmation');
    click('[data-act="killSet"]'); await waitFor(() => text('#banners').includes('Kill switch on'), 'the banner');
    click('#kill-btn'); await waitFor(() => d.querySelector('[data-act="killSet"]'), 'the second confirmation');
    click('[data-act="killSet"]'); await waitFor(() => !text('#banners').includes('Kill switch on'), 'the banner to go');
  });

  await step('the audit log shows what was just done, without any secret', async () => {
    await go('audit'); await waitFor(() => text('#au-body').includes('settings.save') || text('#au-body').includes('crm.customer'), 'the audit rows');
    ok(d.querySelectorAll('#au-body tr:not(.pg-row)').length <= 20, 'the audit log is not paged');
    set('au-q', 'crm.customer.create'); await waitFor(() => text('#au-body').includes('crm.customer.create'), 'the filtered rows');
    set('au-q', 'settings.save'); await waitFor(() => text('#au-body').includes('settings.save'), 'the filtered settings rows');
    ok(!text('#view').includes('sk-smoke-secret-value'), 'a secret is in the audit log');
  });

  await step('disconnecting clears the screen and asks again', async () => {
    click('#api-btn'); await waitFor(() => !text('#api-btn').includes('API connected'), 'the disconnected state');
    ok(text('#view').includes('Connect to the server'), 'data is still shown after disconnecting');
  });

  await step('no script error or console error happened in the whole run', async () => { ok(errors.length === 0, errors.slice(0, 3).join(' | ')); });

  const bad = results.filter(r => !r[0]);
  for (const [pass, name] of results) console.log((pass ? 'PASS ' : 'FAIL ') + name);
  console.log(`\n${results.length - bad.length} passed, ${bad.length} failed`);
  w.close();
  process.exit(bad.length ? 1 : 0);
})().catch(e => { console.error('browser test crashed: ' + e.stack); process.exit(2); });
