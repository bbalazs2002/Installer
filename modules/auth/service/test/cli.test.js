import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { parseArgs, run } from '../src/cli.js';
import { VERSION } from '../src/config.js';
import { haveDatabase, makeWorld } from './helpers.js';

const skip = !haveDatabase && 'TEST_DATABASE_URL is not set';
let world;
before(async () => {
  if (haveDatabase) world = await makeWorld();
});
after(async () => world?.close());

describe('parseArgs', () => {
  test('words, options, flags and repeated lists', () => {
    const parsed = parseArgs(['client', 'add', '--id', 'x', '--redirect', 'a', '--redirect', 'b', '--admin']);
    assert.deepEqual(parsed.words, ['client', 'add']);
    assert.deepEqual(parsed.options, { id: 'x', redirect: ['a', 'b'], admin: true });
  });
});

describe('admin commands', { skip }, () => {
  const go = (...argv) => run(world.admin, argv);

  test('users', async () => {
    const added = await go('user', 'add', '--email', 'Cli@Example.test', '--name', 'Cli');
    assert.equal(added.user.email, 'cli@example.test');
    assert.match(added.link, /\/setup\//);
    assert.equal((await go('user', 'list')).users.length, 1);
    assert.equal((await go('user', 'show', '--email', 'cli@example.test')).user.locked, undefined);
    await go('user', 'disable', '--email', 'cli@example.test');
    assert.equal((await go('user', 'list')).users[0].disabled, true);
    await go('user', 'enable', '--email', 'cli@example.test');
    const reset = await go('user', 'reset', '--email', 'cli@example.test', '--password');
    assert.match(reset.link, /\/setup\//);
    await assert.rejects(go('user', 'show', '--email', 'nobody@example.test'), (e) => e.code === 'no_user');
    await go('user', 'delete', '--email', 'cli@example.test');
    assert.equal((await go('user', 'list')).users.length, 0);
  });

  test('clients and access', async () => {
    const added = await go('client', 'add', '--id', 'tool', '--display', 'Tool', '--redirect', 'https://t.example.test/cb', '--access', 'listed');
    assert.ok(added.secret);
    await go('user', 'add', '--email', 'g@example.test', '--name', 'G');
    await go('access', 'grant', '--client', 'tool', '--email', 'g@example.test');
    assert.deepEqual((await go('client', 'show', '--id', 'tool')).client.granted, ['g@example.test']);
    await go('access', 'revoke', '--client', 'tool', '--email', 'g@example.test');
    assert.notEqual((await go('client', 'rotate', '--id', 'tool')).secret, added.secret);
    const up = await go('client', 'upsert', '--id', 'app1', '--display', 'A', '--redirect', 'https://a.example.test/cb', '--source', 'managed:app1');
    assert.equal(up.created, true);
    assert.equal((await go('client', 'list')).clients.length, 2);
    await go('client', 'remove', '--id', 'tool');
    await assert.rejects(go('client', 'show', '--id', 'tool'), (e) => e.code === 'no_client');
  });

  test('status, rotate-key and unknown commands', async () => {
    assert.equal((await go('status')).version, VERSION);
    assert.equal((await go('rotate-key')).updated, 0);
    await assert.rejects(go('nonsense'), (e) => e.code === 'usage');
  });
});
