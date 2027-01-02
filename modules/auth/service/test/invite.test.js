import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { run } from '../src/cli.js';
import { start } from '../src/main.js';
import { totpCode, totpStep } from '../src/crypto.js';
import { Browser, PASSWORD, basic, currentCode, freePort, haveDatabase, makeWorld, pkcePair, readyUser } from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';

describe('invitations and the rest of 1.3.0', { skip }, () => {
  let world;
  let running;
  let ui;
  let api;
  const secrets = {};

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
    for (const [id, access] of [['shop', 'listed'], ['pub', 'all']]) {
      const made = await world.admin.clientAdd({
        id,
        display: id === 'shop' ? 'Shop' : 'Public',
        redirects: [`https://${id}.example.test/cb`],
        access,
      });
      secrets[id] = made.secret;
    }
    await run(world.admin, ['client', 'brand-set', '--id', 'shop', '--stdin'], {
      meta: { homepage: 'https://shop.example.test/start' },
    });
  });

  after(async () => {
    await running?.stop();
    await world?.close();
  });

  let counter = 0;
  const newUser = () => readyUser(world, { email: `p${(counter += 1)}@example.test`, name: 'Person' });
  const invite = (client, email, extra = []) =>
    run(world.admin, ['invite', 'add', '--client', client, '--email', email, ...extra]);
  const tokenOf = (made) => new URL(made.link).pathname.split('/').pop();

  async function signedIn(user, { browser = new Browser(), next = '/profile', step = 0 } = {}) {
    await browser.go(ui, '/login');
    const r = await browser.go(ui, '/login', {
      method: 'POST',
      form: { _csrf: browser.csrf, email: user.email, password: PASSWORD, code: currentCode(world, user.secret, step), next },
    });
    assert.equal(r.status, 303);
    return browser;
  }

  /** What a new person does on the invitation page: the form carries the secret of the QR code. */
  async function acceptAsNew(browser, token, { name = 'Newcomer', password = PASSWORD } = {}) {
    const page = await (await browser.go(ui, `/invite/${token}`)).text();
    const secret = /name="secret" value="([^"]+)"/.exec(page)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(page)[1];
    const code = totpCode(secret, totpStep(Date.now()));
    return {
      secret,
      response: await browser.go(ui, `/invite/${token}`, {
        method: 'POST',
        form: { _csrf: browser.csrf, name, password, password2: password, secret, tag, code },
      }),
    };
  }

  const accessRows = async (email, client) =>
    (await world.pool.query(
      'SELECT 1 FROM client_access a JOIN users u ON u.id = a.user_id WHERE u.email = $1 AND a.client_id = $2',
      [email, client],
    )).rowCount;
  const linkRows = async (email, client) =>
    (await world.pool.query('SELECT 1 FROM links l JOIN users u ON u.id = l.user_id WHERE u.email = $1 AND l.client_id = $2', [email, client])).rowCount;

  // ----------------------------------------------------------------------- the maintainer

  test('an invitation makes no account and no access, and says so when the address has access', async () => {
    const made = await invite('shop', 'Fresh@Example.test', ['--name', 'Fresh One']);
    assert.equal(made.already, false);
    assert.match(made.link, /\/invite\/[A-Za-z0-9_-]{40,}$/);
    assert.equal((await world.pool.query("SELECT 1 FROM users WHERE email = 'fresh@example.test'")).rowCount, 0);
    await assert.rejects(() => invite('shop', 'fresh@example.test'), /pending/);
    const listed = (await run(world.admin, ['invite', 'list', '--client', 'shop'])).invitations;
    assert.equal(listed.find((i) => i.email === 'fresh@example.test').status, 'pending');
    await assert.rejects(() => invite('nope', 'x@example.test'), /no such client/);

    const user = await newUser();
    await world.admin.accessGrant({ client: 'shop', email: user.email });
    assert.deepEqual(await invite('shop', user.email), { already: true });
    const open = await newUser();
    assert.equal((await invite('pub', open.email)).already, false, 'an open application still needs its link');
  });

  test('revoke, renew and expiry end a link; a renewed one works', async () => {
    const first = await invite('shop', 'renew@example.test');
    const second = await run(world.admin, ['invite', 'renew', '--client', 'shop', '--email', 'renew@example.test']);
    assert.equal((await new Browser().go(ui, new URL(first.link).pathname)).status, 404);
    assert.equal((await new Browser().go(ui, new URL(second.link).pathname)).status, 200);
    await run(world.admin, ['invite', 'revoke', '--client', 'shop', '--email', 'renew@example.test']);
    assert.equal((await new Browser().go(ui, new URL(second.link).pathname)).status, 404);
    await assert.rejects(() => run(world.admin, ['invite', 'revoke', '--client', 'shop', '--email', 'renew@example.test']), /no pending/);
    const late = await invite('shop', 'late@example.test');
    await world.pool.query("UPDATE invitations SET expires_at = now() - interval '1 hour' WHERE email = 'late@example.test'");
    assert.equal((await new Browser().go(ui, new URL(late.link).pathname)).status, 404);
    const statuses = (await run(world.admin, ['invite', 'list'])).invitations.filter((i) => i.email === 'late@example.test');
    assert.equal(statuses[0].status, 'expired');
  });

  test('user add --app grants the access of a listed application', async () => {
    const listed = await run(world.admin, ['user', 'add', '--email', 'byapp@example.test', '--name', 'By App', '--app', 'shop']);
    assert.equal(listed.access, 'granted');
    assert.equal(await accessRows('byapp@example.test', 'shop'), 1);
    const open = await run(world.admin, ['user', 'add', '--email', 'byopen@example.test', '--name', 'By Open', '--app', 'pub']);
    assert.equal(open.access, 'open');
  });

  // ---------------------------------------------------------------------- a new person

  test('a new person: opening changes nothing, accepting makes account, access and link, and signs in', async () => {
    const made = await invite('shop', 'newbie@example.test', ['--name', 'Newbie']);
    const token = tokenOf(made);
    const browser = new Browser();
    const page = await browser.go(ui, `/invite/${token}`);
    const html = await page.text();
    assert.equal(page.status, 200);
    assert.match(html, /data-page="invite"/);
    assert.match(html, /You are invited to Shop/);
    assert.match(html, /name="name" value="Newbie"/);
    assert.match(html, /data-check="\/invite\/[^"]+\/check"/);
    assert.equal((await world.pool.query("SELECT 1 FROM users WHERE email = 'newbie@example.test'")).rowCount, 0, 'opening made nothing');
    assert.equal((await world.pool.query("SELECT accepted_at FROM invitations WHERE email = 'newbie@example.test'")).rows[0].accepted_at, null);

    const { response } = await acceptAsNew(browser, token, { name: 'Newbie N' });
    assert.equal(response.status, 200);
    const done = await response.text();
    assert.match(done, /recovery-codes/);
    assert.match(done, /href="https:\/\/shop\.example\.test\/start"/, 'it continues at the application');
    const user = (await world.pool.query("SELECT * FROM users WHERE email = 'newbie@example.test'")).rows[0];
    assert.equal(user.name, 'Newbie N');
    assert.ok(user.email_verified_at, 'an address the maintainer gave is verified');
    assert.equal(await accessRows('newbie@example.test', 'shop'), 1);
    assert.equal(await linkRows('newbie@example.test', 'shop'), 1);
    assert.equal((await browser.go(ui, '/profile')).status, 200, 'signed in on this device');
    assert.equal((await new Browser().go(ui, `/invite/${token}`)).status, 404, 'used up');
  });

  test('the checks of the form do not change anything and name the problem', async () => {
    const token = tokenOf(await invite('shop', 'checks@example.test'));
    const browser = new Browser();
    const html = await (await browser.go(ui, `/invite/${token}`)).text();
    const secret = /name="secret" value="([^"]+)"/.exec(html)[1];
    const tag = /name="tag" value="([^"]+)"/.exec(html)[1];
    const check = (body) => browser.go(ui, `/invite/${token}/check`, { method: 'POST', json: body, headers: { 'x-csrf-token': browser.csrf } }).then((r) => r.json());
    assert.equal((await check({ step: 'password', password: 'short', password2: 'short' })).ok, false);
    assert.equal((await check({ step: 'password', password: PASSWORD, password2: `${PASSWORD}x` })).field, 'bad_password');
    assert.equal((await check({ step: 'password', password: PASSWORD, password2: PASSWORD })).ok, true);
    assert.equal((await check({ step: 'all', password: PASSWORD, password2: PASSWORD, secret, tag, code: '000000' })).field, 'bad_code');
    const bad = await browser.go(ui, `/invite/${token}`, {
      method: 'POST',
      form: { _csrf: browser.csrf, name: 'X', password: 'short', password2: 'short', secret, tag, code: totpCode(secret, totpStep(Date.now())) },
    });
    assert.equal(bad.status, 400);
    assert.equal((await world.pool.query("SELECT 1 FROM users WHERE email = 'checks@example.test'")).rowCount, 0);
    assert.equal((await browser.go(ui, `/invite/${token}`)).status, 200, 'the invitation is still valid');
  });

  // --------------------------------------------------------------------- an existing person

  test('an existing person signs in, then accepts with a button; the access and the link come together', async () => {
    const user = await newUser();
    const made = await invite('shop', user.email);
    const token = tokenOf(made);
    const path = `/invite/${token}`;
    const browser = new Browser();
    const first = await browser.go(ui, path);
    assert.equal(first.status, 303);
    assert.match(first.headers.get('location'), /^\/login\?next=%2Finvite%2F/);
    await signedIn(user, { browser, next: path });
    const page = await (await browser.go(ui, path)).text();
    assert.match(page, /id="invite-accept"/);
    assert.equal(await accessRows(user.email, 'shop'), 0, 'opening grants nothing');
    const accepted = await browser.go(ui, `${path}/accept`, { method: 'POST', form: { _csrf: browser.csrf } });
    assert.equal(accepted.status, 303);
    assert.equal(accepted.headers.get('location'), 'https://shop.example.test/start');
    assert.equal(await accessRows(user.email, 'shop'), 1);
    assert.equal(await linkRows(user.email, 'shop'), 1);
    assert.equal((await browser.go(ui, path)).status, 404);
  });

  test('an open application gets the link only, no grant', async () => {
    const user = await newUser();
    const token = tokenOf(await invite('pub', user.email));
    const browser = await signedIn(user);
    const accepted = await browser.go(ui, `/invite/${token}/accept`, { method: 'POST', form: { _csrf: browser.csrf } });
    assert.equal(accepted.status, 303);
    assert.equal(accepted.headers.get('location'), 'https://pub.example.test');
    assert.equal(await accessRows(user.email, 'pub'), 0);
    assert.equal(await linkRows(user.email, 'pub'), 1);
  });

  test('only the invited address can accept; another account can switch and the invitation stays', async () => {
    const invited = await newUser();
    const other = await newUser();
    const token = tokenOf(await invite('shop', invited.email));
    const browser = await signedIn(other);
    const page = await browser.go(ui, `/invite/${token}`);
    assert.equal(page.status, 403);
    const html = await page.text();
    assert.match(html, /data-page="no-access"/);
    assert.match(html, /Use another account/);
    assert.match(html, new RegExp(other.email.replace('.', '\\.')));
    const forced = await browser.go(ui, `/invite/${token}/accept`, { method: 'POST', form: { _csrf: browser.csrf } });
    assert.ok(forced.status >= 400, 'accepting with the wrong account is refused');
    assert.equal(await accessRows(other.email, 'shop'), 0);
    const switched = await browser.go(ui, `/invite/${token}/switch`, { method: 'POST', form: { _csrf: browser.csrf } });
    assert.equal(switched.status, 303);
    assert.equal((await browser.go(ui, '/profile')).status, 303, 'signed out of the device');
    assert.equal((await browser.go(ui, `/invite/${token}`)).status, 303, 'the invitation is valid: it asks to sign in');
  });

  test('two invitations to a new person: the first makes the account, the second only asks to sign in', async () => {
    const first = tokenOf(await invite('shop', 'twice@example.test', ['--name', 'Twice']));
    const second = tokenOf(await invite('pub', 'twice@example.test'));
    const browser = new Browser();
    assert.equal((await acceptAsNew(browser, first)).response.status, 200);
    const next = await new Browser().go(ui, `/invite/${second}`);
    assert.equal(next.status, 303);
    assert.match(next.headers.get('location'), /^\/login\?next=/);
  });

  // -------------------------------------------------------------------------- refusals (A3)

  const authorizeQuery = (id, pkce = pkcePair()) =>
    new URLSearchParams({
      client_id: id,
      redirect_uri: `https://${id}.example.test/cb`,
      state: 'st1',
      code_challenge: pkce.challenge,
      code_challenge_method: 'S256',
    }).toString();

  test('no access goes back to the application, wears its look, and offers another account', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    const response = await browser.go(ui, `/authorize?${authorizeQuery('shop')}`);
    assert.equal(response.status, 403);
    const html = await response.text();
    assert.match(html, /data-page="no-access"/);
    assert.match(html, /data-app="shop"/);
    assert.match(html, /href="https:\/\/shop\.example\.test\/cb\?error=access_denied&amp;state=st1"/);
    assert.match(html, /id="noaccess-switch"/);
    assert.match(html, new RegExp(user.email.replace('.', '\\.')));

    const query = authorizeQuery('shop');
    const params = Object.fromEntries(new URLSearchParams(query));
    const switched = await browser.go(ui, '/authorize/switch', { method: 'POST', form: { _csrf: browser.csrf, ...params } });
    assert.equal(switched.status, 303);
    assert.equal(switched.headers.get('location'), `/login?next=${encodeURIComponent(`/authorize?${new URLSearchParams(params)}`)}`);
    assert.equal((await browser.go(ui, '/profile')).status, 303, 'signed out');
    const wrong = await browser.go(ui, '/authorize/switch', { method: 'POST', form: { _csrf: browser.csrf, ...params, redirect_uri: 'https://evil.example.test/' } });
    assert.equal(wrong.status, 400, 'an unregistered address is not used');
  });

  test('Cancel on the connect page returns to the application with access_denied', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    const html = await (await browser.go(ui, `/authorize?${authorizeQuery('pub')}`)).text();
    assert.match(html, /id="connect-cancel" class="button" href="https:\/\/pub\.example\.test\/cb\?error=access_denied&amp;state=st1"/);
  });

  // -------------------------------------------------------------------- the API (A2, A4)

  async function sidFor(browser, id) {
    const pkce = pkcePair();
    const params = Object.fromEntries(new URLSearchParams(authorizeQuery(id, pkce)));
    let r = await browser.go(ui, `/authorize?${new URLSearchParams(params)}`);
    if (r.status === 200) r = await browser.go(ui, '/authorize/confirm', { method: 'POST', form: { _csrf: browser.csrf, ...params } });
    const code = new URL(r.headers.get('location')).searchParams.get('code');
    const token = await fetch(`${api}/api/v1/token`, {
      method: 'POST',
      headers: { authorization: basic(id, secrets[id]), 'content-type': 'application/json' },
      body: JSON.stringify({ code, code_verifier: pkce.verifier, redirect_uri: params.redirect_uri }),
    });
    return token.json();
  }

  const post = async (id, path, body) =>
    (await fetch(`${api}${path}`, { method: 'POST', headers: { authorization: basic(id, secrets[id]), 'content-type': 'application/json' }, body: JSON.stringify(body) })).json();

  test('emailVerified: a maintainer-given address is verified, a changed one is not', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    const token = await sidFor(browser, 'pub');
    assert.equal(token.user.emailVerified, true);
    await world.auth.changeEmail(user.user.id, `changed-${user.email}`, null);
    const checked = await post('pub', '/api/v1/session/check', { sid: token.sid });
    assert.equal(checked.active, true);
    assert.equal(checked.user.emailVerified, false);
  });

  test('users/check: active, disabled, unlinked, deleted and unknown, and nothing about other applications', async () => {
    const [a, b, c, d, e] = [await newUser(), await newUser(), await newUser(), await newUser(), await newUser()];
    for (const u of [a, b, c, d]) await sidFor(await signedIn(u), 'pub');
    await sidFor(await signedIn(e), 'shop').catch(() => null); // no access: never linked to pub
    await world.admin.userDisable({ email: b.email });
    await world.auth.unlink(c.user.id, 'pub', null);
    await world.admin.userDelete({ email: d.email });
    const stranger = '00000000-0000-4000-8000-000000000000';
    const answer = await post('pub', '/api/v1/users/check', { ids: [a.user.id, b.user.id, c.user.id, d.user.id, e.user.id, stranger, 'not-an-id'] });
    assert.deepEqual(answer.users, {
      [a.user.id]: 'active',
      [b.user.id]: 'disabled',
      [c.user.id]: 'unlinked',
      [d.user.id]: 'deleted',
      [e.user.id]: 'unknown',
      [stranger]: 'unknown',
      'not-an-id': 'unknown',
    });
    const other = await post('shop', '/api/v1/users/check', { ids: [a.user.id, d.user.id] });
    assert.deepEqual(Object.values(other.users), ['unknown', 'unknown']);
    assert.equal((await post('pub', '/api/v1/users/check', { ids: Array.from({ length: 101 }, () => stranger) })).error, 'invalid_request');
    // Connecting again forgets the trace.
    await sidFor(await signedIn(c, { step: 1 }), 'pub');
    assert.equal((await post('pub', '/api/v1/users/check', { ids: [c.user.id] })).users[c.user.id], 'active');
  });

  // ----------------------------------------------------------- the way back (A5) and logos (A7)

  test('the profile has a way back to the application', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    const html = await (await browser.go(ui, '/profile?client_id=shop')).text();
    assert.match(html, /id="profile-back"/);
    assert.match(html, /href="https:\/\/shop\.example\.test\/start"/);
    const plain = await (await browser.go(ui, '/profile?client_id=pub')).text();
    assert.match(plain, /href="https:\/\/pub\.example\.test"/, 'without a homepage: the application address');
    assert.doesNotMatch(await (await browser.go(ui, '/profile')).text(), /profile-back/);
    assert.doesNotMatch(await (await browser.go(ui, '/profile?client_id=nobody')).text(), /profile-back/);
  });

  test('an SVG logo may use its own inline style; nothing else may', async () => {
    await run(world.admin, ['client', 'brand-set', '--id', 'pub', '--stdin'], {
      meta: {},
      files: {
        'style.css': Buffer.from('body{}').toString('base64'),
        'logo.svg': Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"><style>circle{fill:red}</style><circle r="4"/></svg>').toString('base64'),
      },
    });
    const svg = await new Browser().go(ui, '/brand/pub/logo.svg');
    assert.equal(svg.status, 200);
    assert.equal(svg.headers.get('content-security-policy'), "default-src 'none'; style-src 'unsafe-inline'; sandbox");
    const css = await new Browser().go(ui, '/brand/pub/style.css');
    assert.equal(css.headers.get('content-security-policy'), "default-src 'none'; sandbox");
  });

  test('the profile: the device buttons are clean, the password is asked twice, the phone is changed', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    const html = await (await browser.go(ui, '/profile')).text();
    assert.doesNotMatch(html, />\s*button-primary\s*</, 'no stray class name shows as text');
    assert.match(html, /<div class="button-row button-row-start">/);
    assert.match(html, /name="password2"/);
    assert.match(html, /href="\/profile\/totp">Change phone</);
    const mismatch = await browser.go(ui, '/profile/password', {
      method: 'POST',
      form: { _csrf: browser.csrf, password: `${PASSWORD}a`, password2: `${PASSWORD}b`, current_password: PASSWORD, current_code: '000000' },
    });
    assert.match(await mismatch.text(), /The two passwords do not match/);
  });

  // ------------------------------------------------------------------------ deleting an account

  const deleteForm = (browser, user, extra = {}) =>
    browser.go(ui, '/profile/delete', {
      method: 'POST',
      form: { _csrf: browser.csrf, confirm_email: user.email, current_password: PASSWORD, current_code: currentCode(world, user.secret, 1), ...extra },
    });

  test('a person deletes their own account: checks first, then everything goes and the apps learn it', async () => {
    const user = await newUser();
    const browser = await signedIn(user);
    await sidFor(browser, 'pub');
    const html = await (await browser.go(ui, '/profile')).text();
    assert.match(html, /id="profile-delete"/);
    assert.match(html, /name="confirm_email"/);
    const wrongAddress = await deleteForm(browser, user, { confirm_email: 'other@example.test' });
    assert.equal(wrongAddress.status, 400);
    assert.match(await wrongAddress.text(), /The e-mail address does not match/);
    const wrongPassword = await deleteForm(browser, user, { current_password: 'nope' });
    assert.equal(wrongPassword.status, 400);
    assert.equal((await world.pool.query('SELECT 1 FROM users WHERE id = $1', [user.user.id])).rowCount, 1);
    const done = await deleteForm(browser, user);
    assert.equal(done.status, 200);
    assert.match(await done.text(), /data-page="account-deleted"/);
    assert.equal((await world.pool.query('SELECT 1 FROM users WHERE id = $1', [user.user.id])).rowCount, 0);
    assert.equal((await browser.go(ui, '/profile')).status, 303, 'signed out');
    assert.equal((await post('pub', '/api/v1/users/check', { ids: [user.user.id] })).users[user.user.id], 'deleted');
  });

  test('the last administrator stays, by the profile and by the tool; another admin may go', async () => {
    const first = await readyUser(world, { email: 'boss1@example.test', name: 'Boss', admin: true });
    await assert.rejects(() => world.admin.userDelete({ email: first.email }), /last administrator/);
    const browser = await signedIn(first);
    const refused = await deleteForm(browser, first);
    assert.equal(refused.status, 400);
    assert.match(await refused.text(), /last administrator/);
    const second = await readyUser(world, { email: 'boss2@example.test', name: 'Boss 2', admin: true });
    await world.admin.userDelete({ email: second.email });
    assert.equal((await world.pool.query('SELECT 1 FROM users WHERE id = $1', [first.user.id])).rowCount, 1);
  });

  test('the service has its own logo: the tab icon and the central pages; an application page keeps its own look', async () => {
    const plain = await (await new Browser().go(ui, '/login')).text();
    assert.match(plain, /<link rel="icon" type="image\/svg\+xml" href="\/static\/logo.svg">/);
    assert.match(plain, /<img id="auth-logo"/);
    const svg = await new Browser().go(ui, '/static/logo.svg');
    assert.equal(svg.status, 200);
    assert.equal(svg.headers.get('content-type'), 'image/svg+xml');
    assert.match(await svg.text(), /^<svg /);
    const pkce = pkcePair();
    const branded = await (await new Browser().go(ui, `/login?next=${encodeURIComponent(`/authorize?${authorizeQuery('shop', pkce)}`)}`)).text();
    assert.match(branded, /data-app="shop"/);
    assert.doesNotMatch(branded, /id="auth-logo"/);
  });
});
