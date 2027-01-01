import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { checkFiles, checkMeta } from '../src/brand.js';
import { run } from '../src/cli.js';
import { start } from '../src/main.js';
import { totpCode, totpStep } from '../src/crypto.js';
import {
  Browser,
  PASSWORD,
  basic,
  currentCode,
  freePort,
  haveDatabase,
  makeWorld,
  pkcePair,
  readyUser,
} from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';
const file = (path, text) => ({ path, data: Buffer.from(text) });
const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47]), Buffer.alloc(24, 1)]);
const WOFF2 = Buffer.concat([Buffer.from('wOF2'), Buffer.alloc(24, 2)]);
const b64 = (text) => Buffer.from(text).toString('base64');
const CSS = 'body { background: #102030; }\n#login-form { border-color: red; }\n';
const THEME = {
  meta: { logo: 'logo.png', tagline: { en: 'Your garage', hu: 'A műhelyed' }, homepage: 'https://app.example.test' },
  files: { 'style.css': b64(CSS), 'logo.png': PNG.toString('base64'), 'fonts/x.woff2': WOFF2.toString('base64') },
};

describe('brand files (no database)', () => {
  test('accepts a style sheet, images and fonts', () => {
    const checked = checkFiles([
      file('style.css', CSS),
      { path: 'logo.png', data: PNG },
      { path: 'fonts/x.woff2', data: WOFF2 },
      file('mark.svg', '<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>'),
    ]);
    assert.deepEqual(checked.map((f) => f.contentType), ['text/css; charset=utf-8', 'image/png', 'font/woff2', 'image/svg+xml']);
    assert.equal(checked[0].sha256.length, 64);
  });

  test('refuses what could carry a script or leave the folder', () => {
    const bad = (files, pattern) => assert.throws(() => checkFiles(files), (e) => e.code === 'bad_brand' && pattern.test(e.message));
    bad([file('../style.css', CSS)], /usable file name/);
    bad([file('a b.css', CSS)], /usable file name/);
    bad([file('.hidden.css', CSS)], /usable file name/);
    bad([file('/abs.css', CSS)], /usable file name/);
    bad([file('script.js', 'alert(1)')], /not accepted/);
    bad([file('page.html', '<p>')], /not accepted/);
    bad([file('logo.png', 'this is text')], /not a real PNG/);
    bad([file('a.svg', '<svg><script>alert(1)</script></svg>')], /script/);
    bad([file('a.svg', '<svg onload="alert(1)"></svg>')], /event handler/);
    bad([file('a.svg', '<svg><foreignObject/></svg>')], /foreign object/);
    bad([file('a.svg', 'not an image')], /not an SVG/);
    bad([{ path: 'style.css', data: Buffer.from([0xff, 0xfe, 0x00]) }], /UTF-8|text/);
    bad([file('style.css', CSS), file('Style.css', CSS)], /twice/);
    bad([{ path: 'style.css', data: Buffer.alloc(0) }], /empty/);
    bad([{ path: 'style.css', data: Buffer.alloc(513 * 1024, 97) }], /larger/);
    bad(Array.from({ length: 65 }, (_, i) => file(`f${i}.css`, CSS)), /At most/);
  });

  test('the settings are checked one by one', () => {
    assert.deepEqual(checkMeta({ base: 'none', defaultLanguage: 'hu', tagline: { en: ' Hi ' } }), {
      base: 'none',
      defaultLanguage: 'hu',
      tagline: { en: 'Hi' },
    });
    const bad = (meta) => assert.throws(() => checkMeta(meta), (e) => e.code === 'bad_brand');
    bad({ base: 'other' });
    bad({ colour: 'red' });
    bad({ defaultLanguage: 'de' });
    bad({ tagline: { de: 'Hallo' } });
    bad({ tagline: { en: 'x'.repeat(121) } });
    bad({ tagline: { en: 'line\nbreak' } });
    bad({ homepage: 'http://app.example.test' });
    bad({ homepage: 'https://user:pw@app.example.test' });
    bad({ logo: 'style.css' });
    assert.throws(() => checkMeta({ logo: 'logo.png' }, []), /not among/);
  });
});

describe('brand in the service', { skip }, () => {
  let world;
  let running;
  let ui;
  let api;
  let clientSecret;

  before(async () => {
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
    const made = await world.admin.clientAdd({
      id: 'garage',
      display: 'Garage',
      redirects: ['https://garage.example.test/cb'],
      logoutRedirects: ['https://garage.example.test/bye', 'https://garage.example.test/bye?from=auth'],
    });
    clientSecret = made.secret;
    await run(world.admin, ['client', 'brand-set', '--id', 'garage', '--stdin'], THEME);
  });

  after(async () => {
    await running?.stop();
    await world?.close();
  });

  const authorizeQuery = (id = 'garage', pkce = pkcePair()) =>
    new URLSearchParams({
      client_id: id,
      redirect_uri: 'https://garage.example.test/cb',
      state: 'st',
      code_challenge: pkce.challenge,
      code_challenge_method: 'S256',
    }).toString();

  // ----------------------------------------------------------------------- storing

  test('the admin commands store, show, check and reset a look', async () => {
    const shown = await run(world.admin, ['client', 'brand-show', '--id', 'garage']);
    assert.equal(shown.brand.logo, 'logo.png');
    assert.equal(shown.brand.styled, true);
    assert.deepEqual(shown.brand.files.map((f) => f.path), ['fonts/x.woff2', 'logo.png', 'style.css']);
    assert.match(shown.brand.version, /^[0-9a-f]{12}$/);

    const checked = await run(world.admin, ['client', 'brand-check', '--stdin'], THEME);
    assert.equal(checked.files, 3);
    await assert.rejects(
      run(world.admin, ['client', 'brand-check', '--stdin'], { files: { 'x.js': b64('1') } }),
      (e) => e.code === 'bad_brand',
    );
    await assert.rejects(
      run(world.admin, ['client', 'brand-check', '--stdin'], { files: { 'logo.png': PNG.toString('base64') } }),
      /need a style\.css/,
    );

    await world.admin.clientAdd({ id: 'scratch', display: 'Scratch', redirects: ['https://s.example.test/cb'] });
    const made = await run(world.admin, ['client', 'brand-set', '--id', 'scratch', '--stdin'], {
      files: { 'style.css': b64(CSS) },
      meta: { base: 'none' },
    });
    const first = made.brand.version;
    const again = await run(world.admin, ['client', 'brand-set', '--id', 'scratch', '--stdin'], {
      files: { 'style.css': b64(`${CSS}/* more */`) },
    });
    assert.notEqual(again.brand.version, first, 'a new file content is a new version');
    assert.equal(again.brand.base, 'none', 'a setting that is not sent stays');
    await assert.rejects(
      run(world.admin, ['client', 'brand-set', '--id', 'scratch', '--stdin'], { meta: { logo: 'nope.png' } }),
      (e) => e.code === 'bad_brand',
    );
    // Nothing of a refused change is kept.
    assert.equal((await run(world.admin, ['client', 'brand-show', '--id', 'scratch'])).brand.version, again.brand.version);
    await run(world.admin, ['client', 'brand-set', '--id', 'scratch', '--stdin'], {
      replaceFiles: true,
      files: { 'style.css': b64('p {}') },
      meta: { base: 'default' },
    });
    assert.equal((await run(world.admin, ['client', 'brand-show', '--id', 'scratch'])).brand.files.length, 1);
    await run(world.admin, ['client', 'brand-reset', '--id', 'scratch']);
    const bare = (await run(world.admin, ['client', 'brand-show', '--id', 'scratch'])).brand;
    assert.deepEqual(bare, { files: [] });
    await assert.rejects(run(world.admin, ['client', 'brand-show', '--id', 'nobody']), (e) => e.code === 'no_client');
  });

  // ----------------------------------------------------------------------- serving

  test('/brand serves the files with the headers that keep them harmless', async () => {
    const version = (await run(world.admin, ['client', 'brand-show', '--id', 'garage'])).brand.version;
    let r = await fetch(`${ui}/brand/garage/style.css?v=${version}`);
    assert.equal(r.status, 200);
    assert.equal(r.headers.get('content-type'), 'text/css; charset=utf-8');
    assert.equal(r.headers.get('x-content-type-options'), 'nosniff');
    assert.match(r.headers.get('content-security-policy'), /sandbox/);
    assert.match(r.headers.get('cache-control'), /immutable/);
    assert.equal(await r.text(), CSS);
    r = await fetch(`${ui}/brand/garage/style.css`);
    assert.doesNotMatch(r.headers.get('cache-control'), /immutable/);
    r = await fetch(`${ui}/brand/garage/logo.png`);
    assert.equal(r.headers.get('content-type'), 'image/png');
    assert.equal(Buffer.from(await r.arrayBuffer()).equals(PNG), true);
    assert.equal((await fetch(`${ui}/brand/garage/fonts/x.woff2`)).headers.get('content-type'), 'font/woff2');
    for (const path of ['/brand/garage/nothing.css', '/brand/nobody/style.css', '/brand/garage/%2e%2e%2fstyle.css', '/brand/garage/%2e%2e/style.css', '/brand/garage/', '/brand/garage/%zz', '/brand/GARAGE/style.css']) {
      assert.equal((await fetch(`${ui}${path}`)).status, 404, path);
    }
    // Only the page port serves them.
    assert.equal((await fetch(`${api}/brand/garage/style.css`)).status, 404);
    await world.admin.clientAdd({ id: 'off', display: 'Off', redirects: ['https://o.example.test/cb'] });
    await run(world.admin, ['client', 'brand-set', '--id', 'off', '--stdin'], { files: { 'style.css': b64(CSS) } });
    assert.equal((await fetch(`${ui}/brand/off/style.css`)).status, 200);
    await world.admin.clientDisable({ id: 'off' });
    assert.equal((await fetch(`${ui}/brand/off/style.css`)).status, 404, 'a disabled client shows nothing');
  });

  test('the content security policy of the pages is the strict one, an application changes nothing in it', async () => {
    const r = await fetch(`${ui}/login?next=${encodeURIComponent(`/authorize?${authorizeQuery()}`)}`);
    const policy = r.headers.get('content-security-policy');
    assert.match(policy, /default-src 'self'/);
    assert.match(policy, /script-src 'self'/);
    assert.match(policy, /style-src 'self'/);
    assert.doesNotMatch(policy, /unsafe|data:|https?:/);
    const text = await r.text();
    assert.ok(!/<script(?![^>]*\bsrc=)/.test(text), 'no inline script');
    assert.ok(!/\sstyle=/.test(text), 'no inline style');
  });

  // ----------------------------------------------------------------------- the pages

  test("the login page wears the application's look, in the application's language", async () => {
    const next = `/authorize?${authorizeQuery()}`;
    const b = new Browser();
    const text = await (await b.go(ui, `/login?next=${encodeURIComponent(next)}`)).text();
    assert.match(text, /data-app="garage"/);
    assert.match(text, /<link rel="stylesheet" href="\/static\/style\.css">/);
    assert.match(text, /<link rel="stylesheet" href="\/brand\/garage\/style\.css\?v=[0-9a-f]{12}">/);
    assert.match(text, /<img id="brand-logo" class="brand-logo" src="\/brand\/garage\/logo\.png\?v=[0-9a-f]{12}"/);
    assert.match(text, /<span id="brand-name" class="brand-name">Garage<\/span>/);
    assert.ok(text.indexOf('/static/style.css') < text.indexOf('/brand/garage/style.css'), 'the application comes last');
    assert.ok(text.includes('Your garage'), 'the English tagline');
    assert.match(text, /<html lang="en">/, 'English unless the application says otherwise');
    assert.match(text, /Sign-in by 127\.0\.0\.1/);

    await run(world.admin, ['client', 'brand-set', '--id', 'garage', '--stdin'], { meta: { defaultLanguage: 'hu', base: 'none' } });
    const fresh = await (await new Browser().go(ui, `/login?next=${encodeURIComponent(next)}`)).text();
    assert.match(fresh, /<html lang="hu">/);
    assert.ok(fresh.includes('A műhelyed'), 'the Hungarian tagline');
    assert.ok(!fresh.includes('/static/style.css'), 'base none: only the application\'s sheet');
    assert.ok(fresh.includes('/brand/garage/style.css'));
    assert.ok(fresh.includes('Bejelentkezés: 127.0.0.1'));

    // The visitor's own choice beats the application's default.
    await b.go(ui, '/lang/en');
    assert.match(await (await b.go(ui, `/login?next=${encodeURIComponent(next)}`)).text(), /<html lang="en">/);

    // The pre-check answers in the language of the page.
    const hu = new Browser();
    await hu.go(ui, `/login?next=${encodeURIComponent(next)}`);
    const check = await (
      await hu.go(ui, '/login/check', { method: 'POST', json: { email: 'no@example.test', password: 'x', next }, headers: { 'x-csrf-token': hu.csrf } })
    ).json();
    assert.equal(check.error, 'Hibás e-mail cím vagy jelszó.');
    await run(world.admin, ['client', 'brand-set', '--id', 'garage', '--stdin'], { meta: { defaultLanguage: null, base: 'default' } });
  });

  test('a page without an application shows the default look', async () => {
    const text = await (await new Browser().go(ui, '/login')).text();
    assert.ok(!text.includes('brand-header'));
    assert.ok(!text.includes('data-app'));
    assert.ok(!text.includes('/brand/'));
    const unknown = await (await new Browser().go(ui, `/login?next=${encodeURIComponent(`/authorize?${authorizeQuery('nobody')}`)}`)).text();
    assert.ok(!unknown.includes('/brand/'));
  });

  test('an invite that belongs to an application is set up in its look; the end goes to its homepage', async () => {
    const made = await world.admin.userAdd({ email: 'inv@example.test', name: 'Ili', app: 'garage' });
    const path = new URL(made.link).pathname;
    const b = new Browser();
    const text = await (await b.go(ui, path)).text();
    assert.match(text, /data-page="setup"/);
    assert.match(text, /data-app="garage"/);
    assert.ok(text.includes('/brand/garage/style.css'));
    const secret = /name="secret" value="([A-Z2-7]+)"/.exec(text)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(text)[1];
    const done = await (
      await b.go(ui, path, {
        method: 'POST',
        form: { _csrf: b.csrf, password: PASSWORD, password2: PASSWORD, secret, tag, code: totpCode(secret, totpStep()) },
      })
    ).text();
    assert.match(done, /data-page="recovery-codes"/);
    assert.match(done, /data-app="garage"/);
    assert.match(done, /<a id="recovery-continue" class="button button-primary" href="https:\/\/app\.example\.test">/);

    const gone = await (await b.go(ui, path)).text();
    assert.match(gone, /data-page="setup-invalid"/);

    await assert.rejects(world.admin.userAdd({ email: 'x@example.test', name: 'X', app: 'nobody' }), (e) => e.code === 'no_client');
    const plain = await world.admin.userAdd({ email: 'plain@example.test', name: 'P' });
    assert.ok(!(await (await new Browser().go(ui, new URL(plain.link).pathname)).text()).includes('/brand/'));
    const reset = await world.admin.userReset({ email: 'inv@example.test', app: 'garage' });
    assert.ok((await (await new Browser().go(ui, new URL(reset.link).pathname)).text()).includes('/brand/garage/'));
  });

  // ----------------------------------------------------------------------- signing out

  // A code works once: a second sign-in of the same account takes the next step's code.
  async function signedIn(user, { browser = new Browser(), step = 0 } = {}) {
    await browser.go(ui, '/login');
    const r = await browser.go(ui, '/login', {
      method: 'POST',
      form: { _csrf: browser.csrf, email: user.email, password: PASSWORD, code: currentCode(world, user.secret, step), next: '/profile' },
    });
    assert.equal(r.status, 303);
    return browser;
  }

  let counter = 0;
  const newUser = () => readyUser(world, { email: `person${(counter += 1)}@example.test`, name: 'Person' });

  async function appSession(browser, id = 'garage') {
    const pkce = pkcePair();
    const query = authorizeQuery(id, pkce);
    let r = await browser.go(ui, `/authorize?${query}`);
    if (r.status === 200) {
      r = await browser.go(ui, '/authorize/confirm', {
        method: 'POST',
        form: {
          _csrf: browser.csrf,
          client_id: id,
          redirect_uri: 'https://garage.example.test/cb',
          state: 'st',
          code_challenge: pkce.challenge,
          code_challenge_method: 'S256',
        },
      });
    }
    const code = new URL(r.headers.get('location')).searchParams.get('code');
    const token = await fetch(`${api}/api/v1/token`, {
      method: 'POST',
      headers: { authorization: basic(id, clientSecret), 'content-type': 'application/json' },
      body: JSON.stringify({ code, code_verifier: pkce.verifier, redirect_uri: 'https://garage.example.test/cb' }),
    });
    return (await token.json()).sid;
  }

  const sessionActive = async (sid) =>
    (
      await (
        await fetch(`${api}/api/v1/session/check`, {
          method: 'POST',
          headers: { authorization: basic('garage', clientSecret), 'content-type': 'application/json' },
          body: JSON.stringify({ sid }),
        })
      ).json()
    );

  test('an application signs a person out of this device and gets them back', async () => {
    const u = await readyUser(world, { email: 'out@example.test', name: 'Olga' });
    const here = await signedIn(u);
    const elsewhere = await signedIn(u, { step: 1 });
    const sid = await appSession(here);
    assert.equal((await sessionActive(sid)).active, true);

    const r = await here.go(ui, `/logout?client_id=garage&redirect_uri=${encodeURIComponent('https://garage.example.test/bye')}&state=abc%20d`);
    assert.equal(r.status, 303);
    const back = new URL(r.headers.get('location'));
    assert.equal(back.origin + back.pathname, 'https://garage.example.test/bye');
    assert.equal(back.searchParams.get('state'), 'abc d');
    assert.equal(r.headers.get('content-type'), null, 'no "signed out" page');
    assert.deepEqual(await sessionActive(sid), { active: false, reason: 'device_logout' });
    assert.equal((await here.go(ui, '/profile')).status, 303, 'this browser is signed out of the service');
    assert.equal((await elsewhere.go(ui, '/profile')).status, 200, 'the other device is not touched');
    const event = await world.auth.one("SELECT client_id FROM events WHERE type = 'logout' AND user_id = $1 ORDER BY id DESC LIMIT 1", [u.user.id]);
    assert.equal(event.client_id, 'garage');

    // The same, for a registered address that has a query of its own, and without a state.
    const again = await signedIn(await newUser());
    const q = await again.go(ui, `/logout?client_id=garage&redirect_uri=${encodeURIComponent('https://garage.example.test/bye?from=auth')}`);
    assert.equal(q.headers.get('location'), 'https://garage.example.test/bye?from=auth');
  });

  test('an application cannot send a person anywhere it did not register', async () => {
    const cases = [
      'client_id=garage&redirect_uri=https%3A%2F%2Fevil.example.test%2F',
      'client_id=garage&redirect_uri=https%3A%2F%2Fgarage.example.test%2Fcb', // a sign-in address, not a sign-out one
      'client_id=garage&redirect_uri=https%3A%2F%2Fgarage.example.test%2Fbye%2Fmore',
      'client_id=garage',
      'client_id=nobody&redirect_uri=https%3A%2F%2Fgarage.example.test%2Fbye',
      'redirect_uri=https%3A%2F%2Fgarage.example.test%2Fbye',
      '',
    ];
    for (const query of cases) {
      const b = await signedIn(await newUser());
      const r = await b.go(ui, `/logout?${query}`);
      assert.equal(r.status, 200, query);
      assert.equal(r.headers.get('location'), null, query);
      const text = await r.text();
      assert.match(text, /data-page="logged-out"/, query);
      assert.equal((await b.go(ui, '/profile')).status, 303, `${query}: still signed out`);
    }
    // Nobody signed in: the page, no redirect.
    const r = await new Browser().go(ui, '/logout?client_id=garage&redirect_uri=https%3A%2F%2Fgarage.example.test%2Fbye');
    assert.equal(r.status, 303, 'a valid address: the person is sent back even when nothing was open');
    const none = await new Browser().go(ui, '/logout?client_id=garage&redirect_uri=https%3A%2F%2Fevil.example.test%2F');
    assert.equal(none.status, 200);
    // A disabled application is not an address book.
    await world.admin.clientAdd({ id: 'gone', display: 'Gone', redirects: ['https://g.example.test/cb'], logoutRedirects: ['https://g.example.test/bye'] });
    await world.admin.clientDisable({ id: 'gone' });
    const off = await new Browser().go(ui, '/logout?client_id=gone&redirect_uri=https%3A%2F%2Fg.example.test%2Fbye');
    assert.equal(off.status, 200);
  });

  test('a sign-out from the profile still shows the page, and the sign-out address list is checked', async () => {
    const u = await readyUser(world, { email: 'out3@example.test' });
    const b = await signedIn(u);
    const r = await b.go(ui, '/logout', { method: 'POST', form: { _csrf: b.csrf } });
    assert.equal(r.status, 200);
    assert.match(await r.text(), /data-page="logged-out"/);
    await assert.rejects(
      world.admin.clientAdd({ id: 'bad', display: 'Bad', redirects: ['https://b.example.test/cb'], logoutRedirects: ['http://b.example.test/bye'] }),
      /must be https/,
    );
    await assert.rejects(
      world.admin.clientAdd({ id: 'bad', display: 'Bad', redirects: ['https://b.example.test/cb'], logoutRedirects: ['https://b.example.test/bye#x'] }),
      /fragment/,
    );
    const shown = await world.admin.clientShow({ id: 'garage' });
    assert.deepEqual(shown.client.logoutRedirects, ['https://garage.example.test/bye', 'https://garage.example.test/bye?from=auth']);
    // An update that names no sign-out addresses keeps them.
    await world.admin.clientUpsert({ id: 'garage', display: 'Garage', redirects: ['https://garage.example.test/cb'], source: 'external' });
    assert.equal((await world.admin.clientShow({ id: 'garage' })).client.logoutRedirects.length, 2);
    await world.admin.clientUpsert({ id: 'garage', display: 'Garage', redirects: ['https://garage.example.test/cb'], source: 'external', logoutRedirects: [] });
    assert.equal((await world.admin.clientShow({ id: 'garage' })).client.logoutRedirects.length, 0);
    await world.admin.clientUpsert({ id: 'garage', display: 'Garage', redirects: ['https://garage.example.test/cb'], source: 'external', logoutRedirects: ['https://garage.example.test/bye'] });
  });

  // ----------------------------------------------------------------------- the contract

  const idsOf = (text) => [...text.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
  const frame = ['page', 'main', 'page-title', 'page-footer', 'auth-origin', 'language-switch'];
  const mustHave = (text, ids, label) => {
    const found = idsOf(text);
    assert.deepEqual(found.filter((id, i) => found.indexOf(id) !== i), [], `${label}: an id twice`);
    for (const id of [...frame, ...ids]) assert.ok(found.includes(id), `${label}: #${id} is missing`);
  };

  test('the ids of the documented pages are there, once each', async () => {
    const next = encodeURIComponent(`/authorize?${authorizeQuery()}`);
    const login = await (await new Browser().go(ui, `/login?next=${next}`)).text();
    mustHave(login, ['brand-header', 'brand-name', 'brand-logo', 'brand-tagline', 'login-form', 'login-step-password', 'login-email', 'login-password', 'login-check-error', 'login-next', 'login-step-code', 'login-code', 'login-recovery', 'login-recovery-code', 'login-back', 'login-submit'], 'login');
    assert.match(login, /<body id="page" class="page page-login" data-page="login" data-app="garage">/);
    for (const name of ['card', 'step', 'step-password', 'step-code', 'field', 'field-input', 'field-label', 'button', 'button-primary', 'button-row', 'form', 'form-error', 'brand-header']) {
      assert.ok(login.includes(name), `class ${name}`);
    }

    const both = await world.auth.createUser({ email: 'c1@example.test', name: 'C1', clientId: 'garage' });
    const setup = await (await new Browser().go(ui, new URL(both.link).pathname)).text();
    mustHave(setup, ['setup-form', 'setup-step-password', 'setup-password', 'setup-password2', 'setup-check-error', 'setup-next', 'setup-step-authenticator', 'setup-qr', 'setup-secret', 'setup-code', 'setup-code-error', 'setup-back', 'setup-submit'], 'setup');
    const only = await world.auth.createUser({ email: 'c2@example.test', name: 'C2' });
    await world.auth.pool.query('UPDATE setup_tokens SET reset_totp = false WHERE user_id = $1', [only.user.id]);
    mustHave(await (await new Browser().go(ui, new URL(only.link).pathname)).text(), ['setup-form', 'setup-step-password', 'setup-password', 'setup-password2', 'setup-submit'], 'setup, password only');
    const app = await world.auth.createUser({ email: 'c3@example.test', name: 'C3' });
    await world.auth.pool.query('UPDATE setup_tokens SET reset_password = false WHERE user_id = $1', [app.user.id]);
    mustHave(await (await new Browser().go(ui, new URL(app.link).pathname)).text(), ['setup-form', 'setup-step-authenticator', 'setup-qr', 'setup-secret', 'setup-code', 'setup-submit'], 'setup, authenticator only');

    const u = await readyUser(world, { email: 'c4@example.test' });
    const b = await signedIn(u);
    const pkce = pkcePair();
    const connect = await (await b.go(ui, `/authorize?${authorizeQuery('garage', pkce)}`)).text();
    mustHave(connect, ['brand-header', 'connect-form', 'connect-cancel', 'connect-submit'], 'connect');
    mustHave(await (await b.go(ui, '/profile')).text(), [], 'profile');

    const bad = await (await new Browser().go(ui, '/authorize?client_id=garage&redirect_uri=https://evil.example.test/')).text();
    mustHave(bad, ['page-notice'], 'error');
    assert.match(bad, /data-page="error"/);
    const out = await (await new Browser().go(ui, '/logout')).text();
    mustHave(out, ['logged-out-login'], 'logged-out');
    const invalid = await (await new Browser().go(ui, `/setup/${'x'.repeat(43)}`)).text();
    mustHave(invalid, ['page-notice'], 'setup-invalid');
    assert.match(invalid, /data-page="setup-invalid"/);

    const codes = await world.auth.createUser({ email: 'c5@example.test', name: 'C5', clientId: 'garage' });
    const sb = new Browser();
    const page = await (await sb.go(ui, new URL(codes.link).pathname)).text();
    const secret = /name="secret" value="([A-Z2-7]+)"/.exec(page)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(page)[1];
    const done = await (
      await sb.go(ui, new URL(codes.link).pathname, {
        method: 'POST',
        form: { _csrf: sb.csrf, password: PASSWORD, password2: PASSWORD, secret, tag, code: totpCode(secret, totpStep()) },
      })
    ).text();
    mustHave(done, ['brand-header', 'recovery-codes', 'recovery-done', 'recovery-continue'], 'recovery-codes');
  });
});
