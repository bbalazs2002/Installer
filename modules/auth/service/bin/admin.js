#!/usr/bin/env node
// ``node bin/admin.js <group> <command> [--option value ...]``: prints one JSON object.
// ``{"ok": true, ...}`` or ``{"ok": false, "error": "...", "code": "..."}`` with exit status 1.

import { Admin } from '../src/admin.js';
import { Auth, AuthError } from '../src/auth.js';
import { run } from '../src/cli.js';
import { loadConfig } from '../src/config.js';
import { Hasher, SecretBox } from '../src/crypto.js';
import { createPool, migrate } from '../src/db.js';

async function main() {
  let pool;
  try {
    const config = loadConfig();
    pool = createPool(config.databaseUrl, { max: 1 });
    await migrate(pool);
    const auth = new Auth({
      pool,
      config,
      box: new SecretBox({ current: config.totpKey, previous: config.totpKeyPrevious }),
      hasher: new Hasher({ limit: 1 }),
    });
    const argv = process.argv.slice(2);
    let input = null;
    if (argv.includes('--stdin')) {
      const chunks = [];
      for await (const chunk of process.stdin) chunks.push(chunk);
      try {
        input = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
      } catch {
        throw new AuthError('The input is not valid JSON.', 'usage');
      }
    }
    const result = await run(new Admin(auth), argv, input);
    process.stdout.write(`${JSON.stringify({ ok: true, ...result })}\n`);
  } catch (error) {
    const known = error instanceof AuthError;
    process.stdout.write(
      `${JSON.stringify({ ok: false, error: known ? error.message : 'The command failed.', code: known ? error.code : 'internal' })}\n`,
    );
    if (!known) process.stderr.write(`${error.stack ?? error}\n`);
    process.exitCode = 1;
  } finally {
    await pool?.end();
  }
}

await main();
