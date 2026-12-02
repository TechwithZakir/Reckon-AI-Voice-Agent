// Console accounts in jsdom against an API in auth.mode: local, with no account yet:
//   node accounts.js http://127.0.0.1:PORT      (tests/web/test_accounts.py starts the server and runs this)
const { JSDOM, requestInterceptor } = require('jsdom');

const base = (process.argv[2] || '').replace(/\/$/, '');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [], errors = [];
const ok = (c, m) => { if (!c) throw new Error(m); };
async function waitFor(fn, what, ms = 6000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { try { const v = fn(); if (v) return v; } catch (e) { /* keep waiting */ } await sleep(40); }
  throw new Error('timed out waiting for: ' + what);
}
async function step(name, fn) { try { await fn(); results.push([true, name]); } catch (e) { results.push([false, name + ' -> ' + e.message]); } }
const localOnly = { interceptors: [requestInterceptor(r => (r.url.startsWith(base) ? undefined : new Response('', { status: 200 })))] };
const PW = 'correct horse battery';

async function open(storage = {}) {
  const dom = await JSDOM.fromURL(base + '/', {
    runScripts: 'dangerously', resources: localOnly, pretendToBeVisual: true,
    beforeParse(w) {
      for (const [k, v] of Object.entries(storage)) w.sessionStorage.setItem(k, v);
      w.addEventListener('error', e => errors.push(e.message));
      w.fetch = (u, o) => fetch(new URL(u, base + '/'), o);
      w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
      w.scrollTo = () => {};
    },
  });
  return dom.window;
}
const text = (w, sel) => (w.document.querySelector(sel) || {}).textContent || '';
const click = (w, sel) => { const e = w.document.querySelector(sel); ok(e, 'missing ' + sel); e.click(); };
const set = (w, id, v) => { const e = w.document.getElementById(id); ok(e, 'missing #' + id); e.value = v; e.dispatchEvent(new w.Event('input', { bubbles: true })); e.dispatchEvent(new w.Event('change', { bubbles: true })); };
const toast = w => [...w.document.querySelectorAll('.toast')].map(t => t.textContent).pop() || '';
const navLabels = w => [...w.document.querySelectorAll('#nav a')].map(a => a.textContent.trim());

(async () => {
  let w;
  await step('with no account yet the console offers to create the administrator, and nothing else', async () => {
    w = await open();
    await waitFor(() => text(w, '#view').includes('Create the administrator'), 'the setup form');
    ok(!w.document.querySelector('#tok'), 'a token prompt is shown');
    ok(w.document.body.classList.contains('signed-out') && text(w, '#view').includes('Answer every call') && text(w, '#view').includes('Verifies callers first') && text(w, '#view').includes('Runs on your own server'), 'the landing page is not shown');
    ok(w.document.querySelectorAll('.landing-features li').length === 6 && w.document.querySelector('.landing-card'), 'the landing page is incomplete');
    ok(w.document.getElementById('su-pass').type === 'password', 'the password field is not hidden');
    click(w, '[data-act="pwToggle"]'); ok(w.document.getElementById('su-pass').type === 'text', 'the show-password button does nothing'); click(w, '[data-act="pwToggle"]');
    ok(navLabels(w).length === 0 || !navLabels(w).includes('Integrations'), 'the menu is shown before sign-in');
  });

  await step('different passwords are refused; a weak one is refused by the server', async () => {
    set(w, 'su-name', 'The Boss'); set(w, 'su-user', 'boss'); set(w, 'su-pass', PW); set(w, 'su-pass2', PW + 'x'); click(w, '[data-act="setupGo"]');
    await waitFor(() => toast(w).includes('different'), 'the mismatch message');
    set(w, 'su-pass', 'short'); set(w, 'su-pass2', 'short'); click(w, '[data-act="setupGo"]');
    await waitFor(() => toast(w).includes('at least 10'), 'the server refusal');
  });

  await step('creating the administrator signs in and shows the full menu', async () => {
    set(w, 'su-pass', PW); set(w, 'su-pass2', PW); click(w, '[data-act="setupGo"]');
    await waitFor(() => text(w, '#api-btn').includes('Signed in · The Boss'), 'the signed-in state');
    ok(!w.document.body.classList.contains('signed-out') && w.document.querySelector('#rail-scrim') && w.document.querySelector('.rail-tools'), 'the app layout is missing after sign-in');
    await waitFor(() => navLabels(w).includes('Integrations') && navLabels(w).includes('Users and access'), 'the admin menu');
    ok(w.sessionStorage.getItem('va-session'), 'the session is not kept for a reload');
  });

  await step('a reload keeps the session, and the setup screen is gone for good', async () => {
    const saved = w.sessionStorage.getItem('va-session'); w.close();
    w = await open({ 'va-session': saved });
    await waitFor(() => text(w, '#api-btn').includes('Signed in'), 'the restored session');
  });

  await step('the administrator adds a viewer and sees them in the list', async () => {
    w.location.hash = '#users-roles';
    await waitFor(() => w.document.querySelector('[data-act="userNew"]') && text(w, '#view').includes('People'), 'the Users page');
    await sleep(300); click(w, '[data-act="userNew"]'); await waitFor(() => w.document.querySelector('#nu-user'), 'the form');
    set(w, 'nu-name', 'Vera Viewer'); set(w, 'nu-user', 'vera'); set(w, 'nu-role', 'viewer'); set(w, 'nu-pass', 'temporary password 1'); click(w, '[data-act="userSave"]');
    await waitFor(() => text(w, '#view').includes('Vera Viewer'), 'the new person in the list');
  });

  await step('the account menu offers sign out, and signing out shows the sign-in form', async () => {
    click(w, '#api-btn'); await waitFor(() => w.document.querySelector('[data-act="signOut"]'), 'the account menu');
    click(w, '[data-act="signOut"]'); await waitFor(() => w.document.querySelector('#lg-user'), 'the sign-in form');
    ok(!w.sessionStorage.getItem('va-session'), 'the session was kept after signing out');
    ok(!text(w, '#view').includes('Create the administrator'), 'setup is offered again');
  });

  await step('a wrong password is refused and the right one signs in as that person', async () => {
    set(w, 'lg-user', 'vera'); set(w, 'lg-pass', 'not the password'); click(w, '[data-act="loginGo"]');
    await waitFor(() => toast(w).includes('Wrong username or password'), 'the refusal');
    set(w, 'lg-pass', 'temporary password 1'); click(w, '[data-act="loginGo"]');
    await waitFor(() => text(w, '#api-btn').includes('Signed in · Vera Viewer'), 'vera signed in');
  });

  await step('a viewer does not get the admin pages in the menu and is told so if they open one', async () => {
    const labels = navLabels(w);
    ok(labels.includes('Calls') && !labels.includes('Integrations') && !labels.includes('Users and access') && !labels.includes('Agent settings'), 'menu for a viewer: ' + labels.join(', '));
    w.location.hash = '#integrations'; await sleep(300);
    await waitFor(() => text(w, '#view').includes('needs a higher role'), 'the role message');
    const r = await fetch(base + '/api/users', { headers: { Authorization: 'Bearer ' + w.sessionStorage.getItem('va-session') } });
    ok(r.status === 403, 'the server let a viewer list users: ' + r.status);
  });

  await step('changing your own password ends the need for the old one', async () => {
    click(w, '#api-btn'); await waitFor(() => w.document.querySelector('#pw-cur'), 'the account menu');
    set(w, 'pw-cur', 'temporary password 1'); set(w, 'pw-new', 'my own long password'); set(w, 'pw-new2', 'my own long password'); click(w, '[data-act="pwSave"]');
    await waitFor(() => toast(w).includes('Password changed'), 'the confirmation');
    click(w, '#api-btn'); await waitFor(() => w.document.querySelector('[data-act="signOut"]'), 'the account menu again');
    click(w, '[data-act="signOut"]'); await waitFor(() => w.document.querySelector('#lg-user'), 'the sign-in form');
    set(w, 'lg-user', 'vera'); set(w, 'lg-pass', 'temporary password 1'); click(w, '[data-act="loginGo"]');
    await waitFor(() => toast(w).includes('Wrong username or password'), 'the old password refused');
    set(w, 'lg-pass', 'my own long password'); click(w, '[data-act="loginGo"]');
    await waitFor(() => text(w, '#api-btn').includes('Signed in · Vera'), 'signed in with the new password');
  });

  await step('an administrator who deactivates someone signs them out at once', async () => {
    const vera = w.sessionStorage.getItem('va-session');
    const adm = (await (await fetch(base + '/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: 'boss', password: PW }) })).json()).token;
    const list = await (await fetch(base + '/api/users', { headers: { Authorization: 'Bearer ' + adm } })).json();
    const id = list.find(u => u.username === 'vera').id;
    const r = await fetch(base + '/api/users/' + id, { method: 'PUT', headers: { Authorization: 'Bearer ' + adm, 'Content-Type': 'application/json' }, body: JSON.stringify({ active: false }) });
    ok(r.status === 200, 'deactivate failed: ' + r.status);
    ok((await fetch(base + '/api/me', { headers: { Authorization: 'Bearer ' + vera } })).status === 401, 'the deactivated person still has access');
  });

  await step('no script error happened in the whole run', async () => { ok(errors.length === 0, errors.slice(0, 3).join(' | ')); });

  const bad = results.filter(r => !r[0]);
  for (const [pass, name] of results) console.log((pass ? 'PASS ' : 'FAIL ') + name);
  console.log(`\n${results.length - bad.length} passed, ${bad.length} failed`);
  process.exit(bad.length ? 1 : 0);
})().catch(e => { console.error('accounts test crashed: ' + e.stack); process.exit(2); });
