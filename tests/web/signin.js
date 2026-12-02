// Console sign-in (authorization code + PKCE) against a fake identity provider and an API in OIDC mode, in jsdom.
//   node signin.js http://127.0.0.1:API_PORT      (tests/web/test_signin.py starts both servers and runs this)
const { JSDOM, requestInterceptor } = require('jsdom');
const nodeCrypto = require('node:crypto');

const base = (process.argv[2] || '').replace(/\/$/, '');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [];
const ok = (c, m) => { if (!c) throw new Error(m); };
async function waitFor(fn, what, ms = 6000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { try { const v = fn(); if (v) return v; } catch (e) { /* keep waiting */ } await sleep(40); }
  throw new Error('timed out waiting for: ' + what);
}
async function step(name, fn) { try { await fn(); results.push([true, name]); } catch (e) { results.push([false, name + ' -> ' + e.message]); } }
const localOrIdp = { interceptors: [requestInterceptor(r => (/^http:\/\/127\.0\.0\.1:/.test(r.url) ? undefined : new Response('', { status: 200 })))] };

async function openConsole(url, { storage = {}, onRedirect } = {}) {
  const dom = await JSDOM.fromURL(url, {
    runScripts: 'dangerously', resources: localOrIdp, pretendToBeVisual: true,
    beforeParse(w) {
      Object.defineProperty(w, 'crypto', { value: nodeCrypto.webcrypto, configurable: true });
      w.TextEncoder = TextEncoder;
      for (const [k, v] of Object.entries(storage)) w.sessionStorage.setItem(k, v);
      w.__signinRedirect = onRedirect || (() => {});
      w.fetch = (u, o) => {
        if (o && o.body && typeof o.body === 'object' && o.body.constructor.name === 'URLSearchParams') o = { ...o, body: o.body.toString() };
        return fetch(new URL(u, base + '/'), o);
      };
      w.prompt = () => { throw new Error('the console asked for a pasted token although sign-in is configured'); };
      w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
      w.scrollTo = () => {};
    },
  });
  return dom.window;
}
const text = (w, sel) => (w.document.querySelector(sel) || {}).textContent || '';

// the "browser" step an identity provider would do: show its login, come back with a code
async function loginAs(authorizeUrl, hint) {
  const r = await fetch(authorizeUrl + '&login_hint=' + hint, { redirect: 'manual' });
  ok(r.status === 302, 'the identity provider did not redirect back: ' + r.status);
  return new URL(r.headers.get('location'));
}

(async () => {
  let authorizeUrl, saved;
  await step('the API tells the console to sign in, and says nothing secret', async () => {
    const cfg = await (await fetch(base + '/api/auth/config')).json();
    ok(cfg.mode === 'oidc' && cfg.oidc && cfg.oidc.client_id && cfg.oidc.authorize_url && cfg.oidc.token_url, 'incomplete sign-in config: ' + JSON.stringify(cfg));
    ok(!JSON.stringify(cfg).match(/secret|jwks|issuer|password/i), 'the public config leaks something: ' + JSON.stringify(cfg));
  });

  await step('the button says Sign in and a click goes to the identity provider with a PKCE challenge', async () => {
    const w = await openConsole(base + '/#calls', { onRedirect: u => { authorizeUrl = u; } });
    await waitFor(() => text(w, '#api-btn') === 'Sign in', 'the Sign in button');
    w.document.querySelector('#api-btn').click();
    await waitFor(() => authorizeUrl, 'the redirect');
    const u = new URL(authorizeUrl);
    ok(u.searchParams.get('response_type') === 'code' && u.searchParams.get('code_challenge_method') === 'S256', 'not a code + S256 request');
    ok(u.searchParams.get('redirect_uri') === base + '/' && u.searchParams.get('state').length >= 20, 'redirect uri or state wrong');
    saved = w.sessionStorage.getItem('pkce');
    const p = JSON.parse(saved);
    ok(p.verifier && p.verifier !== u.searchParams.get('code_challenge') && p.state === u.searchParams.get('state'), 'the verifier must be kept and differ from the challenge');
    ok(p.route === 'calls', 'the screen to come back to was not remembered');
    w.close();
  });

  await step('coming back with a valid code signs in, shows who, cleans the address and keeps no token in storage', async () => {
    const back = await loginAs(authorizeUrl, 'admin');
    const w = await openConsole(base + '/' + back.search, { storage: { pkce: saved } });
    await waitFor(() => text(w, '#api-btn').includes('API connected · admin@demo.co'), 'signed-in state');
    await waitFor(() => w.document.querySelectorAll('#calls-body tr').length >= 3, 'live calls after sign-in');
    ok(w.location.search === '' && w.location.hash === '#calls', 'the one-time code is still in the address bar: ' + w.location.href);
    ok(w.sessionStorage.getItem('pkce') === null, 'the PKCE data was not cleared');
    const stored = JSON.stringify({ ...w.localStorage }) + JSON.stringify({ ...w.sessionStorage });
    ok(!/eyJ/.test(stored), 'a token was written to browser storage');
    ok(w.document.querySelector('.avatar').title.includes('admin@demo.co'), 'the avatar does not say who is signed in');
    w.close();
  });

  await step('a viewer signs in but is told the CRM pages need a higher role', async () => {
    const back = await loginAs(authorizeUrl, 'viewer');
    const w = await openConsole(base + '/' + back.search + '#crm-orders', { storage: { pkce: saved.replace('"route":"calls"', '"route":"crm-orders"') } });
    await waitFor(() => text(w, '#api-btn').includes('viewer@demo.co'), 'signed-in viewer');
    await waitFor(() => text(w, '#view').includes('This page needs a higher role'), 'the role message');
    w.close();
  });

  await step('a code that was already used is refused and the console stays signed out', async () => {
    const back = await loginAs(authorizeUrl, 'admin');
    const first = await openConsole(base + '/' + back.search, { storage: { pkce: saved } });
    await waitFor(() => text(first, '#api-btn').includes('API connected'), 'first use');
    const second = await openConsole(base + '/' + back.search, { storage: { pkce: saved } });
    await waitFor(() => text(second, '#toasts').includes('Sign-in failed'), 'the failure message');
    ok(!text(second, '#api-btn').includes('API connected'), 'signed in with a replayed code');
    first.close(); second.close();
  });

  await step('a wrong state (a forged return) is refused before any token is asked for', async () => {
    const back = await loginAs(authorizeUrl, 'admin');
    const w = await openConsole(base + '/?code=' + back.searchParams.get('code') + '&state=not-the-state', { storage: { pkce: saved } });
    await waitFor(() => text(w, '#toasts').includes('could not be checked'), 'the state check message');
    ok(!text(w, '#api-btn').includes('API connected'), 'signed in with a forged state');
    w.close();
  });

  await step('the identity provider saying no is shown, not crashed on', async () => {
    const w = await openConsole(base + '/?error=access_denied&error_description=User%20said%20no', { storage: { pkce: saved } });
    await waitFor(() => text(w, '#toasts').includes('User said no'), 'the denial message');
    w.close();
  });

  await step('an API call without signing in does not pop up a token prompt', async () => {
    const w = await openConsole(base + '/');
    await waitFor(() => text(w, '#api-btn') === 'Sign in', 'the Sign in button');
    w.location.hash = '#crm-orders'; await sleep(200);
    ok(text(w, '#view').includes('Sign in with your company account') && w.document.body.classList.contains('signed-out'), 'the landing page does not offer the company sign-in');
    w.close();
  });

  const bad = results.filter(r => !r[0]);
  for (const [pass, name] of results) console.log((pass ? 'PASS ' : 'FAIL ') + name);
  console.log(`\n${results.length - bad.length} passed, ${bad.length} failed`);
  process.exit(bad.length ? 1 : 0);
})().catch(e => { console.error('sign-in test crashed: ' + e.stack); process.exit(2); });
