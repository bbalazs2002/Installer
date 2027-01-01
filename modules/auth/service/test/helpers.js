// A real PostgreSQL for the tests: every test file gets a database of its own. Set
// TEST_DATABASE_URL (a superuser URL such as postgres://postgres:test@127.0.0.1:55432/postgres);
// without it the tests that need a database are skipped.

import crypto from 'node:crypto';
import pg from 'pg';
import { Admin } from '../src/admin.js';
import { Auth } from '../src/auth.js';
import { loadConfig } from '../src/config.js';
import { Hasher, SecretBox, totpCode, totpStep, pkceChallenge, randomToken } from '../src/crypto.js';
import { createPool, migrate } from '../src/db.js';

export const ADMIN_URL = process.env.TEST_DATABASE_URL;
export const haveDatabase = Boolean(ADMIN_URL);

// Cheap hashes: the real parameters take 64 MiB and a fifth of a second each.
export const FAST_HASH = { algorithm: 2, memoryCost: 1024, timeCost: 1, parallelism: 1 };

export class Clock {
  constructor(start = '2027-01-01T10:00:00Z') {
    this.ms = new Date(start).getTime();
  }

  now = () => new Date(this.ms);

  advance(ms) {
    this.ms += ms;
  }
}

export function testEnv(extra = {}) {
  return {
    PUBLIC_URL: 'https://auth.example.test',
    DATABASE_URL: 'postgres://unused',
    TOTP_KEY: SecretBox.newKey(),
    TRUSTED_PROXIES: '127.0.0.1',
    ...extra,
  };
}

export async function makeWorld(envExtra = {}, { real = false } = {}) {
  const name = `auth_test_${crypto.randomBytes(6).toString('hex')}`;
  const root = new pg.Client({ connectionString: ADMIN_URL });
  await root.connect();
  await root.query(`CREATE DATABASE ${name}`);
  await root.end();
  const url = new URL(ADMIN_URL);
  url.pathname = `/${name}`;
  const env = testEnv({ DATABASE_URL: url.toString(), ...envExtra });
  const config = loadConfig(env);
  const pool = createPool(config.databaseUrl);
  await migrate(pool);
  const clock = real ? { now: () => new Date(), advance() {} } : new Clock();
  const box = new SecretBox({ current: config.totpKey, previous: config.totpKeyPrevious });
  const auth = new Auth({
    pool,
    config,
    box,
    hasher: new Hasher({ params: FAST_HASH }),
    now: clock.now,
  });
  return {
    auth,
    admin: new Admin(auth),
    pool,
    clock,
    config,
    box,
    env,
    async close() {
      await pool.end();
      const cleanup = new pg.Client({ connectionString: ADMIN_URL });
      await cleanup.connect();
      await cleanup.query(`DROP DATABASE IF EXISTS ${name} WITH (FORCE)`);
      await cleanup.end();
    },
  };
}

export const PASSWORD = 'correct horse battery staple';

/** An account that is ready to log in; returns what a test needs about it. */
export async function readyUser(world, { email = 'anna@example.test', name = 'Anna', admin = false } = {}) {
  const made = await world.auth.createUser({ email, name, isAdmin: admin });
  const token = made.token;
  const secret = world.auth.newSetupSecret();
  const tag = world.auth.setupTag(token, secret);
  const code = totpCode(secret, totpStep(world.clock.now().getTime()));
  const done = await world.auth.completeSetup(token, {
    password: PASSWORD,
    password2: PASSWORD,
    secret,
    tag,
    code,
  });
  // The step of the setup code is used up; the next login needs a later one.
  world.clock.advance(31_000);
  return { user: made.user, secret, recoveryCodes: done.recoveryCodes, email: made.user.email };
}

export function currentCode(world, secret, offsetSteps = 0) {
  return totpCode(secret, totpStep(world.clock.now().getTime()) + offsetSteps);
}

export function pkcePair() {
  const verifier = randomToken(32);
  return { verifier, challenge: pkceChallenge(verifier) };
}

export function basic(id, secret) {
  return `Basic ${Buffer.from(`${id}:${secret}`).toString('base64')}`;
}
