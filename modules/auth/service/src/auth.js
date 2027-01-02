// The logic of the service: accounts, logins, sessions, links, the code flow and the checks the
// applications make. Every function that needs the database takes it from ``this.pool``; time
// comes from ``this.now()`` so that tests can move it.

import { STYLE_FILE, checkFiles, checkMeta, versionOf } from './brand.js';
import { transaction } from './db.js';
import {
  matchTotp,
  newRecoveryCode,
  newTotpSecret,
  normalizeRecoveryCode,
  pkceChallenge,
  randomToken,
  safeEqual,
  sha256,
} from './crypto.js';

const DAY = 24 * 60 * 60 * 1000;
const MINUTE = 60 * 1000;
export const MIN_PASSWORD = 12;
export const REASONS = [
  'logout',
  'device_logout',
  'unlinked',
  'access_revoked',
  'user_disabled',
  'user_deleted',
  'expired',
];

export class AuthError extends Error {
  constructor(message, code = 'invalid') {
    super(message);
    this.code = code;
  }
}

export function normalizeEmail(text) {
  const email = String(text ?? '').normalize('NFKC').trim().toLowerCase();
  if (email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    throw new AuthError('The e-mail address is not valid.', 'bad_email');
  }
  return email;
}

export function passwordProblem(password, email) {
  if (typeof password !== 'string' || password.length < MIN_PASSWORD) {
    return `The password must be at least ${MIN_PASSWORD} characters long.`;
  }
  if (password.toLowerCase() === String(email).toLowerCase()) {
    return 'The password must not be the e-mail address.';
  }
  return null;
}

export class Auth {
  constructor({ pool, config, box, hasher, now = () => new Date() }) {
    this.pool = pool;
    this.config = config;
    this.box = box;
    this.hasher = hasher;
    this.now = now;
  }

  // ------------------------------------------------------------------------------ helpers

  async q(sql, params = [], client = this.pool) {
    return (await client.query(sql, params)).rows;
  }

  async one(sql, params = [], client = this.pool) {
    return (await this.q(sql, params, client))[0] ?? null;
  }

  async event(userId, type, { clientId = null, ip = null } = {}, client = this.pool) {
    await client.query(
      'INSERT INTO events (user_id, type, client_id, ip, at) VALUES ($1, $2, $3, $4, $5)',
      [userId, type, clientId, ip, this.now()],
    );
  }

  // ------------------------------------------------------------------------------ accounts

  async findUserByEmail(email, client = this.pool) {
    return this.one('SELECT * FROM users WHERE email = $1', [normalizeEmail(email)], client);
  }

  async getUser(id, client = this.pool) {
    return this.one('SELECT * FROM users WHERE id = $1', [id], client);
  }

  /** A new account with an invite link (it holds neither a password nor a code yet). */
  async createUser({ email, name, isAdmin = false, clientId = null }) {
    const address = normalizeEmail(email);
    const display = String(name ?? '').trim();
    if (!display || display.length > 100) throw new AuthError('The name is required.', 'bad_name');
    return transaction(this.pool, async (db) => {
      if (await this.findUserByEmail(address, db)) {
        throw new AuthError('There is already an account with this e-mail address.', 'exists');
      }
      const user = await this.one(
        'INSERT INTO users (email, name, is_admin, created_at, email_verified_at) VALUES ($1, $2, $3, $4, $4) RETURNING *',
        [address, display, isAdmin, this.now()],
        db,
      );
      const setup = await this.issueSetupToken(user.id, { purpose: 'invite', clientId }, db);
      await this.event(user.id, 'user_created', {}, db);
      return { user, ...setup };
    });
  }

  async issueSetupToken(
    userId,
    { purpose = 'reset', resetPassword = true, resetTotp = true, clientId = null } = {},
    client = this.pool,
  ) {
    const token = randomToken();
    const expiresAt = new Date(this.now().getTime() + this.config.inviteValidHours * 60 * MINUTE);
    await client.query(
      `INSERT INTO setup_tokens (token_hash, user_id, purpose, reset_password, reset_totp, expires_at, created_at, client_id)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)`,
      [sha256(token), userId, purpose, resetPassword, resetTotp, expiresAt, this.now(), clientId],
    );
    return { token, expiresAt, link: `${this.config.publicUrl}/setup/${token}` };
  }

  /** The valid, unused setup token, with its user; ``null`` otherwise. */
  async findSetup(token, client = this.pool) {
    if (typeof token !== 'string' || token.length < 20) return null;
    return this.one(
      `SELECT t.*, u.email, u.name FROM setup_tokens t JOIN users u ON u.id = t.user_id
        WHERE t.token_hash = $1 AND t.used_at IS NULL AND t.expires_at > $2`,
      [sha256(token), this.now()],
      client,
    );
  }

  /** Signs the secret of the setup page so the form can carry it back unchanged. */
  setupTag(token, secret) {
    return this.box.sign(`setup:${sha256(token)}:${secret}`);
  }

  newSetupSecret() {
    return newTotpSecret();
  }

  /**
   * Finishes an invite or a reset: the new password and/or the authenticator. Returns the
   * recovery codes, shown once.
   */
  /**
   * What a setup form may be checked for without changing anything: the password (``step``
   * 'password') or the password and the authenticator's code (``step`` 'all'). Throws an
   * ``AuthError`` whose ``code`` says which part is wrong.
   */
  async checkSetup(token, { password, password2, secret, tag, code }, step = 'all') {
    const setup = await this.findSetup(token);
    if (!setup) throw new AuthError('The link has expired or was already used.', 'expired');
    if (setup.reset_password) {
      const problem = passwordProblem(password, setup.email);
      if (problem) throw new AuthError(problem, 'bad_password');
      if (password !== password2) throw new AuthError('The two passwords do not match.', 'bad_password');
    }
    if (setup.reset_totp && step === 'all') {
      if (typeof secret !== 'string' || tag !== this.setupTag(token, secret)) {
        throw new AuthError('This page has expired, please reload it.', 'expired');
      }
      if (matchTotp(secret, String(code ?? '').trim(), 0, this.now().getTime()) === null) {
        throw new AuthError('The code does not match. Check the clock of your phone and try again.', 'bad_code');
      }
    }
    return setup;
  }

  async completeSetup(token, form) {
    const setup = await this.checkSetup(token, form);
    const passwordHash = setup.reset_password ? await this.hasher.hash(form.password) : null;
    const sealed = setup.reset_totp ? this.box.seal(form.secret) : null;
    return transaction(this.pool, async (db) => {
      const used = await this.one(
        `UPDATE setup_tokens SET used_at = $2 WHERE token_hash = $1 AND used_at IS NULL RETURNING user_id`,
        [sha256(token), this.now()],
        db,
      );
      if (!used) throw new AuthError('The link was already used.', 'expired');
      const userId = setup.user_id;
      if (passwordHash) {
        await db.query(
          `INSERT INTO identities (user_id, provider, subject, secret_hash, created_at)
           VALUES ($1, 'password', $2, $3, $4)
           ON CONFLICT (user_id, provider) DO UPDATE SET secret_hash = EXCLUDED.secret_hash`,
          [userId, userId, passwordHash, this.now()],
        );
      }
      let recovery = [];
      if (sealed) {
        await db.query(
          `INSERT INTO totp (user_id, secret_enc, last_step, created_at) VALUES ($1, $2, 0, $3)
           ON CONFLICT (user_id) DO UPDATE SET secret_enc = EXCLUDED.secret_enc, last_step = 0`,
          [userId, sealed, this.now()],
        );
        recovery = await this.#replaceRecoveryCodes(userId, db);
      }
      // A setup proves who the person is: the account is usable, and nothing from before lives on.
      await db.query('UPDATE users SET locked_at = NULL WHERE id = $1', [userId]);
      await db.query('DELETE FROM login_attempts WHERE user_id = $1', [userId]);
      await this.#revokeUserSessions(userId, 'device_logout', {}, db);
      await this.event(userId, setup.purpose === 'invite' ? 'setup_done' : 'reset_done', {}, db);
      return { recoveryCodes: recovery, email: setup.email };
    });
  }

  async #replaceRecoveryCodes(userId, db) {
    await db.query('DELETE FROM recovery_codes WHERE user_id = $1', [userId]);
    const codes = Array.from({ length: 10 }, () => newRecoveryCode());
    for (const code of codes) {
      await db.query('INSERT INTO recovery_codes (user_id, code_hash) VALUES ($1, $2)', [
        userId,
        sha256(normalizeRecoveryCode(code)),
      ]);
    }
    return codes;
  }

  // ------------------------------------------------------------------------------- locking

  /** Consecutive failures of the account since its last complete login. */
  async failuresOf(userId, client = this.pool) {
    const row = await this.one(
      `SELECT count(*)::int AS n FROM login_attempts
        WHERE user_id = $1 AND ok = false
          AND at > COALESCE((SELECT max(at) FROM login_attempts
                              WHERE user_id = $1 AND ok = true AND stage = 'login'), '-infinity')`,
      [userId],
      client,
    );
    return row.n;
  }

  async ipBlocked(ip) {
    if (!ip) return false;
    const since = new Date(this.now().getTime() - this.config.ipLockoutMinutes * MINUTE);
    const row = await this.one(
      'SELECT count(*)::int AS n FROM login_attempts WHERE ip = $1 AND ok = false AND at > $2',
      [ip, since],
    );
    return row.n >= this.config.loginMaxFailures;
  }

  async #record({ userId = null, ip = null, ok, stage }) {
    await this.pool.query(
      'INSERT INTO login_attempts (ip, user_id, at, ok, stage) VALUES ($1, $2, $3, $4, $5)',
      [ip, userId, this.now(), ok, stage],
    );
  }

  /** A failed try: recorded, and the account is locked when the limit is reached. */
  async #fail(user, ip, stage) {
    await this.#record({ userId: user?.id ?? null, ip, ok: false, stage });
    if (!user) return;
    await this.event(user.id, 'login_failed', { ip });
    if ((await this.failuresOf(user.id)) >= this.config.loginMaxFailures) {
      const locked = await this.one(
        'UPDATE users SET locked_at = $2 WHERE id = $1 AND locked_at IS NULL RETURNING id',
        [user.id, this.now()],
      );
      if (locked) await this.event(user.id, 'account_locked', { ip });
    }
  }

  /** Lifts an account lock (the maintainer's tool). */
  async unlock(userId) {
    await this.pool.query('UPDATE users SET locked_at = NULL WHERE id = $1', [userId]);
    await this.pool.query('DELETE FROM login_attempts WHERE user_id = $1', [userId]);
    await this.event(userId, 'account_unlocked');
  }

  // --------------------------------------------------------------------------------- login

  /**
   * The e-mail and password, for both the pre-check and the login. Returns the user when they
   * are right, ``null`` (always the same answer, taking the same time) when not, and
   * ``{blocked: true}`` for an address that tried too often.
   */
  async #credentials(email, password, ip, stage) {
    if (await this.ipBlocked(ip)) {
      await this.hasher.verifyNothing(String(password ?? ''));
      return { blocked: true };
    }
    let address;
    try {
      address = normalizeEmail(email);
    } catch {
      await this.hasher.verifyNothing(String(password ?? ''));
      await this.#fail(null, ip, stage);
      return null;
    }
    const user = await this.findUserByEmail(address);
    const identity = user
      ? await this.one(
          "SELECT secret_hash FROM identities WHERE user_id = $1 AND provider = 'password'",
          [user.id],
        )
      : null;
    if (!user || !identity?.secret_hash) {
      await this.hasher.verifyNothing(String(password ?? ''));
      await this.#fail(null, ip, stage);
      return null;
    }
    const passwordOk = await this.hasher.verify(identity.secret_hash, String(password ?? ''));
    if (user.locked_at || user.disabled_at) return null; // nothing more is recorded or revealed
    if (!passwordOk) {
      await this.#fail(user, ip, stage);
      return null;
    }
    return user;
  }

  /** The pre-check of the first card: it proves nothing and creates nothing. */
  async loginCheck({ email, password, ip }) {
    const user = await this.#credentials(email, password, ip, 'check');
    if (user?.blocked) return { ok: false, blocked: true };
    if (!user) return { ok: false };
    await this.#record({ userId: user.id, ip, ok: true, stage: 'check' });
    return { ok: true };
  }

  /** The complete login: everything is checked again, whatever the pre-check said. */
  async login({ email, password, code, recovery, ip, userAgent }) {
    const user = await this.#credentials(email, password, ip, 'login');
    if (user?.blocked) return { ok: false, blocked: true };
    if (!user) return { ok: false };
    const second = await this.#secondFactor(user.id, { code, recovery });
    if (!second) {
      await this.#fail(user, ip, 'login');
      return { ok: false };
    }
    await this.#record({ userId: user.id, ip, ok: true, stage: 'login' });
    const device = await this.createDeviceSession(user.id, ip, userAgent);
    await this.event(user.id, 'login', { ip });
    return { ok: true, user, token: device.token, deviceId: device.id };
  }

  /** The authenticator code (once per time step) or one recovery code (once). */
  async #secondFactor(userId, { code, recovery }) {
    if (recovery) {
      const used = await this.one(
        `UPDATE recovery_codes SET used_at = $3
          WHERE user_id = $1 AND code_hash = $2 AND used_at IS NULL RETURNING code_hash`,
        [userId, sha256(normalizeRecoveryCode(recovery)), this.now()],
      );
      return Boolean(used);
    }
    const row = await this.one('SELECT secret_enc, last_step FROM totp WHERE user_id = $1', [
      userId,
    ]);
    if (!row) return false;
    const secret = this.box.open(row.secret_enc);
    const step = matchTotp(secret, String(code ?? '').trim(), Number(row.last_step), this.now().getTime());
    if (step === null) return false;
    const taken = await this.one(
      'UPDATE totp SET last_step = $2 WHERE user_id = $1 AND last_step < $2 RETURNING user_id',
      [userId, step],
    );
    return Boolean(taken);
  }

  /** Password and a code (or recovery code) again, for the sensitive actions of the profile. */
  async reauthenticate(userId, password, { code, recovery, ip }) {
    const user = await this.getUser(userId);
    if (!user || user.locked_at) return false;
    const identity = await this.one(
      "SELECT secret_hash FROM identities WHERE user_id = $1 AND provider = 'password'",
      [userId],
    );
    const passwordOk = identity?.secret_hash
      ? await this.hasher.verify(identity.secret_hash, String(password ?? ''))
      : await this.hasher.verifyNothing(String(password ?? ''));
    // One field on the profile pages: an authenticator code or a recovery code.
    const second = passwordOk
      ? (await this.#secondFactor(userId, { code })) || (recovery ? await this.#secondFactor(userId, { recovery }) : false)
      : false;
    if (!passwordOk || !second) {
      await this.#fail(user, ip, 'login');
      return false;
    }
    return true;
  }

  // ----------------------------------------------------------------------- device sessions

  async createDeviceSession(userId, ip, userAgent, client = this.pool) {
    const token = randomToken();
    const now = this.now();
    const expiresAt = new Date(now.getTime() + this.config.deviceSessionIdleDays * DAY);
    const row = await this.one(
      `INSERT INTO device_sessions (token_hash, user_id, ip, user_agent, created_at, last_seen_at, expires_at)
       VALUES ($1, $2, $3, $4, $5, $5, $6) RETURNING id`,
      [sha256(token), userId, ip, String(userAgent ?? '').slice(0, 300), now, expiresAt],
      client,
    );
    return { token, id: row.id };
  }

  /** The live session for a cookie value, with its user; ``null`` otherwise. */
  async findDeviceSession(token) {
    if (typeof token !== 'string' || token.length < 20) return null;
    const row = await this.one(
      `SELECT s.*, u.email, u.name, u.is_admin, u.disabled_at, u.locked_at
         FROM device_sessions s JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = $1 AND s.revoked_at IS NULL`,
      [sha256(token)],
    );
    if (!row || row.disabled_at) return null;
    return this.#deviceAlive(row) ? row : null;
  }

  #deviceAlive(row) {
    const now = this.now().getTime();
    const absolute = new Date(row.created_at).getTime() + this.config.deviceSessionMaxDays * DAY;
    return new Date(row.expires_at).getTime() > now && absolute > now;
  }

  /** Activity moves the idle limit forward (never past the absolute one). */
  async touchDeviceSession(row, { force = false } = {}) {
    const now = this.now();
    if (!force && now.getTime() - new Date(row.last_seen_at).getTime() < MINUTE) return;
    const absolute = new Date(row.created_at).getTime() + this.config.deviceSessionMaxDays * DAY;
    const idle = now.getTime() + this.config.deviceSessionIdleDays * DAY;
    await this.pool.query(
      'UPDATE device_sessions SET last_seen_at = $2, expires_at = $3 WHERE id = $1 AND revoked_at IS NULL',
      [row.id, now, new Date(Math.min(idle, absolute))],
    );
  }

  /** Ends sessions; their app sessions end with the given reason. */
  async #revokeUserSessions(userId, reason, { exceptDeviceId = null, deviceId = null } = {}, db = this.pool) {
    const now = this.now();
    const devices = await this.q(
      `UPDATE device_sessions SET revoked_at = $2, revoke_reason = $3
        WHERE user_id = $1 AND revoked_at IS NULL
          AND ($4::uuid IS NULL OR id = $4) AND ($5::uuid IS NULL OR id <> $5)
      RETURNING id`,
      [userId, now, reason, deviceId, exceptDeviceId],
      db,
    );
    if (devices.length) {
      await db.query(
        `UPDATE app_sessions SET revoked_at = $2, revoke_reason = $3
          WHERE device_session_id = ANY($1::uuid[]) AND revoked_at IS NULL`,
        [devices.map((d) => d.id), now, reason],
      );
    }
    return devices.length;
  }

  /** Ends this device's session and every application session on it; ``clientId`` is the
   *  application the person signed out from (for the record), if any. */
  async logoutDevice(deviceId, userId, ip, clientId = null) {
    await this.#revokeUserSessions(userId, 'device_logout', { deviceId });
    await this.event(userId, 'logout', { ip, clientId });
  }

  async logoutOtherDevices(userId, currentId, ip) {
    const n = await this.#revokeUserSessions(userId, 'device_logout', { exceptDeviceId: currentId });
    await this.event(userId, 'logout_others', { ip });
    return n;
  }

  async logoutEverywhere(userId, ip) {
    await this.#revokeUserSessions(userId, 'device_logout');
    await this.event(userId, 'logout_all', { ip });
  }

  /** Ends the app sessions of one client for the user, on every device ("sign out of the app"). */
  async signOutOfClient(userId, clientId, reason = 'logout') {
    await this.pool.query(
      `UPDATE app_sessions SET revoked_at = $3, revoke_reason = $4
        WHERE user_id = $1 AND client_id = $2 AND revoked_at IS NULL`,
      [userId, clientId, this.now(), reason],
    );
  }

  // -------------------------------------------------------------------------------- clients

  async getClient(id, client = this.pool) {
    return this.one('SELECT * FROM clients WHERE id = $1', [String(id)], client);
  }

  /**
   * The client an API request belongs to (Basic authentication), or ``null``. Wrong secrets are
   * counted; too many lock the client for a while.
   */
  async authenticateClient(header) {
    const match = /^Basic ([A-Za-z0-9+/=]+)$/.exec(header ?? '');
    const decoded = match ? Buffer.from(match[1], 'base64').toString('utf8') : '';
    const colon = decoded.indexOf(':');
    if (colon < 1) return null;
    const id = decoded.slice(0, colon);
    const secret = decoded.slice(colon + 1);
    const client = await this.getClient(id);
    const presented = sha256(secret);
    if (!client) {
      safeEqual(presented, presented);
      return null;
    }
    const now = this.now();
    if (client.locked_until && new Date(client.locked_until) > now) return null;
    if (!safeEqual(presented, client.secret_hash) || client.disabled_at) {
      const failed = client.failed_count + 1;
      const locked = failed >= 5 ? new Date(now.getTime() + 15 * MINUTE) : null;
      await this.pool.query(
        'UPDATE clients SET failed_count = $2, locked_until = $3 WHERE id = $1',
        [id, locked ? 0 : failed, locked],
      );
      return null;
    }
    if (client.failed_count) {
      await this.pool.query('UPDATE clients SET failed_count = 0 WHERE id = $1', [id]);
    }
    return client;
  }

  // --------------------------------------------------------------------------------- brand

  /** The look of a client that may be shown: ``{ client, meta, version }``; ``null`` if there is
   *  no such client or it is disabled. ``meta.files`` says whether a style sheet exists. */
  async brandOf(clientId, db = this.pool) {
    if (!clientId) return null;
    const client = await this.getClient(clientId, db);
    if (!client || client.disabled_at) return null;
    const meta = client.brand ?? {};
    return { client, meta, version: meta.version ?? '0', styled: Boolean(meta.styled) };
  }

  async brandFile(clientId, path) {
    return this.one(
      `SELECT f.content_type, f.body, f.sha256 FROM brand_files f JOIN clients c ON c.id = f.client_id
        WHERE f.client_id = $1 AND f.path = $2 AND c.disabled_at IS NULL`,
      [clientId, path],
    );
  }

  async brandFiles(clientId, db = this.pool) {
    return this.q('SELECT path, content_type, sha256, length(body) AS bytes FROM brand_files WHERE client_id = $1 ORDER BY path', [clientId], db);
  }

  /**
   * Sets a client's look. ``meta`` holds the settings to change (see ``checkMeta``); ``files`` is
   * ``[{ path, data }]``, added or replaced (all of them removed first with ``replaceFiles``).
   * Everything is checked before anything is written.
   */
  async setBrand(clientId, { meta = {}, files = [], replaceFiles = false } = {}) {
    const checked = checkFiles(files);
    return transaction(this.pool, async (db) => {
      const client = await this.one('SELECT * FROM clients WHERE id = $1 FOR UPDATE', [clientId], db);
      if (!client) throw new AuthError('There is no such client.', 'no_client');
      if (replaceFiles) await db.query('DELETE FROM brand_files WHERE client_id = $1', [clientId]);
      for (const file of checked) {
        await db.query(
          `INSERT INTO brand_files (client_id, path, content_type, body, sha256) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (client_id, path) DO UPDATE SET content_type = EXCLUDED.content_type, body = EXCLUDED.body, sha256 = EXCLUDED.sha256`,
          [clientId, file.path, file.contentType, file.data, file.sha256],
        );
      }
      const stored = await this.brandFiles(clientId, db);
      const current = { ...(client.brand ?? {}) };
      delete current.version;
      delete current.styled;
      const next = { ...current, ...checkMeta(meta, stored) };
      if (next.logo && !stored.some((f) => f.path === next.logo)) {
        throw new AuthError(`The logo file ${next.logo} is not among the files.`, 'bad_brand');
      }
      if (next.logo === null) delete next.logo;
      if (next.homepage === null) delete next.homepage;
      if (next.defaultLanguage === null) delete next.defaultLanguage;
      if (stored.length && !stored.some((f) => f.path === STYLE_FILE)) {
        throw new AuthError(`The files need a ${STYLE_FILE}.`, 'bad_brand');
      }
      next.styled = stored.some((f) => f.path === STYLE_FILE);
      next.version = versionOf({ ...next, styled: undefined }, stored);
      await db.query('UPDATE clients SET brand = $2 WHERE id = $1', [clientId, JSON.stringify(next)]);
      return { meta: next, files: stored };
    });
  }

  async resetBrand(clientId) {
    await transaction(this.pool, async (db) => {
      await db.query('DELETE FROM brand_files WHERE client_id = $1', [clientId]);
      await db.query("UPDATE clients SET brand = '{}'::jsonb WHERE id = $1", [clientId]);
    });
  }

  // ------------------------------------------------------------------------------ authorize

  /** The parameters of ``/authorize``; returns ``{client}`` or ``{error}`` (no redirect then). */
  async checkAuthorize(params) {
    const client = params.client_id ? await this.getClient(params.client_id) : null;
    if (!client || client.disabled_at) return { error: 'Unknown application.' };
    if (!client.redirect_uris.includes(params.redirect_uri)) {
      return { error: 'The redirect address is not registered for this application.' };
    }
    const state = params.state ?? '';
    if (!state || Buffer.byteLength(state) > 512) return { error: 'The state value is missing or too long.' };
    if (params.code_challenge_method !== 'S256') return { error: 'Only the S256 method is allowed.' };
    if (!/^[A-Za-z0-9_-]{43}$/.test(params.code_challenge ?? '')) {
      return { error: 'The code_challenge is not valid.' };
    }
    return { client };
  }

  async hasAccess(client, userId, db = this.pool) {
    if (client.access === 'all') return true;
    return Boolean(
      await this.one('SELECT 1 FROM client_access WHERE client_id = $1 AND user_id = $2', [client.id, userId], db),
    );
  }

  async hasLink(userId, clientId, db = this.pool) {
    return Boolean(
      await this.one('SELECT 1 FROM links WHERE user_id = $1 AND client_id = $2', [userId, clientId], db),
    );
  }

  /** Creates the link (the user agreed) if it does not exist. */
  async link(userId, clientId, ip) {
    const made = await this.one(
      `INSERT INTO links (user_id, client_id, created_at) VALUES ($1, $2, $3)
       ON CONFLICT DO NOTHING RETURNING user_id`,
      [userId, clientId, this.now()],
    );
    await this.pool.query('DELETE FROM gone_links WHERE client_id = $1 AND user_id = $2', [clientId, userId]);
    if (made) await this.event(userId, 'linked', { clientId, ip });
  }

  /** A one-time code for the client, bound to the device session and the PKCE challenge. */
  async issueCode({ client, device, params }) {
    const code = randomToken();
    await this.pool.query(
      `INSERT INTO auth_codes (code_hash, client_id, device_session_id, user_id, redirect_uri, code_challenge, expires_at)
       VALUES ($1, $2, $3, $4, $5, $6, $7)`,
      [
        sha256(code),
        client.id,
        device.id,
        device.user_id,
        params.redirect_uri,
        params.code_challenge,
        new Date(this.now().getTime() + 60 * 1000),
      ],
    );
    return code;
  }

  // ------------------------------------------------------------------------------------ API

  publicUser(user) {
    return { id: user.id, email: user.email, name: user.name, emailVerified: Boolean(user.email_verified_at) };
  }

  /** ``POST /api/v1/token``: the code becomes an application session. */
  async exchangeCode(client, { code, code_verifier: verifier, redirect_uri: redirect }) {
    if (typeof code !== 'string' || typeof verifier !== 'string' || typeof redirect !== 'string') {
      throw new AuthError('invalid_grant', 'invalid_grant');
    }
    const hash = sha256(code);
    // A refusal that must leave a trace is returned, not thrown: a throw rolls the transaction back.
    const outcome = await transaction(this.pool, async (db) => {
      const row = await this.one('SELECT * FROM auth_codes WHERE code_hash = $1 FOR UPDATE', [hash], db);
      if (!row || row.client_id !== client.id) throw new AuthError('invalid_grant', 'invalid_grant');
      if (row.used_at) {
        // A second try with the same code: whatever it made is ended.
        if (row.sid_hash) {
          await db.query(
            `UPDATE app_sessions SET revoked_at = $2, revoke_reason = 'expired'
              WHERE sid_hash = $1 AND revoked_at IS NULL`,
            [row.sid_hash, this.now()],
          );
        }
        return null;
      }
      const valid =
        new Date(row.expires_at) > this.now() &&
        row.redirect_uri === redirect &&
        safeEqual(pkceChallenge(verifier), row.code_challenge);
      const device = await this.one(
        `SELECT s.*, u.email, u.name, u.disabled_at, u.email_verified_at FROM device_sessions s
           JOIN users u ON u.id = s.user_id WHERE s.id = $1`,
        [row.device_session_id],
        db,
      );
      if (!valid || !device || device.revoked_at || device.disabled_at || !this.#deviceAlive(device)) {
        await db.query('UPDATE auth_codes SET used_at = $2 WHERE code_hash = $1', [hash, this.now()]);
        return null;
      }
      const sid = randomToken();
      await db.query(
        `INSERT INTO app_sessions (sid_hash, client_id, device_session_id, user_id, created_at, last_check_at)
         VALUES ($1, $2, $3, $4, $5, $5)`,
        [sha256(sid), client.id, row.device_session_id, row.user_id, this.now()],
      );
      await db.query('UPDATE auth_codes SET used_at = $2, sid_hash = $3 WHERE code_hash = $1', [
        hash,
        this.now(),
        sha256(sid),
      ]);
      await db.query('UPDATE links SET last_used_at = $3 WHERE user_id = $1 AND client_id = $2', [
        row.user_id,
        client.id,
        this.now(),
      ]);
      await this.event(row.user_id, 'app_login', { clientId: client.id }, db);
      return {
        sid,
        user: this.publicUser({ id: row.user_id, email: device.email, name: device.name, email_verified_at: device.email_verified_at }),
        checkAfter: this.config.appCheckMaxSeconds,
      };
    });
    if (!outcome) throw new AuthError('invalid_grant', 'invalid_grant');
    return outcome;
  }

  /** ``POST /api/v1/session/check``: still signed in, or the reason why not. */
  async checkSession(client, sid) {
    const gone = { active: false, reason: 'expired' };
    if (typeof sid !== 'string' || sid.length < 20) return gone;
    const row = await this.one(
      `SELECT a.*, s.revoked_at AS d_revoked, s.revoke_reason AS d_reason, s.expires_at AS d_expires,
              s.created_at AS d_created, s.last_seen_at AS d_seen, s.id AS d_id,
              u.email, u.name, u.disabled_at, u.email_verified_at
         FROM app_sessions a
         LEFT JOIN device_sessions s ON s.id = a.device_session_id
         LEFT JOIN users u ON u.id = a.user_id
        WHERE a.sid_hash = $1 AND a.client_id = $2`,
      [sha256(sid), client.id],
    );
    if (!row) return gone;
    const end = async (reason) => {
      await this.pool.query(
        `UPDATE app_sessions SET revoked_at = COALESCE(revoked_at, $2), revoke_reason = COALESCE(revoke_reason, $3)
          WHERE sid_hash = $1`,
        [row.sid_hash, this.now(), reason],
      );
      return { active: false, reason: row.revoke_reason ?? reason };
    };
    if (row.revoked_at) return { active: false, reason: row.revoke_reason ?? 'expired' };
    if (!row.email) return end('user_deleted');
    if (row.disabled_at) return end('user_disabled');
    if (!row.d_id || row.d_revoked) return end('device_logout');
    const device = { created_at: row.d_created, expires_at: row.d_expires };
    if (!this.#deviceAlive(device)) return end('expired');
    if (!(await this.hasLink(row.user_id, client.id))) return end('unlinked');
    if (!(await this.hasAccess(client, row.user_id))) return end('access_revoked');
    await this.pool.query('UPDATE app_sessions SET last_check_at = $2 WHERE sid_hash = $1', [
      row.sid_hash,
      this.now(),
    ]);
    await this.pool.query('UPDATE links SET last_used_at = $3 WHERE user_id = $1 AND client_id = $2', [
      row.user_id,
      client.id,
      this.now(),
    ]);
    // An application that keeps checking keeps the browser's login alive.
    await this.touchDeviceSession({ id: row.d_id, created_at: row.d_created, last_seen_at: row.d_seen });
    return {
      active: true,
      user: this.publicUser({ id: row.user_id, email: row.email, name: row.name, email_verified_at: row.email_verified_at }),
      checkAfter: this.config.appCheckMaxSeconds,
    };
  }

  async endSession(client, sid) {
    if (typeof sid !== 'string') return;
    await this.pool.query(
      `UPDATE app_sessions SET revoked_at = $3, revoke_reason = 'logout'
        WHERE sid_hash = $1 AND client_id = $2 AND revoked_at IS NULL`,
      [sha256(sid), client.id, this.now()],
    );
  }

  // --------------------------------------------------------------------------------- profile

  async profile(userId, currentDeviceId) {
    const user = await this.getUser(userId);
    const devices = await this.q(
      `SELECT s.id, s.ip, s.user_agent, s.created_at, s.last_seen_at,
              COALESCE(json_agg(DISTINCT c.display_name) FILTER (WHERE a.sid_hash IS NOT NULL), '[]') AS apps
         FROM device_sessions s
         LEFT JOIN app_sessions a ON a.device_session_id = s.id AND a.revoked_at IS NULL
         LEFT JOIN clients c ON c.id = a.client_id
        WHERE s.user_id = $1 AND s.revoked_at IS NULL AND s.expires_at > $2
        GROUP BY s.id ORDER BY s.last_seen_at DESC`,
      [userId, this.now()],
    );
    const apps = await this.q(
      `SELECT l.client_id, c.display_name, c.redirect_uris, l.created_at, l.last_used_at,
              (SELECT count(*)::int FROM app_sessions a
                WHERE a.user_id = l.user_id AND a.client_id = l.client_id AND a.revoked_at IS NULL) AS sessions
         FROM links l JOIN clients c ON c.id = l.client_id
        WHERE l.user_id = $1 AND c.disabled_at IS NULL ORDER BY c.display_name`,
      [userId],
    );
    const events = await this.q(
      'SELECT type, client_id, ip, at FROM events WHERE user_id = $1 ORDER BY at DESC, id DESC LIMIT 30',
      [userId],
    );
    const left = await this.one(
      'SELECT count(*)::int AS n FROM recovery_codes WHERE user_id = $1 AND used_at IS NULL',
      [userId],
    );
    return { user, devices, apps, events, recoveryLeft: left.n, currentDeviceId };
  }

  async rename(userId, name) {
    const display = String(name ?? '').trim();
    if (!display || display.length > 100) throw new AuthError('The name is required.', 'bad_name');
    await this.pool.query('UPDATE users SET name = $2 WHERE id = $1', [userId, display]);
  }

  async changeEmail(userId, newEmail, ip) {
    const address = normalizeEmail(newEmail);
    const other = await this.findUserByEmail(address);
    if (other && other.id !== userId) throw new AuthError('There is already an account with this e-mail address.', 'exists');
    // A changed address is not confirmed by anybody: applications are told so (emailVerified).
    await this.pool.query('UPDATE users SET email = $2, email_verified_at = NULL WHERE id = $1', [userId, address]);
    await this.event(userId, 'email_changed', { ip });
  }

  /**
   * Deletes an account with everything of it. The applications it was linked to may still ask what
   * became of it (``users/check``): only its id stays for them. The last administrator stays.
   */
  async deleteUser(userId) {
    await transaction(this.pool, async (db) => {
      const user = await this.one('SELECT * FROM users WHERE id = $1 FOR UPDATE', [userId], db);
      if (!user) throw new AuthError('There is no such account.', 'no_user');
      if (user.is_admin) {
        const others = await this.one(
          'SELECT count(*)::int AS n FROM users WHERE is_admin AND id <> $1 AND disabled_at IS NULL',
          [userId],
          db,
        );
        if (!others.n) throw new AuthError('This is the last administrator; make another one first.', 'last_admin');
      }
      await db.query(
        `UPDATE app_sessions SET revoked_at = $2, revoke_reason = 'user_deleted'
          WHERE user_id = $1 AND revoked_at IS NULL`,
        [userId, this.now()],
      );
      await db.query(
        `INSERT INTO gone_links (client_id, user_id, reason, at)
         SELECT client_id, user_id, 'deleted', $2 FROM links WHERE user_id = $1
         ON CONFLICT (client_id, user_id) DO UPDATE SET reason = 'deleted', at = EXCLUDED.at`,
        [userId, this.now()],
      );
      await db.query('DELETE FROM users WHERE id = $1', [userId]);
      await db.query('UPDATE events SET user_id = NULL WHERE user_id = $1', [userId]);
    });
  }

  async changePassword(userId, newPassword, ip) {
    const user = await this.getUser(userId);
    const problem = passwordProblem(newPassword, user.email);
    if (problem) throw new AuthError(problem, 'bad_password');
    const hash = await this.hasher.hash(newPassword);
    await this.pool.query(
      "UPDATE identities SET secret_hash = $2 WHERE user_id = $1 AND provider = 'password'",
      [userId, hash],
    );
    await this.event(userId, 'password_changed', { ip });
  }

  /** A secret for a new authenticator, and the tag that lets the form carry it. */
  newRebind(userId) {
    const secret = newTotpSecret();
    return { secret, tag: this.box.sign(`rebind:${userId}:${secret}`) };
  }

  async rebindTotp(userId, { secret, tag, code }, ip) {
    if (typeof secret !== 'string' || tag !== this.box.sign(`rebind:${userId}:${secret}`)) {
      throw new AuthError('This page has expired, please reload it.', 'expired');
    }
    if (matchTotp(secret, String(code ?? '').trim(), 0, this.now().getTime()) === null) {
      throw new AuthError('The code does not match.', 'bad_code');
    }
    await this.pool.query(
      `INSERT INTO totp (user_id, secret_enc, last_step, created_at) VALUES ($1, $2, 0, $3)
       ON CONFLICT (user_id) DO UPDATE SET secret_enc = EXCLUDED.secret_enc, last_step = 0`,
      [userId, this.box.seal(secret), this.now()],
    );
    await this.event(userId, 'totp_rebound', { ip });
  }

  async newRecoveryCodes(userId, ip) {
    const codes = await transaction(this.pool, (db) => this.#replaceRecoveryCodes(userId, db));
    await this.event(userId, 'recovery_renewed', { ip });
    return codes;
  }

  /** The user breaks the link with an application: its sessions end, the next login asks again. */
  async unlink(userId, clientId, ip) {
    await this.signOutOfClient(userId, clientId, 'unlinked');
    await this.pool.query('DELETE FROM links WHERE user_id = $1 AND client_id = $2', [userId, clientId]);
    await this.pool.query(
      `INSERT INTO gone_links (client_id, user_id, reason, at) VALUES ($1, $2, 'unlinked', $3)
       ON CONFLICT (client_id, user_id) DO UPDATE SET reason = 'unlinked', at = EXCLUDED.at`,
      [clientId, userId, this.now()],
    );
    await this.event(userId, 'unlinked', { clientId, ip });
  }


  // ------------------------------------------------------------------------- invitations
  //
  // An invitation belongs to an application and an address. It makes no account and no access
  // until the person accepts it, and opening the link changes nothing.

  /** Makes an invitation. ``{ already: true }`` when the address already has what it gives. */
  async createInvitation({ clientId, email, name = null, renew = false }) {
    const address = normalizeEmail(email);
    if (!/^[^@\s]+@[^@\s]+$/.test(address)) throw new AuthError('The e-mail address is not valid.', 'bad_email');
    const suggested = String(name ?? '').trim();
    if (suggested.length > 100) throw new AuthError('The name is too long.', 'bad_name');
    return transaction(this.pool, async (db) => {
      const client = await this.getClient(clientId, db);
      if (!client || client.disabled_at) throw new AuthError('There is no such client.', 'no_client');
      const user = await this.findUserByEmail(address, db);
      if (user?.disabled_at) throw new AuthError('The account is disabled; enable it first.', 'disabled');
      if (user) {
        const has = client.access === 'all' ? await this.hasLink(user.id, client.id, db) : await this.hasAccess(client, user.id, db);
        if (has) return { already: true };
      }
      const pending = await this.one(
        `SELECT token_hash FROM invitations WHERE client_id = $1 AND email = $2
            AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > $3`,
        [client.id, address, this.now()],
        db,
      );
      if (pending && !renew) {
        throw new AuthError('There is already a pending invitation for this address; renew it.', 'pending');
      }
      if (pending) {
        await db.query('UPDATE invitations SET revoked_at = $3 WHERE client_id = $1 AND email = $2 AND accepted_at IS NULL AND revoked_at IS NULL', [client.id, address, this.now()]);
      } else if (renew) {
        throw new AuthError('There is no pending invitation for this address.', 'no_invitation');
      }
      const token = randomToken();
      const expiresAt = new Date(this.now().getTime() + this.config.inviteValidHours * 60 * MINUTE);
      await db.query(
        `INSERT INTO invitations (token_hash, client_id, email, name, expires_at, created_at)
         VALUES ($1, $2, $3, $4, $5, $6)`,
        [sha256(token), client.id, address, suggested || null, expiresAt, this.now()],
      );
      await this.event(user?.id ?? null, 'invite_created', { clientId: client.id }, db);
      return { already: false, token, expiresAt, link: `${this.config.publicUrl}/invite/${token}` };
    });
  }

  /** Ends the pending invitation of an address for an application. */
  async revokeInvitation({ clientId, email }) {
    const made = await this.one(
      `UPDATE invitations SET revoked_at = $3 WHERE client_id = $1 AND email = $2
          AND accepted_at IS NULL AND revoked_at IS NULL RETURNING token_hash`,
      [clientId, normalizeEmail(email), this.now()],
    );
    if (!made) throw new AuthError('There is no pending invitation for this address.', 'no_invitation');
    await this.event(null, 'invite_revoked', { clientId });
  }

  async listInvitations(clientId = null) {
    const rows = await this.q(
      `SELECT client_id, email, name, created_at, expires_at, accepted_at, revoked_at FROM invitations
        WHERE ($1::text IS NULL OR client_id = $1) ORDER BY created_at DESC`,
      [clientId],
    );
    const now = this.now();
    return rows.map((r) => ({
      client: r.client_id,
      email: r.email,
      name: r.name,
      createdAt: r.created_at,
      expiresAt: r.expires_at,
      status: r.accepted_at ? 'accepted' : r.revoked_at ? 'revoked' : new Date(r.expires_at) <= now ? 'expired' : 'pending',
    }));
  }

  /** The invitation of ``token`` if it can still be accepted, with whether its address has an account. */
  async findInvitation(token, db = this.pool) {
    if (typeof token !== 'string' || token.length < 20) return null;
    const invitation = await this.one(
      `SELECT * FROM invitations WHERE token_hash = $1 AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > $2`,
      [sha256(token), this.now()],
      db,
    );
    if (!invitation) return null;
    const user = await this.findUserByEmail(invitation.email, db);
    return { ...invitation, user };
  }

  /** Access, link and the used-up invitation, together (stands for the *connect* question). */
  async #grant(db, client, userId, ip) {
    if (client.access === 'listed') {
      await db.query('INSERT INTO client_access (client_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING', [client.id, userId]);
    }
    const made = await this.one(
      `INSERT INTO links (user_id, client_id, created_at) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING user_id`,
      [userId, client.id, this.now()],
      db,
    );
    await db.query('DELETE FROM gone_links WHERE client_id = $1 AND user_id = $2', [client.id, userId]);
    if (made) await this.event(userId, 'linked', { clientId: client.id, ip }, db);
  }

  /** A person who has an account accepts (the caller checked that it is the invited address). */
  async acceptInvitation(token, userId, ip) {
    return transaction(this.pool, async (db) => {
      const invitation = await this.findInvitation(token, db);
      if (!invitation?.user || invitation.user.id !== userId) {
        throw new AuthError('The invitation is not for this account, or it has expired.', 'expired');
      }
      const client = await this.getClient(invitation.client_id, db);
      if (!client || client.disabled_at) throw new AuthError('The application is not available.', 'no_client');
      const used = await this.one(
        'UPDATE invitations SET accepted_at = $2 WHERE token_hash = $1 AND accepted_at IS NULL RETURNING token_hash',
        [invitation.token_hash, this.now()],
        db,
      );
      if (!used) throw new AuthError('The invitation was already used.', 'expired');
      await this.#grant(db, client, userId, ip);
      await this.event(userId, 'invite_accepted', { clientId: client.id, ip }, db);
      return { client };
    });
  }

  /** What the new-person form may be checked for without changing anything. */
  async checkInvitationSetup(token, { password, password2, secret, tag, code }, step = 'all') {
    const invitation = await this.findInvitation(token);
    if (!invitation || invitation.user) throw new AuthError('The link has expired or was already used.', 'expired');
    const problem = passwordProblem(password, invitation.email);
    if (problem) throw new AuthError(problem, 'bad_password');
    if (password !== password2) throw new AuthError('The two passwords do not match.', 'bad_password');
    if (step === 'all') {
      if (typeof secret !== 'string' || tag !== this.setupTag(token, secret)) {
        throw new AuthError('This page has expired, please reload it.', 'expired');
      }
      if (matchTotp(secret, String(code ?? '').trim(), 0, this.now().getTime()) === null) {
        throw new AuthError('The code does not match. Check the clock of your phone and try again.', 'bad_code');
      }
    }
    return invitation;
  }

  /**
   * A new person accepts: the account (password and authenticator), the access and the link are
   * made together, the invitation is used up and the device is signed in. Returns the recovery
   * codes (shown once) and the device session.
   */
  async acceptInvitationAsNew(token, form, { ip, userAgent }) {
    const invitation = await this.checkInvitationSetup(token, form);
    const display = String(form.name ?? '').trim();
    if (!display || display.length > 100) throw new AuthError('The name is required.', 'bad_name');
    const passwordHash = await this.hasher.hash(form.password);
    const sealed = this.box.seal(form.secret);
    return transaction(this.pool, async (db) => {
      const used = await this.one(
        'UPDATE invitations SET accepted_at = $2 WHERE token_hash = $1 AND accepted_at IS NULL AND revoked_at IS NULL RETURNING token_hash',
        [invitation.token_hash, this.now()],
        db,
      );
      if (!used) throw new AuthError('The invitation was already used.', 'expired');
      if (await this.findUserByEmail(invitation.email, db)) {
        throw new AuthError('There is already an account with this e-mail address.', 'exists');
      }
      const client = await this.getClient(invitation.client_id, db);
      if (!client || client.disabled_at) throw new AuthError('The application is not available.', 'no_client');
      const user = await this.one(
        'INSERT INTO users (email, name, created_at, email_verified_at) VALUES ($1, $2, $3, $3) RETURNING *',
        [invitation.email, display, this.now()],
        db,
      );
      await db.query(
        `INSERT INTO identities (user_id, provider, subject, secret_hash, created_at) VALUES ($1, 'password', $2, $3, $4)`,
        [user.id, user.id, passwordHash, this.now()],
      );
      await db.query('INSERT INTO totp (user_id, secret_enc, last_step, created_at) VALUES ($1, $2, 0, $3)', [user.id, sealed, this.now()]);
      const recovery = await this.#replaceRecoveryCodes(user.id, db);
      await this.#grant(db, client, user.id, ip);
      await this.event(user.id, 'user_created', {}, db);
      await this.event(user.id, 'invite_accepted', { clientId: client.id, ip }, db);
      const device = await this.createDeviceSession(user.id, ip, userAgent, db);
      return { recoveryCodes: recovery, email: user.email, token: device.token, client };
    });
  }

  // ------------------------------------------------------------------------- deleted accounts

  /** ``POST /api/v1/users/check``: what became of accounts this application knows by id. */
  async checkUsers(client, ids) {
    if (!Array.isArray(ids) || ids.length > 100) throw new AuthError('At most 100 ids.', 'bad_request');
    const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const result = {};
    for (const raw of ids) {
      const id = String(raw);
      result[id] = 'unknown';
      if (!uuid.test(id)) continue;
      const user = await this.getUser(id);
      const linked = user ? await this.hasLink(id, client.id) : false;
      const gone = await this.one('SELECT reason FROM gone_links WHERE client_id = $1 AND user_id = $2', [client.id, id]);
      if (user && linked) {
        result[id] = user.disabled_at ? 'disabled' : (await this.hasAccess(client, id)) ? 'active' : 'unlinked';
      } else if (!user && gone) {
        result[id] = 'deleted';
      } else if (gone?.reason === 'unlinked') {
        result[id] = 'unlinked';
      }
    }
    return { users: result };
  }

  // ---------------------------------------------------------------------------- maintenance

  async cleanup() {
    const now = this.now();
    const week = new Date(now.getTime() - 7 * DAY);
    const run = (sql, params) => this.pool.query(sql, params).then((r) => r.rowCount);
    return {
      codes: await run('DELETE FROM auth_codes WHERE expires_at < $1', [new Date(now.getTime() - 60 * MINUTE)]),
      attempts: await run('DELETE FROM login_attempts WHERE at < $1', [new Date(now.getTime() - DAY)]),
      events: await run('DELETE FROM events WHERE at < $1', [new Date(now.getTime() - 90 * DAY)]),
      appSessions: await run('DELETE FROM app_sessions WHERE revoked_at < $1', [week]),
      devices: await run(
        'DELETE FROM device_sessions WHERE revoked_at < $1 OR expires_at < $1',
        [week],
      ),
      orphans: await run(
        `DELETE FROM app_sessions a WHERE NOT EXISTS
           (SELECT 1 FROM device_sessions d WHERE d.id = a.device_session_id)`,
        [],
      ),
      setups: await run('DELETE FROM setup_tokens WHERE expires_at < $1', [week]),
      invitations: await run('DELETE FROM invitations WHERE expires_at < $1 AND accepted_at IS NULL', [week]),
    };
  }

  // ------------------------------------------------------------------------------ admin ops

  async revokeAllOfUser(userId, reason) {
    await this.#revokeUserSessions(userId, reason);
  }
}

export { randomToken };
