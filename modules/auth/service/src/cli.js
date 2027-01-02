// The command line of the maintainer's tools: words and options to the functions of ``Admin``.

import { AuthError } from './auth.js';

const FLAGS = new Set(['admin', 'password', 'totp', 'new-secret', 'stdin']);
const LISTS = new Set(['redirect', 'logout-redirect']);

export function parseArgs(argv) {
  const words = [];
  const options = {};
  for (let i = 0; i < argv.length; i += 1) {
    const word = argv[i];
    if (!word.startsWith('--')) {
      words.push(word);
      continue;
    }
    const name = word.slice(2);
    if (FLAGS.has(name)) {
      options[name] = true;
    } else if (LISTS.has(name)) {
      (options[name] ??= []).push(argv[(i += 1)]);
    } else {
      options[name] = argv[(i += 1)];
    }
  }
  return { words, options };
}

/** ``input``: the JSON read from stdin (for the commands that take files). */
export async function run(admin, argv, input = null) {
  const { words, options } = parseArgs(argv);
  const [group, command] = words;
  const key = `${group} ${command ?? ''}`.trim();
  const table = {
    status: () => admin.status(),
    'user add': () => admin.userAdd({ email: options.email, name: options.name, admin: options.admin, app: options.app }),
    'user list': () => admin.userList(),
    'user show': () => admin.userShow({ email: options.email }),
    'user reset': () => admin.userReset({ email: options.email, password: options.password, totp: options.totp, app: options.app }),
    'user disable': () => admin.userDisable({ email: options.email }),
    'user enable': () => admin.userEnable({ email: options.email }),
    'user unlock': () => admin.userUnlock({ email: options.email }),
    'user delete': () => admin.userDelete({ email: options.email }),
    'invite add': () => admin.inviteAdd({ client: options.client, email: options.email, name: options.name }),
    'invite renew': () => admin.inviteRenew({ client: options.client, email: options.email, name: options.name }),
    'invite revoke': () => admin.inviteRevoke({ client: options.client, email: options.email }),
    'invite list': () => admin.inviteList({ client: options.client }),
    'access grant': () => admin.accessGrant({ client: options.client, email: options.email }),
    'access revoke': () => admin.accessRevoke({ client: options.client, email: options.email }),
    'client add': () =>
      admin.clientAdd({
        id: options.id,
        display: options.display,
        redirects: options.redirect,
        logoutRedirects: options['logout-redirect'] ?? [],
        access: options.access,
        source: 'external',
      }),
    'client upsert': () =>
      admin.clientUpsert({
        id: options.id,
        display: options.display,
        redirects: options.redirect,
        access: options.access,
        source: options.source,
        newSecret: options['new-secret'],
        logoutRedirects: options['logout-redirect'] ?? null,
      }),
    'client logout-set': () => admin.clientLogoutSet({ id: options.id, logoutRedirects: options['logout-redirect'] ?? [] }),
    'client brand-set': () => admin.clientBrandSet({ id: options.id, input }),
    'client brand-show': () => admin.clientBrandShow({ id: options.id }),
    'client brand-reset': () => admin.clientBrandReset({ id: options.id }),
    'client brand-check': () => admin.brandCheck({ input }),
    'client list': () => admin.clientList(),
    'client show': () => admin.clientShow({ id: options.id }),
    'client rotate': () => admin.clientRotate({ id: options.id }),
    'client disable': () => admin.clientDisable({ id: options.id }),
    'client remove': () => admin.clientRemove({ id: options.id }),
    'rotate-key': () => admin.rotateKey(),
  };
  const action = table[key];
  if (!action) throw new AuthError(`Unknown command: ${key}`, 'usage');
  return action();
}

