// The maintainer's tools (spec 3.1, D3): there is no admin endpoint and no admin token. The
// installer runs ``docker exec installer-auth node bin/admin.js ...`` and reads the JSON the
// command prints. The same functions are used by the tests.

import { transaction } from './db.js';
import { AuthError, normalizeEmail } from './auth.js';
import { randomToken, sha256 } from './crypto.js';
import { checkFiles, checkMeta } from './brand.js';
import { VERSION } from './config.js';

const CLIENT_ID = /^[a-z][a-z0-9-]{0,40}$/;

function iso(value) {
  return value ? new Date(value).toISOString() : null;
}

export class Admin {
  constructor(auth) {
    this.auth = auth;
    this.pool = auth.pool;
  }

  async #user(email) {
    const user = await this.auth.findUserByEmail(email);
    if (!user) throw new AuthError('There is no such user.', 'no_user');
    return user;
  }

  async #client(id) {
    const client = await this.auth.getClient(id);
    if (!client) throw new AuthError('There is no such client.', 'no_client');
    return client;
  }

  // ------------------------------------------------------------------------------ overview

  async status() {
    const one = (sql) => this.auth.one(sql).then((r) => r.n);
    return {
      version: VERSION,
      users: await one('SELECT count(*)::int AS n FROM users'),
      admins: await one('SELECT count(*)::int AS n FROM users WHERE is_admin'),
      locked: await one('SELECT count(*)::int AS n FROM users WHERE locked_at IS NOT NULL'),
      clients: await one('SELECT count(*)::int AS n FROM clients'),
      deviceSessions: await one(
        'SELECT count(*)::int AS n FROM device_sessions WHERE revoked_at IS NULL AND expires_at > now()',
      ),
      // The service logs every login; a session without the event was not made by it.
      suspiciousSessions: await one(
        `SELECT count(*)::int AS n FROM device_sessions s
          WHERE s.revoked_at IS NULL AND s.expires_at > now()
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.user_id = s.user_id AND e.type = 'login'
                              AND e.at BETWEEN s.created_at - interval '1 minute' AND s.created_at + interval '1 minute')`,
      ),
    };
  }

  // -------------------------------------------------------------------------------- users

  /** The client an invite or a reset belongs to (it decides how the setup page looks). */
  async #app(id) {
    if (!id) return null;
    return (await this.#client(id)).id;
  }

  async userAdd({ email, name, admin = false, app = null }) {
    const clientId = await this.#app(app);
    const made = await this.auth.createUser({ email, name, isAdmin: admin, clientId });
    // An account made for an application that lists its people gets the access as well; for an
    // open one there is nothing to grant.
    let access = null;
    if (clientId) {
      const client = await this.#client(clientId);
      access = client.access === 'listed' ? 'granted' : 'open';
      if (access === 'granted') {
        await this.pool.query('INSERT INTO client_access (client_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING', [clientId, made.user.id]);
      }
    }
    return {
      user: { id: made.user.id, email: made.user.email },
      link: made.link,
      expiresAt: iso(made.expiresAt),
      access,
    };
  }

  // --------------------------------------------------------------------------- invitations

  async inviteAdd({ client, email, name = null }) {
    const made = await this.auth.createInvitation({ clientId: (await this.#client(client)).id, email, name });
    return made.already
      ? { already: true }
      : { already: false, link: made.link, expiresAt: iso(made.expiresAt) };
  }

  async inviteRenew({ client, email, name = null }) {
    const made = await this.auth.createInvitation({ clientId: (await this.#client(client)).id, email, name, renew: true });
    return made.already
      ? { already: true }
      : { already: false, link: made.link, expiresAt: iso(made.expiresAt) };
  }

  async inviteRevoke({ client, email }) {
    await this.auth.revokeInvitation({ clientId: (await this.#client(client)).id, email });
    return {};
  }

  async inviteList({ client = null }) {
    if (client) await this.#client(client);
    const rows = await this.auth.listInvitations(client);
    return {
      invitations: rows.map((r) => ({ ...r, createdAt: iso(r.createdAt), expiresAt: iso(r.expiresAt) })),
    };
  }

  async userList() {
    const rows = await this.auth.q(
      `SELECT u.id, u.email, u.name, u.is_admin, u.disabled_at, u.locked_at,
              EXISTS (SELECT 1 FROM identities i WHERE i.user_id = u.id) AS has_password,
              EXISTS (SELECT 1 FROM totp t WHERE t.user_id = u.id) AS has_totp
         FROM users u ORDER BY u.email`,
    );
    return {
      users: rows.map((r) => ({
        id: r.id,
        email: r.email,
        name: r.name,
        admin: r.is_admin,
        disabled: Boolean(r.disabled_at),
        locked: Boolean(r.locked_at),
        ready: r.has_password && r.has_totp,
      })),
    };
  }

  async userShow({ email }) {
    const user = await this.#user(email);
    const sessions = await this.auth.one(
      `SELECT count(*)::int AS n FROM device_sessions WHERE user_id = $1 AND revoked_at IS NULL AND expires_at > now()`,
      [user.id],
    );
    const links = await this.auth.q(
      'SELECT client_id FROM links WHERE user_id = $1 ORDER BY client_id',
      [user.id],
    );
    const access = await this.auth.q(
      'SELECT client_id FROM client_access WHERE user_id = $1 ORDER BY client_id',
      [user.id],
    );
    return {
      user: {
        id: user.id,
        email: user.email,
        name: user.name,
        admin: user.is_admin,
        disabledAt: iso(user.disabled_at),
        lockedAt: iso(user.locked_at),
        createdAt: iso(user.created_at),
        failedAttempts: await this.auth.failuresOf(user.id),
        deviceSessions: sessions.n,
        links: links.map((l) => l.client_id),
        access: access.map((l) => l.client_id),
      },
    };
  }

  async userReset({ email, password = false, totp = false, app = null }) {
    const user = await this.#user(email);
    const both = !password && !totp;
    await this.auth.revokeAllOfUser(user.id, 'device_logout');
    const made = await this.auth.issueSetupToken(user.id, {
      purpose: 'reset',
      resetPassword: both || password,
      resetTotp: both || totp,
      clientId: await this.#app(app),
    });
    await this.auth.event(user.id, 'reset_issued');
    return { link: made.link, expiresAt: iso(made.expiresAt) };
  }

  async userDisable({ email }) {
    const user = await this.#user(email);
    await this.pool.query('UPDATE users SET disabled_at = COALESCE(disabled_at, $2) WHERE id = $1', [
      user.id,
      this.auth.now(),
    ]);
    await this.auth.revokeAllOfUser(user.id, 'user_disabled');
    await this.auth.event(user.id, 'user_disabled');
    return {};
  }

  async userEnable({ email }) {
    const user = await this.#user(email);
    await this.pool.query('UPDATE users SET disabled_at = NULL WHERE id = $1', [user.id]);
    await this.auth.event(user.id, 'user_enabled');
    return {};
  }

  async userUnlock({ email }) {
    const user = await this.#user(email);
    await this.auth.unlock(user.id);
    return {};
  }

  async userDelete({ email }) {
    const user = await this.#user(email);
    await transaction(this.pool, async (db) => {
      await db.query(
        `UPDATE app_sessions SET revoked_at = $2, revoke_reason = 'user_deleted'
          WHERE user_id = $1 AND revoked_at IS NULL`,
        [user.id, this.auth.now()],
      );
      // The applications may still ask what became of the account: keep its id, nothing else.
      await db.query(
        `INSERT INTO gone_links (client_id, user_id, reason, at)
         SELECT client_id, user_id, 'deleted', $2 FROM links WHERE user_id = $1
         ON CONFLICT (client_id, user_id) DO UPDATE SET reason = 'deleted', at = EXCLUDED.at`,
        [user.id, this.auth.now()],
      );
      await db.query('DELETE FROM users WHERE id = $1', [user.id]);
      await db.query('UPDATE events SET user_id = NULL WHERE user_id = $1', [user.id]);
    });
    return {};
  }

  // ------------------------------------------------------------------------------- clients

  #checkAddresses(list, what) {
    for (const uri of list) {
      let parsed;
      try {
        parsed = new URL(uri);
      } catch {
        throw new AuthError(`Not a valid address: ${uri}`, 'bad_client');
      }
      const local = ['localhost', '127.0.0.1', '[::1]'].includes(parsed.hostname);
      if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && local)) {
        throw new AuthError(`The ${what} address must be https: ${uri}`, 'bad_client');
      }
      if (parsed.hash) throw new AuthError(`The address must not have a fragment: ${uri}`, 'bad_client');
    }
  }

  #checkClient({ id, display, redirects, access, logoutRedirects = [] }) {
    if (!CLIENT_ID.test(id ?? '')) throw new AuthError('The client id: lower-case letters, digits and hyphens.', 'bad_client');
    if (!display) throw new AuthError('The display name is required.', 'bad_client');
    if (!redirects?.length) throw new AuthError('At least one redirect address is needed.', 'bad_client');
    this.#checkAddresses(redirects, 'redirect');
    this.#checkAddresses(logoutRedirects, 'sign-out');
    if (!['all', 'listed'].includes(access)) throw new AuthError('The access is all or listed.', 'bad_client');
  }

  /** A new client; the secret is returned once and never stored. */
  async clientAdd({ id, display, redirects, access = 'all', source = 'external', logoutRedirects = [] }) {
    this.#checkClient({ id, display, redirects, access, logoutRedirects });
    if (await this.auth.getClient(id)) throw new AuthError('A client with this id already exists.', 'exists');
    const secret = randomToken();
    await this.pool.query(
      `INSERT INTO clients (id, display_name, secret_hash, redirect_uris, access, source, created_at, logout_redirect_uris)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)`,
      [id, display, sha256(secret), redirects, access, source, this.auth.now(), logoutRedirects],
    );
    return { id, secret };
  }

  /**
   * The client of an installed application: created if it is new, updated if it is there. A
   * secret is issued when the client is new, was disabled (the application was removed with its
   * data kept), or ``newSecret`` asks for one. A client of another source is never taken over.
   */
  async clientUpsert({ id, display, redirects, access = 'all', source, newSecret = false, logoutRedirects = null }) {
    this.#checkClient({ id, display, redirects, access, logoutRedirects: logoutRedirects ?? [] });
    const current = await this.auth.getClient(id);
    if (!current) {
      return { ...(await this.clientAdd({ id, display, redirects, access, source, logoutRedirects: logoutRedirects ?? [] })), created: true };
    }
    if (current.source !== source) {
      throw new AuthError(`The client ${id} already exists (${current.source}).`, 'exists');
    }
    const secret = newSecret || current.disabled_at ? randomToken() : null;
    await this.pool.query(
      `UPDATE clients SET display_name = $2, redirect_uris = $3, access = $4, disabled_at = NULL,
              secret_hash = COALESCE($5, secret_hash), failed_count = 0, locked_until = NULL,
              logout_redirect_uris = COALESCE($6, logout_redirect_uris)
        WHERE id = $1`,
      [id, display, redirects, access, secret ? sha256(secret) : null, logoutRedirects],
    );
    return { id, secret, created: false };
  }

  async clientRotate({ id }) {
    await this.#client(id);
    const secret = randomToken();
    await this.pool.query(
      'UPDATE clients SET secret_hash = $2, failed_count = 0, locked_until = NULL WHERE id = $1',
      [id, sha256(secret)],
    );
    return { id, secret };
  }

  async clientList() {
    const rows = await this.auth.q(
      `SELECT c.*, (SELECT count(*)::int FROM links l WHERE l.client_id = c.id) AS users
         FROM clients c ORDER BY c.id`,
    );
    return { clients: rows.map((c) => this.#describe(c)) };
  }

  #describe(c) {
    return {
      id: c.id,
      display: c.display_name,
      redirects: c.redirect_uris,
      logoutRedirects: c.logout_redirect_uris,
      styled: Boolean(c.brand?.styled),
      access: c.access,
      source: c.source,
      disabled: Boolean(c.disabled_at),
      users: c.users ?? undefined,
    };
  }

  async clientShow({ id }) {
    const client = await this.#client(id);
    const granted = await this.auth.q(
      `SELECT u.email FROM client_access a JOIN users u ON u.id = a.user_id
        WHERE a.client_id = $1 ORDER BY u.email`,
      [id],
    );
    return { client: { ...this.#describe(client), granted: granted.map((g) => g.email) } };
  }

  /** ``disable`` keeps the links (an application removed with its data kept); ``remove`` does not. */
  async clientDisable({ id }) {
    await this.#client(id);
    await this.pool.query('UPDATE clients SET disabled_at = COALESCE(disabled_at, $2) WHERE id = $1', [
      id,
      this.auth.now(),
    ]);
    await this.pool.query(
      `UPDATE app_sessions SET revoked_at = $2, revoke_reason = 'unlinked'
        WHERE client_id = $1 AND revoked_at IS NULL`,
      [id, this.auth.now()],
    );
    return {};
  }

  async clientRemove({ id }) {
    await this.#client(id);
    await transaction(this.pool, async (db) => {
      await db.query(
        `UPDATE app_sessions SET revoked_at = $2, revoke_reason = 'unlinked'
          WHERE client_id = $1 AND revoked_at IS NULL`,
        [id, this.auth.now()],
      );
      await db.query('DELETE FROM clients WHERE id = $1', [id]);
    });
    return {};
  }

  /** The addresses an application may send people to after a sign-out (replaces the list). */
  async clientLogoutSet({ id, logoutRedirects }) {
    await this.#client(id);
    this.#checkAddresses(logoutRedirects ?? [], 'sign-out');
    await this.pool.query('UPDATE clients SET logout_redirect_uris = $2 WHERE id = $1', [id, logoutRedirects ?? []]);
    return { logoutRedirects: logoutRedirects ?? [] };
  }

  // -------------------------------------------------------------------------------- brand

  /** ``input``: ``{ meta, files: { path: base64 }, replaceFiles }`` (what the installer sends on stdin). */
  #brandInput(input) {
    const given = input && typeof input === 'object' ? input : {};
    const files = Object.entries(given.files ?? {}).map(([path, text]) => ({
      path,
      data: Buffer.from(String(text), 'base64'),
    }));
    return { meta: given.meta ?? {}, files, replaceFiles: Boolean(given.replaceFiles) };
  }

  async clientBrandSet({ id, input }) {
    await this.#client(id);
    const work = this.#brandInput(input);
    const made = await this.auth.setBrand(id, work);
    return { brand: { ...made.meta, files: made.files.map((f) => ({ path: f.path, bytes: f.bytes })) } };
  }

  /** Checks a look without storing it (the installer's ``--check``). */
  async brandCheck({ input }) {
    const work = this.#brandInput(input);
    const files = checkFiles(work.files);
    checkMeta(work.meta, files);
    if (files.length && !files.some((f) => f.path === 'style.css')) {
      throw new AuthError('The files need a style.css.', 'bad_brand');
    }
    return { files: files.length, bytes: files.reduce((n, f) => n + f.data.length, 0) };
  }

  async clientBrandShow({ id }) {
    const client = await this.#client(id);
    const files = await this.auth.brandFiles(id);
    return { brand: { ...(client.brand ?? {}), files: files.map((f) => ({ path: f.path, bytes: Number(f.bytes) })) } };
  }

  async clientBrandReset({ id }) {
    await this.#client(id);
    await this.auth.resetBrand(id);
    return {};
  }

  async accessGrant({ client, email }) {
    const c = await this.#client(client);
    const user = await this.#user(email);
    await this.pool.query(
      'INSERT INTO client_access (client_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING',
      [c.id, user.id],
    );
    return {};
  }

  async accessRevoke({ client, email }) {
    const c = await this.#client(client);
    const user = await this.#user(email);
    await this.pool.query('DELETE FROM client_access WHERE client_id = $1 AND user_id = $2', [c.id, user.id]);
    return {};
  }

  // ------------------------------------------------------------------------------ the key

  /** Re-encrypts every TOTP secret with the current key (after the installer changed it). */
  async rotateKey() {
    const rows = await this.auth.q('SELECT user_id, secret_enc FROM totp');
    let updated = 0;
    for (const row of rows) {
      if (!this.auth.box.needsRotation(row.secret_enc)) continue;
      const sealed = this.auth.box.seal(this.auth.box.open(row.secret_enc));
      await this.pool.query('UPDATE totp SET secret_enc = $2 WHERE user_id = $1', [row.user_id, sealed]);
      updated += 1;
    }
    return { updated, total: rows.length };
  }
}

export { normalizeEmail };
