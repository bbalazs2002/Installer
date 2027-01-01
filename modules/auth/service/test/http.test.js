import assert from 'node:assert/strict';
import net from 'node:net';
import { after, before, describe, test } from 'node:test';
import { start } from '../src/main.js';
import { basic, currentCode, haveDatabase, makeWorld, PASSWORD, pkcePair, readyUser } from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';
let world;
let running;
let ui;
let api;

function freePort() {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

class Browser {
  jar = {};

  async go(base, path, { method = 'GET', form, json, headers = {} } = {}) {
    const init = { method, redirect: 'manual', headers: { ...headers } };
    if (Object.keys(this.jar).length) {
      init.headers.cookie = Object.entries(this.jar).map(([k, v]) => `${k}=${v}`).join('; ');
    }
    if (form) {
      init.headers['content-type'] = 'application/x-www-form-urlencoded';
      init.body = new URLSearchParams(form).toString();
    }
    if (json) {
      init.headers['content-type'] = 'application/json';
      init.body = JSON.stringify(json);
    }
    const response = await fetch(`${base}${path}`, init);
    for (const line of response.headers.getSetCookie()) {
      const [pair] = line.split(';');
      const at = pair.indexOf('=');
      const name = pair.slice(0, at);
      const value = decodeURIComponent(pair.slice(at + 1));
      if (/Max-Age=0/i.test(line)) delete this.jar[name];
      else this.jar[name] = value;
    }
    return response;
  }

  get csrf() {
    return this.jar['csrf'];
  }
}

before(async () => {
  if (!haveDatabase) return;
  world = await makeWorld({}, { real: true });
  const uiPort = await freePort();
  const apiPort = await freePort();
  running = await start({
    ...world.env,
    PUBLIC_URL: `http://127.0.0.1:${uiPort}`,
    UI_PORT: String(uiPort),
    API_PORT: String(apiPort),
    LISTEN_HOST: '127.0.0.1',
  });
  ui = `http://127.0.0.1:${uiPort}`;
  api = `http://127.0.0.1:${apiPort}`;
});

after(async () => {
  await running?.stop();
  await world?.close();
});

describe('http', { skip }, () => {
  test('health on both ports; the API is not served on the UI port', async () => {
    assert.equal((await fetch(`${ui}/healthz`)).status, 200);
    assert.equal((await fetch(`${api}/healthz`)).status, 200);
    assert.equal((await fetch(`${ui}/api/v1/session/check`, { method: 'POST' })).status, 404);
    assert.equal((await fetch(`${api}/login`)).status, 404);
  });

  test('security headers on every page', async () => {
    const response = await fetch(`${ui}/login`);
    assert.match(response.headers.get('content-security-policy'), /default-src 'self'/);
    assert.match(response.headers.get('content-security-policy'), /frame-ancestors 'none'/);
    assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
    // 'no-referrer' would make browsers send 'Origin: null' on form posts, and every form would fail.
    assert.equal(response.headers.get('referrer-policy'), 'same-origin');
    const text = await response.text();
    assert.ok(!/<script(?![^>]*\bsrc=)/.test(text), 'no inline script');
    assert.ok(!/https?:\/\/(?!127)/.test(text.replace(/http:\/\/127\.0\.0\.1:\d+/g, '')), 'no external resource');
  });

  test('statics are served, nothing else from the folder', async () => {
    assert.equal((await fetch(`${ui}/static/login.js`)).status, 200);
    assert.equal((await fetch(`${ui}/static/style.css`)).status, 200);
    assert.equal((await fetch(`${ui}/static/..%2Fsrc%2Fauth.js`)).status, 404);
    assert.equal((await fetch(`${ui}/static/package.json`)).status, 404);
  });

  test('a POST without the CSRF token, or from another origin, is refused', async () => {
    const b = new Browser();
    await b.go(ui, '/login');
    assert.equal((await b.go(ui, '/login/check', { method: 'POST', json: { email: 'a@b.test', password: 'x' } })).status, 403);
    assert.equal(
      (await b.go(ui, '/login/check', { method: 'POST', json: { email: 'a@b.test', password: 'x' }, headers: { 'x-csrf-token': b.csrf, origin: 'https://evil.example.test' } })).status,
      403,
    );
    assert.equal(
      (await b.go(ui, '/login/check', { method: 'POST', json: { email: 'a@b.test', password: 'x' }, headers: { 'x-csrf-token': b.csrf } })).status,
      200,
    );
  });

  test('the pre-check creates no session and stores nothing about the password', async () => {
    const u = await readyUser(world, { email: 'web1@example.test' });
    const b = new Browser();
    await b.go(ui, '/login');
    const before = await world.auth.one('SELECT count(*)::int AS n FROM device_sessions');
    const response = await b.go(ui, '/login/check', { method: 'POST', json: { email: u.email, password: PASSWORD }, headers: { 'x-csrf-token': b.csrf } });
    assert.deepEqual(await response.json(), { ok: true });
    assert.equal((await world.auth.one('SELECT count(*)::int AS n FROM device_sessions')).n, before.n);
    assert.ok(!Object.keys(b.jar).some((k) => k.includes('session')));
  });

  test('the whole flow: login, consent, code, token, check, sign out', async () => {
    const u = await readyUser(world, { email: 'web2@example.test', name: 'Béla' });
    const { id, secret } = await world.admin.clientAdd({ id: 'webapp', display: 'Web app', redirects: ['https://app.example.test/cb'] });
    const pkce = pkcePair();
    const query = new URLSearchParams({
      client_id: id,
      redirect_uri: 'https://app.example.test/cb',
      state: 'xyz',
      code_challenge: pkce.challenge,
      code_challenge_method: 'S256',
    }).toString();
    const b = new Browser();

    let r = await b.go(ui, `/authorize?${query}`);
    assert.equal(r.status, 303);
    const loginUrl = r.headers.get('location');
    assert.match(loginUrl, /^\/login\?next=/);

    r = await b.go(ui, loginUrl);
    assert.match(await r.text(), /Web app/);
    r = await b.go(ui, '/login', {
      method: 'POST',
      form: { _csrf: b.csrf, email: u.email, password: PASSWORD, code: currentCode(world, u.secret), next: `/authorize?${query}` },
    });
    assert.equal(r.status, 303);
    assert.equal(r.headers.get('location'), `/authorize?${query}`);
    const cookie = Object.keys(b.jar).find((k) => k.includes('auth_session'));
    assert.ok(cookie);

    r = await b.go(ui, `/authorize?${query}`);
    assert.equal(r.status, 200, 'the first time the person is asked');
    assert.match(await r.text(), /Web app/);
    r = await b.go(ui, '/authorize/confirm', {
      method: 'POST',
      form: { _csrf: b.csrf, client_id: id, redirect_uri: 'https://app.example.test/cb', state: 'xyz', code_challenge: pkce.challenge, code_challenge_method: 'S256' },
    });
    assert.equal(r.status, 303);
    const back = new URL(r.headers.get('location'));
    assert.equal(back.origin + back.pathname, 'https://app.example.test/cb');
    assert.equal(back.searchParams.get('state'), 'xyz');

    const auth = { authorization: basic(id, secret) };
    const token = await fetch(`${api}/api/v1/token`, {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/json' },
      body: JSON.stringify({ code: back.searchParams.get('code'), code_verifier: pkce.verifier, redirect_uri: 'https://app.example.test/cb' }),
    });
    assert.equal(token.status, 200);
    const { sid, user } = await token.json();
    assert.equal(user.email, u.email);

    const call = (path, extra = {}) =>
      fetch(`${api}${path}`, { method: 'POST', headers: { ...auth, 'content-type': 'application/json' }, body: JSON.stringify({ sid }), ...extra }).then((x) => x.json());
    assert.equal((await call('/api/v1/session/check')).active, true);

    // The second time there is no question: straight back with a code.
    r = await b.go(ui, `/authorize?${query}`);
    assert.equal(r.status, 303);
    assert.match(r.headers.get('location'), /^https:\/\/app\.example\.test\/cb\?/);

    r = await b.go(ui, '/logout', { method: 'POST', form: { _csrf: b.csrf } });
    assert.equal(r.status, 200);
    assert.deepEqual(await call('/api/v1/session/check'), { active: false, reason: 'device_logout' });
  });

  test('the API wants the client secret', async () => {
    const r = await fetch(`${api}/api/v1/session/check`, {
      method: 'POST',
      headers: { authorization: basic('webapp', 'wrong'), 'content-type': 'application/json' },
      body: '{}',
    });
    assert.equal(r.status, 401);
    assert.match(r.headers.get('www-authenticate'), /Basic/);
    assert.equal((await fetch(`${api}/api/v1/session/check`, { method: 'POST' })).status, 401);
  });

  test('a bad authorize request shows an error page and never redirects', async () => {
    const r = await fetch(`${ui}/authorize?client_id=webapp&redirect_uri=https://evil.example.test/`, { redirect: 'manual' });
    assert.equal(r.status, 400);
    assert.equal(r.headers.get('location'), null);
  });

  test('the next parameter cannot leave the site', async () => {
    const u = await readyUser(world, { email: 'web3@example.test' });
    const b = new Browser();
    await b.go(ui, '/login');
    const r = await b.go(ui, '/login', {
      method: 'POST',
      form: { _csrf: b.csrf, email: u.email, password: PASSWORD, code: currentCode(world, u.secret), next: '//evil.example.test/' },
    });
    assert.equal(r.status, 303);
    assert.equal(r.headers.get('location'), '/profile');
  });

  test('setup page: QR code, and the whole invite over HTTP', async () => {
    const made = await world.admin.userAdd({ email: 'web4@example.test', name: 'Cili' });
    const path = new URL(made.link).pathname;
    const b = new Browser();
    let r = await b.go(ui, path);
    assert.equal(r.status, 200);
    const text = await r.text();
    assert.match(text, /<svg/);
    const secret = /name="secret" value="([A-Z2-7]+)"/.exec(text)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(text)[1];
    const { totpCode, totpStep } = await import('../src/crypto.js');
    r = await b.go(ui, path, {
      method: 'POST',
      form: { _csrf: b.csrf, password: PASSWORD, password2: PASSWORD, secret, tag, code: totpCode(secret, totpStep()) },
    });
    assert.equal(r.status, 200);
    assert.equal((await r.text()).match(/<code>/g).length, 10);
    r = await b.go(ui, path);
    assert.equal(r.status, 404, 'the link is used up');
  });

  test('a form post with Origin: null is refused, the real origin is accepted', async () => {
    const b = new Browser();
    await b.go(ui, '/login');
    const post = (origin) =>
      b.go(ui, '/login/check', { method: 'POST', json: { email: 'a@b.test', password: 'x' }, headers: { 'x-csrf-token': b.csrf, origin } });
    assert.equal((await post('null')).status, 403);
    assert.equal((await post(new URL(ui).origin)).status, 200);
  });

  test('the pages are English by default and Hungarian on request', async () => {
    const b = new Browser();
    let text = await (await b.go(ui, '/login')).text();
    assert.match(text, /<html lang="en">/);
    assert.match(text, /<h1>Sign in<\/h1>/);
    const switched = await b.go(ui, '/lang/hu?next=%2Flogin');
    assert.equal(switched.status, 303);
    assert.equal(switched.headers.get('location'), '/login');
    text = await (await b.go(ui, '/login')).text();
    assert.match(text, /<html lang="hu">/);
    assert.match(text, /<h1>Belépés<\/h1>/);
    assert.equal((await b.go(ui, '/lang/xx')).status, 404);
    assert.equal((await b.go(ui, '/lang/en?next=%2F%2Fevil.example.test')).headers.get('location'), '/profile');
  });

  test('setup: the password is checked before the authenticator is shown, nothing is used up', async () => {
    const made = await world.admin.userAdd({ email: 'web5@example.test', name: 'Dani' });
    const path = new URL(made.link).pathname;
    const b = new Browser();
    const text = await (await b.go(ui, path)).text();
    assert.match(text, /data-step="two"/);
    assert.match(text, /\/static\/setup\.js/);
    const secret = /name="secret" value="([A-Z2-7]+)"/.exec(text)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(text)[1];
    const check = async (fields) => {
      const r = await b.go(ui, `${path}/check`, { method: 'POST', json: fields, headers: { 'x-csrf-token': b.csrf } });
      return { status: r.status, body: await r.json() };
    };
    let r = await check({ step: 'password', password: 'short', password2: 'short' });
    assert.equal(r.body.ok, false);
    assert.equal(r.body.field, 'bad_password');
    assert.match(r.body.error, /at least 12 characters/);
    r = await check({ step: 'password', password: PASSWORD, password2: 'something else entirely' });
    assert.match(r.body.error, /do not match/);
    r = await check({ step: 'password', password: PASSWORD, password2: PASSWORD });
    assert.deepEqual(r.body, { ok: true });
    r = await check({ step: 'all', password: PASSWORD, password2: PASSWORD, secret, tag, code: '000000' });
    assert.equal(r.body.field, 'bad_code');
    const { totpCode, totpStep } = await import('../src/crypto.js');
    r = await check({ step: 'all', password: PASSWORD, password2: PASSWORD, secret, tag, code: totpCode(secret, totpStep()) });
    assert.deepEqual(r.body, { ok: true });
    // The checks used nothing up: the form still works, and a Hungarian visitor gets Hungarian errors.
    await b.go(ui, '/lang/hu');
    r = await check({ step: 'password', password: 'short', password2: 'short' });
    assert.match(r.body.error, /legalább 12 karakter/);
    assert.equal((await b.go(ui, path)).status, 200);
    assert.equal((await b.go(ui, `${path}/check`, { method: 'POST', json: { step: 'password' } })).status, 403);
  });

  test('the authenticator profile is named after the domain, unless TOTP_ISSUER says otherwise', async () => {
    const made = await world.admin.userAdd({ email: 'web6@example.test', name: 'Emil' });
    const text = await (await new Browser().go(ui, new URL(made.link).pathname)).text();
    assert.equal(running.config.issuer, '127.0.0.1');
    assert.ok(text.includes('<svg'));
  });

  test('the client address: X-Forwarded-For is believed only from a trusted proxy', async () => {
    // The test connects from 127.0.0.1, which the test environment trusts: the last element counts.
    for (let i = 0; i < 5; i += 1) {
      const b = new Browser();
      await b.go(ui, '/login');
      await b.go(ui, '/login/check', { method: 'POST', json: { email: `n${i}@example.test`, password: 'whatever it is' }, headers: { 'x-csrf-token': b.csrf, 'x-forwarded-for': '203.0.113.9, 198.51.100.7' } });
    }
    const row = await world.auth.one("SELECT count(*)::int AS n FROM login_attempts WHERE ip = '198.51.100.7'");
    assert.equal(row.n, 5);
    const spoof = await world.auth.one("SELECT count(*)::int AS n FROM login_attempts WHERE ip = '203.0.113.9'");
    assert.equal(spoof.n, 0, 'the first element is the client\'s claim and is ignored');
  });
});
