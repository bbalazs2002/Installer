import assert from 'node:assert/strict';
import fs from 'node:fs';
import { describe, test } from 'node:test';
import { MIN_PASSWORD } from '../src/auth.js';
import { hungarian, languageOf, translator } from '../src/i18n.js';

const here = (name) => new URL(`../src/${name}`, import.meta.url);

describe('languages', () => {
  test('English is the default, Hungarian is chosen by the cookie, anything else is English', () => {
    assert.equal(languageOf({}), 'en');
    assert.equal(languageOf({ lang: 'hu' }), 'hu');
    assert.equal(languageOf({ lang: 'de' }), 'en');
    assert.equal(translator('en')('Sign in'), 'Sign in');
    assert.equal(translator('hu')('Sign in'), 'Belépés');
    assert.equal(translator('hu')('Welcome, {name}!', { name: 'Ági' }), 'Üdv, Ági!');
    assert.equal(translator('hu')('Not in the table'), 'Not in the table');
  });

  test('every message the service shows to a visitor has a Hungarian text', () => {
    const missing = [];
    for (const file of ['auth.js', 'http.js']) {
      const source = fs.readFileSync(here(file), 'utf8');
      const found = [...source.matchAll(/(?:AuthError|HttpError\(\d+,)\s*\(?\s*'((?:[^'\\]|\\.)*)'/g)].map((m) => m[1]);
      for (const text of found) if (!(text.replace(/\\'/g, "'") in hungarian)) missing.push(text);
    }
    const auth = fs.readFileSync(here('auth.js'), 'utf8');
    for (const m of auth.matchAll(/error: '((?:[^'\\]|\\.)*)'/g)) if (!(m[1] in hungarian)) missing.push(m[1]);
    // Codes and messages of the JSON API are for programs, not for a visitor.
    const forPrograms = new Set([
      'invalid_grant',
      'Invalid JSON.',
      'There is no such client.',
      'There is no such account.',
      // What the maintainer's commands (and the JSON API) answer; no visitor sees them.
      'The name is too long.',
      'The e-mail address is not valid.',
      'The account is disabled; enable it first.',
      'There is already a pending invitation for this address; renew it.',
      'There is no pending invitation for this address.',
      'The invitation is not for this account, or it has expired.',
      'At most 100 ids.',
    ]);
    assert.deepEqual(missing.filter((text) => !forPrograms.has(text)), []);
  });

  test('the password rule is in the Hungarian table with its real number', () => {
    assert.ok(`The password must be at least ${MIN_PASSWORD} characters long.` in hungarian);
  });

  test('the service source has no Hungarian text outside the table', () => {
    for (const file of ['auth.js', 'admin.js', 'http.js', 'main.js', 'pages.js', 'ui.js', 'cli.js', 'config.js']) {
      assert.doesNotMatch(fs.readFileSync(here(file), 'utf8'), /[áéíóöőúüűÁÉÍÓÖŐÚÜŰ]/, file);
    }
  });
});
