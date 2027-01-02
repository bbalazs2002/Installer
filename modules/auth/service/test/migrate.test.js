import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import pg from 'pg';
import { createPool, migrate, migrationFiles } from '../src/db.js';
import { ADMIN_URL, haveDatabase } from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';

test('a database of the first release is brought forward without losing anything', { skip }, async () => {
  const name = `auth_mig_${crypto.randomBytes(6).toString('hex')}`;
  const root = new pg.Client({ connectionString: ADMIN_URL });
  await root.connect();
  await root.query(`CREATE DATABASE ${name}`);
  const url = new URL(ADMIN_URL);
  url.pathname = `/${name}`;
  const pool = createPool(url.toString());
  const first = fs.mkdtempSync(path.join(os.tmpdir(), 'auth-mig-'));
  try {
    assert.deepEqual(migrationFiles().slice(0, 2), ['001_init.sql', '002_brand.sql']);
    const real = new URL('../migrations/', import.meta.url);
    fs.copyFileSync(new URL('001_init.sql', real), path.join(first, '001_init.sql'));
    assert.deepEqual(await migrate(pool, first), ['001_init.sql']);
    const user = await pool.query("INSERT INTO users (email, name) VALUES ('a@example.test', 'A') RETURNING id");
    await pool.query(
      `INSERT INTO clients (id, display_name, secret_hash, redirect_uris, access, source)
       VALUES ('old', 'Old', 'x', '{https://o.example.test/cb}', 'all', 'external')`,
    );
    await pool.query(
      `INSERT INTO setup_tokens (token_hash, user_id, purpose, expires_at) VALUES ('t', $1, 'invite', now() + interval '1 day')`,
      [user.rows[0].id],
    );

    assert.deepEqual(await migrate(pool), ['002_brand.sql', '003_invitations.sql']);
    const client = (await pool.query("SELECT * FROM clients WHERE id = 'old'")).rows[0];
    assert.equal(client.display_name, 'Old');
    assert.deepEqual(client.brand, {});
    assert.deepEqual(client.logout_redirect_uris, []);
    assert.equal((await pool.query("SELECT client_id FROM setup_tokens WHERE token_hash = 't'")).rows[0].client_id, null);
    assert.deepEqual(await migrate(pool), [], 'a second run does nothing');
  } finally {
    await pool.end();
    fs.rmSync(first, { recursive: true, force: true });
    await root.query(`DROP DATABASE IF EXISTS ${name} WITH (FORCE)`);
    await root.end();
  }
});
