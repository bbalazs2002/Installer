import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { AuthError } from '../src/auth.js';
import { SecretBox, totpCode, totpStep } from '../src/crypto.js';
import { basic, currentCode, haveDatabase, makeWorld, PASSWORD, pkcePair, readyUser } from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';
let world;

before(async () => {
  if (haveDatabase) world = await makeWorld();
});
after(async () => world?.close());

async function freshUser(email) {
  return readyUser(world, { email });
}

async function loginOf(u, extra = {}) {
  return world.auth.login({
    email: u.email,
    password: PASSWORD,
    code: currentCode(world, u.secret),
    ip: '10.0.0.1',
    userAgent: 'Mozilla/5.0 (X11; Linux x86_64) Firefox/130.0',
    ...extra,
  });
}

describe('setup', { skip }, () => {
  test('an invite gives a password, an authenticator and ten recovery codes', async () => {
    const u = await freshUser('setup1@example.test');
    assert.equal(u.recoveryCodes.length, 10);
    const row = await world.auth.one('SELECT count(*)::int AS n FROM recovery_codes WHERE user_id = $1', [u.user.id]);
    assert.equal(row.n, 10);
    const stored = await world.auth.one('SELECT secret_enc FROM totp WHERE user_id = $1', [u.user.id]);
    assert.ok(!stored.secret_enc.includes(u.secret), 'the secret is stored encrypted');
  });

  test('a link works once', async () => {
    const made = await world.auth.createUser({ email: 'once@example.test', name: 'Once' });
    const secret = world.auth.newSetupSecret();
    const form = {
      password: PASSWORD,
      password2: PASSWORD,
      secret,
      tag: world.auth.setupTag(made.token, secret),
      code: totpCode(secret, totpStep(world.clock.now().getTime())),
    };
    await world.auth.completeSetup(made.token, form);
    await assert.rejects(world.auth.completeSetup(made.token, form), (e) => e.code === 'expired');
  });

  test('the link expires', async () => {
    const made = await world.auth.createUser({ email: 'late@example.test', name: 'Late' });
    world.clock.advance(73 * 3600 * 1000);
    assert.equal(await world.auth.findSetup(made.token), null);
  });

  test('a short password, the e-mail address as password and a wrong code are refused', async () => {
    const made = await world.auth.createUser({ email: 'weak@example.test', name: 'Weak' });
    const secret = world.auth.newSetupSecret();
    const tag = world.auth.setupTag(made.token, secret);
    const code = totpCode(secret, totpStep(world.clock.now().getTime()));
    const base = { secret, tag, code };
    await assert.rejects(
      world.auth.completeSetup(made.token, { ...base, password: 'short', password2: 'short' }),
      (e) => e.code === 'bad_password',
    );
    await assert.rejects(
      world.auth.completeSetup(made.token, { ...base, password: 'weak@example.test', password2: 'weak@example.test' }),
      (e) => e.code === 'bad_password',
    );
    await assert.rejects(
      world.auth.completeSetup(made.token, { ...base, password: PASSWORD, password2: 'another one entirely' }),
      (e) => e.code === 'bad_password',
    );
    await assert.rejects(
      world.auth.completeSetup(made.token, { ...base, password: PASSWORD, password2: PASSWORD, code: '000000' }),
      (e) => e.code === 'bad_code',
    );
    await assert.rejects(
      world.auth.completeSetup(made.token, { ...base, tag: 'forged', password: PASSWORD, password2: PASSWORD }),
      (e) => e.code === 'expired',
    );
  });

  test('the e-mail address is normalised and unique', async () => {
    await world.auth.createUser({ email: '  Norm@Example.TEST ', name: 'N' });
    await assert.rejects(world.auth.createUser({ email: 'norm@example.test', name: 'N2' }), (e) => e.code === 'exists');
    await assert.rejects(world.auth.createUser({ email: 'not an address', name: 'N' }), (e) => e.code === 'bad_email');
  });
});

describe('login', { skip }, () => {
  test('the pre-check and the login with a code', async () => {
    const u = await freshUser('login1@example.test');
    assert.deepEqual(await world.auth.loginCheck({ email: u.email, password: PASSWORD, ip: '10.0.0.2' }), { ok: true });
    const result = await loginOf(u);
    assert.equal(result.ok, true);
    const session = await world.auth.findDeviceSession(result.token);
    assert.equal(session.user_id, u.user.id);
  });

  test('a wrong password and an unknown account answer the same', async () => {
    const u = await freshUser('login2@example.test');
    const wrong = await world.auth.loginCheck({ email: u.email, password: 'x'.repeat(14), ip: '10.0.1.1' });
    const unknown = await world.auth.loginCheck({ email: 'nobody@example.test', password: PASSWORD, ip: '10.0.1.2' });
    assert.deepEqual(wrong, { ok: false });
    assert.deepEqual(unknown, { ok: false });
  });

  test('the login checks everything again, whatever the pre-check said', async () => {
    const u = await freshUser('login3@example.test');
    const result = await world.auth.login({ email: u.email, password: PASSWORD, code: '000000', ip: '10.0.2.1' });
    assert.deepEqual(result, { ok: false });
    const none = await world.auth.login({ email: u.email, password: PASSWORD, ip: '10.0.2.1' });
    assert.equal(none.ok, false);
  });

  test('five failures lock the account until the maintainer unlocks it', async () => {
    const u = await freshUser('lock1@example.test');
    for (let i = 0; i < 5; i += 1) {
      await world.auth.loginCheck({ email: u.email, password: `wrong password ${i}`, ip: `10.1.0.${i}` });
    }
    assert.ok((await world.auth.getUser(u.user.id)).locked_at);
    // Even the right password and a right code do not help now, from any address.
    const blocked = await loginOf(u, { ip: '10.1.9.9' });
    assert.equal(blocked.ok, false);
    assert.deepEqual(
      await world.auth.loginCheck({ email: u.email, password: PASSWORD, ip: '10.1.9.9' }),
      { ok: false },
    );
    await world.admin.userUnlock({ email: u.email });
    assert.equal((await loginOf(u, { ip: '10.1.9.9' })).ok, true);
  });

  test('a successful pre-check does not reset the counter; only a full login does', async () => {
    const u = await freshUser('lock2@example.test');
    for (let i = 0; i < 4; i += 1) {
      await world.auth.loginCheck({ email: u.email, password: `wrong password ${i}`, ip: `10.2.0.${i}` });
      await world.auth.loginCheck({ email: u.email, password: PASSWORD, ip: `10.2.1.${i}` });
    }
    assert.equal(await world.auth.failuresOf(u.user.id), 4);
    await world.auth.loginCheck({ email: u.email, password: 'one more wrong one', ip: '10.2.2.1' });
    assert.ok((await world.auth.getUser(u.user.id)).locked_at);

    const v = await freshUser('lock3@example.test');
    for (let i = 0; i < 4; i += 1) {
      await world.auth.loginCheck({ email: v.email, password: `wrong password ${i}`, ip: `10.2.3.${i}` });
    }
    assert.equal((await loginOf(v, { ip: '10.2.4.1' })).ok, true);
    assert.equal(await world.auth.failuresOf(v.user.id), 0);
  });

  test('a right password with a wrong code counts as a failure', async () => {
    const u = await freshUser('lock4@example.test');
    for (let i = 0; i < 5; i += 1) {
      await world.auth.login({ email: u.email, password: PASSWORD, code: '000000', ip: `10.3.0.${i}` });
    }
    assert.ok((await world.auth.getUser(u.user.id)).locked_at);
  });

  test('an address that fails too often is blocked for a while, not for good', async () => {
    for (let i = 0; i < 5; i += 1) {
      await world.auth.loginCheck({ email: `ghost${i}@example.test`, password: 'whatever it is', ip: '10.4.0.1' });
    }
    const u = await freshUser('ipblock@example.test');
    assert.deepEqual(await world.auth.loginCheck({ email: u.email, password: PASSWORD, ip: '10.4.0.1' }), {
      ok: false,
      blocked: true,
    });
    world.clock.advance(16 * 60 * 1000);
    assert.deepEqual(await world.auth.loginCheck({ email: u.email, password: PASSWORD, ip: '10.4.0.1' }), { ok: true });
  });

  test('a code works once (replay), the next step works', async () => {
    const u = await freshUser('replay@example.test');
    const code = currentCode(world, u.secret);
    assert.equal((await loginOf(u, { code })).ok, true);
    assert.equal((await loginOf(u, { code })).ok, false, 'the same code again');
    world.clock.advance(30_000);
    assert.equal((await loginOf(u)).ok, true);
  });

  test('a recovery code works once', async () => {
    const u = await freshUser('recovery@example.test');
    const [first] = u.recoveryCodes;
    assert.equal((await world.auth.login({ email: u.email, password: PASSWORD, recovery: first, ip: '10.5.0.1' })).ok, true);
    assert.equal((await world.auth.login({ email: u.email, password: PASSWORD, recovery: first, ip: '10.5.0.1' })).ok, false);
  });

  test('a disabled account cannot log in', async () => {
    const u = await freshUser('off@example.test');
    await world.admin.userDisable({ email: u.email });
    assert.equal((await loginOf(u, { ip: '10.6.0.1' })).ok, false);
    await world.admin.userEnable({ email: u.email });
    assert.equal((await loginOf(u, { ip: '10.6.0.1' })).ok, true);
  });
});

describe('device sessions', { skip }, () => {
  test('the idle limit moves with activity, the absolute limit does not', async () => {
    const u = await freshUser('idle@example.test');
    const { token } = await loginOf(u, { ip: '10.7.0.1' });
    world.clock.advance(10 * 86400_000);
    let session = await world.auth.findDeviceSession(token);
    assert.ok(session);
    await world.auth.touchDeviceSession(session);
    world.clock.advance(10 * 86400_000);
    session = await world.auth.findDeviceSession(token);
    assert.ok(session, 'activity extended the idle limit');
    for (let i = 0; i < 8; i += 1) {
      world.clock.advance(10 * 86400_000);
      session = await world.auth.findDeviceSession(token);
      if (!session) break;
      await world.auth.touchDeviceSession(session);
    }
    assert.equal(await world.auth.findDeviceSession(token), null, 'after 90 days the login is needed again');
  });

  test('idle for 14 days ends the session', async () => {
    const u = await freshUser('idle2@example.test');
    const { token } = await loginOf(u, { ip: '10.7.1.1' });
    world.clock.advance(15 * 86400_000);
    assert.equal(await world.auth.findDeviceSession(token), null);
  });
});

// ----------------------------------------------------------------------- the code flow

async function clientWorld(access = 'all') {
  const id = `app${Math.random().toString(16).slice(2, 8)}`;
  const { secret } = await world.admin.clientAdd({
    id,
    display: 'Test app',
    redirects: ['https://app.example.test/auth/callback'],
    access,
  });
  return { id, secret, client: await world.auth.authenticateClient(basic(id, secret)) };
}

async function signedIn(email) {
  const u = await freshUser(email);
  const login = await loginOf(u, { ip: '10.8.0.1' });
  const device = await world.auth.findDeviceSession(login.token);
  return { u, login, device };
}

async function codeFor(client, device, pkce = pkcePair(), redirect = 'https://app.example.test/auth/callback') {
  await world.auth.link(device.user_id, client.id, '10.8.0.1');
  const params = { redirect_uri: redirect, code_challenge: pkce.challenge };
  const code = await world.auth.issueCode({ client, device, params });
  return { code, pkce, redirect };
}

describe('authorize and token', { skip }, () => {
  test('the parameters are checked: client, exact redirect, state, S256', async () => {
    const { id } = await clientWorld();
    const good = {
      client_id: id,
      redirect_uri: 'https://app.example.test/auth/callback',
      state: 's',
      code_challenge: pkcePair().challenge,
      code_challenge_method: 'S256',
    };
    assert.ok((await world.auth.checkAuthorize(good)).client);
    for (const bad of [
      { client_id: 'nope' },
      { redirect_uri: 'https://evil.example.test/cb' },
      { redirect_uri: 'https://app.example.test/auth/callback/' },
      { state: '' },
      { state: 'x'.repeat(513) },
      { code_challenge_method: 'plain' },
      { code_challenge: 'short' },
    ]) {
      assert.ok((await world.auth.checkAuthorize({ ...good, ...bad })).error, JSON.stringify(bad));
    }
  });

  test('a code becomes a session once, with the right verifier and redirect', async () => {
    const { client } = await clientWorld();
    const { device } = await signedIn('flow1@example.test');
    const { code, pkce, redirect } = await codeFor(client, device);
    const token = await world.auth.exchangeCode(client, { code, code_verifier: pkce.verifier, redirect_uri: redirect });
    assert.ok(token.sid);
    assert.equal(token.user.email, 'flow1@example.test');
    assert.equal(token.checkAfter, 60);
    assert.deepEqual(Object.keys(token.user).sort(), ['email', 'emailVerified', 'id', 'name']);
  });

  test('a wrong verifier, a wrong redirect and an expired code are refused', async () => {
    const { client } = await clientWorld();
    const { device } = await signedIn('flow2@example.test');
    for (const [verifier, redirect, wait] of [
      [pkcePair().verifier, undefined, 0],
      [undefined, 'https://app.example.test/other', 0],
      [undefined, undefined, 61_000],
    ]) {
      const made = await codeFor(client, device);
      world.clock.advance(wait);
      await assert.rejects(
        world.auth.exchangeCode(client, {
          code: made.code,
          code_verifier: verifier ?? made.pkce.verifier,
          redirect_uri: redirect ?? made.redirect,
        }),
        (e) => e.code === 'invalid_grant',
      );
    }
  });

  test('a code of another client is refused', async () => {
    const a = await clientWorld();
    const b = await clientWorld();
    const { device } = await signedIn('flow3@example.test');
    const { code, pkce, redirect } = await codeFor(a.client, device);
    await assert.rejects(
      world.auth.exchangeCode(b.client, { code, code_verifier: pkce.verifier, redirect_uri: redirect }),
      (e) => e.code === 'invalid_grant',
    );
  });

  test('redeeming a code twice ends the session it made', async () => {
    const { client } = await clientWorld();
    const { device } = await signedIn('flow4@example.test');
    const { code, pkce, redirect } = await codeFor(client, device);
    const args = { code, code_verifier: pkce.verifier, redirect_uri: redirect };
    const first = await world.auth.exchangeCode(client, args);
    assert.equal((await world.auth.checkSession(client, first.sid)).active, true);
    await assert.rejects(world.auth.exchangeCode(client, args), (e) => e.code === 'invalid_grant');
    assert.equal((await world.auth.checkSession(client, first.sid)).active, false);
  });
});

describe('session checks', { skip }, () => {
  async function session(email, access = 'all') {
    const c = await clientWorld(access);
    const s = await signedIn(email);
    if (access === 'listed') await world.admin.accessGrant({ client: c.id, email });
    const { code, pkce, redirect } = await codeFor(c.client, s.device);
    const token = await world.auth.exchangeCode(c.client, { code, code_verifier: pkce.verifier, redirect_uri: redirect });
    return { ...c, ...s, sid: token.sid };
  }

  test('active, with the user and when to ask again', async () => {
    const s = await session('check1@example.test');
    const answer = await world.auth.checkSession(s.client, s.sid);
    assert.equal(answer.active, true);
    assert.equal(answer.user.email, 'check1@example.test');
    assert.equal(answer.checkAfter, 60);
  });

  test('another client cannot read a session: it looks as if it did not exist', async () => {
    const s = await session('check2@example.test');
    const other = await clientWorld();
    assert.deepEqual(await world.auth.checkSession(other.client, s.sid), { active: false, reason: 'expired' });
    assert.deepEqual(await world.auth.checkSession(s.client, 'no-such-sid-no-such-sid'), {
      active: false,
      reason: 'expired',
    });
  });

  test('signing out of the application', async () => {
    const s = await session('check3@example.test');
    await world.auth.endSession(s.client, s.sid);
    assert.deepEqual(await world.auth.checkSession(s.client, s.sid), { active: false, reason: 'logout' });
  });

  test('signing out of the device ends its application sessions', async () => {
    const s = await session('check4@example.test');
    await world.auth.logoutDevice(s.device.id, s.device.user_id, '10.0.0.9');
    assert.deepEqual(await world.auth.checkSession(s.client, s.sid), { active: false, reason: 'device_logout' });
    assert.equal(await world.auth.findDeviceSession(s.login.token), null);
  });

  test('breaking the link ends the sessions on every device', async () => {
    const s = await session('check5@example.test');
    await world.auth.unlink(s.device.user_id, s.id, '10.0.0.9');
    assert.deepEqual(await world.auth.checkSession(s.client, s.sid), { active: false, reason: 'unlinked' });
    assert.equal(await world.auth.hasLink(s.device.user_id, s.id), false);
  });

  test('revoked access to a listed client', async () => {
    const s = await session('check6@example.test', 'listed');
    assert.equal((await world.auth.checkSession(s.client, s.sid)).active, true);
    await world.admin.accessRevoke({ client: s.id, email: 'check6@example.test' });
    assert.deepEqual(await world.auth.checkSession(s.client, s.sid), { active: false, reason: 'access_revoked' });
  });

  test('a disabled and a deleted user', async () => {
    const a = await session('check7@example.test');
    await world.admin.userDisable({ email: 'check7@example.test' });
    assert.deepEqual(await world.auth.checkSession(a.client, a.sid), { active: false, reason: 'user_disabled' });
    const b = await session('check8@example.test');
    await world.admin.userDelete({ email: 'check8@example.test' });
    assert.deepEqual(await world.auth.checkSession(b.client, b.sid), { active: false, reason: 'user_deleted' });
  });

  test('the device login expires while the application keeps no check', async () => {
    const s = await session('check9@example.test');
    world.clock.advance(15 * 86400_000);
    assert.deepEqual(await world.auth.checkSession(s.client, s.sid), { active: false, reason: 'expired' });
  });

  test('an application that keeps checking keeps the browser login alive', async () => {
    const s = await session('check10@example.test');
    for (let i = 0; i < 4; i += 1) {
      world.clock.advance(10 * 86400_000);
      assert.equal((await world.auth.checkSession(s.client, s.sid)).active, true, `after ${(i + 1) * 10} days`);
    }
  });
});

describe('clients', { skip }, () => {
  test('the wrong secret five times locks the client for a while', async () => {
    const { id, secret } = await clientWorld();
    for (let i = 0; i < 5; i += 1) assert.equal(await world.auth.authenticateClient(basic(id, 'wrong')), null);
    assert.equal(await world.auth.authenticateClient(basic(id, secret)), null, 'locked');
    world.clock.advance(16 * 60_000);
    assert.ok(await world.auth.authenticateClient(basic(id, secret)));
  });

  test('upsert: a managed client keeps its secret, a re-enabled one gets a new one', async () => {
    const spec = {
      id: 'managed-app',
      display: 'Managed',
      redirects: ['https://m.example.test/auth/callback'],
      access: 'all',
      source: 'managed:managed-app',
    };
    const first = await world.admin.clientUpsert(spec);
    assert.ok(first.created && first.secret);
    const again = await world.admin.clientUpsert({ ...spec, display: 'Managed 2' });
    assert.equal(again.secret, null);
    assert.equal((await world.auth.getClient('managed-app')).display_name, 'Managed 2');
    await world.admin.clientDisable({ id: 'managed-app' });
    assert.equal(await world.auth.authenticateClient(basic('managed-app', first.secret)), null);
    const back = await world.admin.clientUpsert(spec);
    assert.ok(back.secret && back.secret !== first.secret);
    assert.ok(await world.auth.authenticateClient(basic('managed-app', back.secret)));
    const rotated = await world.admin.clientRotate({ id: 'managed-app' });
    assert.equal(await world.auth.authenticateClient(basic('managed-app', back.secret)), null);
    assert.ok(await world.auth.authenticateClient(basic('managed-app', rotated.secret)));
  });

  test('an external client is never taken over by an application of the same name', async () => {
    await world.admin.clientAdd({ id: 'taken', display: 'T', redirects: ['https://t.example.test/cb'] });
    await assert.rejects(
      world.admin.clientUpsert({
        id: 'taken', display: 'T', redirects: ['https://t.example.test/cb'], source: 'managed:taken',
      }),
      (e) => e.code === 'exists',
    );
  });

  test('redirect addresses: https only (plain http only for localhost), no fragments', async () => {
    for (const uri of ['http://evil.example.test/cb', 'https://x.example.test/cb#frag', 'not a url']) {
      await assert.rejects(
        world.admin.clientAdd({ id: 'bad-uri', display: 'B', redirects: [uri] }),
        (e) => e instanceof AuthError,
        uri,
      );
    }
    await world.admin.clientAdd({ id: 'local-ok', display: 'L', redirects: ['http://localhost:3000/cb'] });
  });
});

describe('the key and the maintenance', { skip }, () => {
  test('a key change keeps the secrets readable and rotate-key re-encrypts them', async () => {
    const u = await freshUser('key1@example.test');
    const oldKey = world.env.TOTP_KEY;
    const newKey = SecretBox.newKey();
    const box = new SecretBox({ current: newKey, previous: oldKey });
    world.auth.box = box;
    assert.equal((await loginOf(u, { ip: '10.9.0.1' })).ok, true, 'still readable with the previous key');
    const result = await world.admin.rotateKey();
    assert.ok(result.updated >= 1);
    world.auth.box = new SecretBox({ current: newKey });
    world.clock.advance(31_000);
    assert.equal((await loginOf(u, { ip: '10.9.0.1' })).ok, true, 'readable with the new key alone');
  });

  test('cleanup removes old attempts and ended sessions', async () => {
    world.clock.advance(100 * 86400_000);
    const done = await world.auth.cleanup();
    assert.ok(done.attempts >= 1);
    assert.ok(done.events >= 1);
  });

  test('status', async () => {
    const status = await world.admin.status();
    assert.ok(status.users > 5);
    assert.equal(typeof status.suspiciousSessions, 'number');
  });
});
