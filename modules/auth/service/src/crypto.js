// Everything cryptographic in one place: tokens, password hashing, TOTP, the key that protects
// the TOTP secrets. Nothing here logs or returns a secret it was not asked for.

import crypto from 'node:crypto';
import { hash as argonHash, verify as argonVerify, Algorithm } from '@node-rs/argon2';

// ---------------------------------------------------------------------------------- tokens

/** A random token of ``bytes`` bytes as base64url (default 256 bits). */
export function randomToken(bytes = 32) {
  return crypto.randomBytes(bytes).toString('base64url');
}

/** The only form in which a token or code is stored. */
export function sha256(text) {
  return crypto.createHash('sha256').update(text).digest('hex');
}

export function safeEqual(a, b) {
  const x = Buffer.from(String(a));
  const y = Buffer.from(String(b));
  return x.length === y.length && crypto.timingSafeEqual(x, y);
}

/** PKCE S256: base64url(sha256(verifier)). */
export function pkceChallenge(verifier) {
  return crypto.createHash('sha256').update(verifier).digest('base64url');
}

// ------------------------------------------------------------------------------- passwords

const ARGON = { algorithm: Algorithm.Argon2id, memoryCost: 65536, timeCost: 3, parallelism: 1 };

/**
 * A hash takes 64 MiB, so only ``limit`` run at once; the rest wait in a queue of ``maxQueue``.
 * A full queue raises an error with ``busy = true`` (the server answers 503).
 */
export class Hasher {
  constructor({ limit = 2, maxQueue = 32, params = ARGON } = {}) {
    this.limit = limit;
    this.maxQueue = maxQueue;
    this.params = params;
    this.running = 0;
    this.waiting = [];
    this.dummy = null;
  }

  async #slot() {
    if (this.running < this.limit) {
      this.running += 1;
      return;
    }
    if (this.waiting.length >= this.maxQueue) {
      const error = new Error('too many logins at once');
      error.busy = true;
      throw error;
    }
    await new Promise((resolve) => this.waiting.push(resolve));
  }

  #release() {
    const next = this.waiting.shift();
    if (next) next();
    else this.running -= 1;
  }

  async #run(work) {
    await this.#slot();
    try {
      return await work();
    } finally {
      this.#release();
    }
  }

  hash(password) {
    return this.#run(() => argonHash(password, this.params));
  }

  /** True if ``password`` matches ``encoded``; a malformed hash never matches. */
  verify(encoded, password) {
    return this.#run(async () => {
      try {
        return await argonVerify(encoded, password);
      } catch {
        return false;
      }
    });
  }

  /**
   * The same work as a real check, for an account that does not exist (or has no password), so
   * that the time does not tell whether the account exists.
   */
  async verifyNothing(password) {
    this.dummy ??= await this.hash(randomToken(16));
    await this.verify(this.dummy, password);
    return false;
  }
}

// ------------------------------------------------------------------------------------ TOTP

const B32 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';

export function base32Encode(buffer) {
  let bits = 0;
  let value = 0;
  let out = '';
  for (const byte of buffer) {
    value = (value << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      out += B32[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += B32[(value << (5 - bits)) & 31];
  return out;
}

export function base32Decode(text) {
  let bits = 0;
  let value = 0;
  const bytes = [];
  for (const char of text.replace(/[\s=-]/g, '').toUpperCase()) {
    const index = B32.indexOf(char);
    if (index < 0) throw new Error('not base32');
    value = (value << 5) | index;
    bits += 5;
    if (bits >= 8) {
      bytes.push((value >>> (bits - 8)) & 255);
      bits -= 8;
    }
  }
  return Buffer.from(bytes);
}

export function newTotpSecret() {
  return base32Encode(crypto.randomBytes(20));
}

const STEP_SECONDS = 30;

export function totpStep(nowMs = Date.now()) {
  return Math.floor(nowMs / 1000 / STEP_SECONDS);
}

/** RFC 6238 (HMAC-SHA1, 30 s, 6 digits) for one time step. */
export function totpCode(secret, step) {
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const digest = crypto.createHmac('sha1', base32Decode(secret)).update(counter).digest();
  const offset = digest[digest.length - 1] & 15;
  const binary = digest.readUInt32BE(offset) & 0x7fffffff;
  return String(binary % 1_000_000).padStart(6, '0');
}

/**
 * The step that ``code`` proves (within one step of now) and that is newer than ``lastStep``
 * (a code works once), or ``null``.
 */
export function matchTotp(secret, code, lastStep, nowMs = Date.now()) {
  if (!/^\d{6}$/.test(code)) return null;
  const current = totpStep(nowMs);
  let found = null;
  for (const step of [current - 1, current, current + 1]) {
    if (safeEqual(totpCode(secret, step), code) && step > lastStep) found = step;
  }
  return found;
}

export function otpauthUri({ issuer, account, secret }) {
  const label = encodeURIComponent(`${issuer}:${account}`);
  return `otpauth://totp/${label}?secret=${secret}&issuer=${encodeURIComponent(issuer)}&algorithm=SHA1&digits=6&period=30`;
}

// -------------------------------------------------------------------------- recovery codes

const CODE_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789';

export function newRecoveryCode() {
  const pick = () => CODE_ALPHABET[crypto.randomInt(CODE_ALPHABET.length)];
  const part = () => Array.from({ length: 5 }, pick).join('');
  return `${part()}-${part()}`;
}

export function normalizeRecoveryCode(text) {
  return String(text).trim().toLowerCase().replace(/\s+/g, '');
}

// ----------------------------------------------------------------------- TOTP key (AES-GCM)

/**
 * Encrypts the TOTP secrets. ``keys`` is ``{current, previous?}`` (base64, 32 bytes each);
 * every value carries the id of the key that made it, so after a key change old values still
 * open until ``rotate-key`` has re-encrypted them.
 */
export class SecretBox {
  constructor({ current, previous = null }) {
    this.keys = new Map();
    for (const text of [current, previous]) {
      if (!text) continue;
      const key = Buffer.from(text, 'base64');
      if (key.length !== 32) throw new Error('the TOTP key must be 32 bytes (base64)');
      this.keys.set(SecretBox.idOf(key), key);
    }
    this.currentId = SecretBox.idOf(Buffer.from(current, 'base64'));
  }

  static idOf(key) {
    return sha256(key).slice(0, 8);
  }

  static newKey() {
    return crypto.randomBytes(32).toString('base64');
  }

  seal(plain) {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv('aes-256-gcm', this.keys.get(this.currentId), iv);
    const data = Buffer.concat([cipher.update(plain, 'utf8'), cipher.final()]);
    const tag = cipher.getAuthTag();
    return [this.currentId, ...[iv, tag, data].map((b) => b.toString('base64url'))].join('.');
  }

  open(sealed) {
    const [id, iv, tag, data] = String(sealed).split('.');
    const key = this.keys.get(id);
    if (!key || !data) throw new Error('the TOTP secret was made with an unknown key');
    const decipher = crypto.createDecipheriv('aes-256-gcm', key, Buffer.from(iv, 'base64url'));
    decipher.setAuthTag(Buffer.from(tag, 'base64url'));
    return Buffer.concat([
      decipher.update(Buffer.from(data, 'base64url')),
      decipher.final(),
    ]).toString('utf8');
  }

  needsRotation(sealed) {
    return !String(sealed).startsWith(`${this.currentId}.`);
  }

  /** A keyed tag for values we hand out in a form and check on the way back. */
  sign(text) {
    return crypto
      .createHmac('sha256', this.keys.get(this.currentId))
      .update(text)
      .digest('base64url');
  }
}
