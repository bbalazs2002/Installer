// The small HTTP toolkit both servers share: request parsing, cookies, CSRF, headers.

import crypto from 'node:crypto';
import { randomToken, safeEqual } from './crypto.js';

const MAX_BODY = 64 * 1024;

export class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export const SECURITY_HEADERS = {
  'Content-Security-Policy':
    "default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'",
  'X-Content-Type-Options': 'nosniff',
  // Not 'no-referrer': with it a browser sends 'Origin: null' on form posts, which the CSRF
  // check (rightly) refuses.
  'Referrer-Policy': 'same-origin',
  'X-Frame-Options': 'DENY',
  'Cache-Control': 'no-store',
  'Cross-Origin-Opener-Policy': 'same-origin',
};

export function parseCookies(header) {
  const cookies = {};
  for (const part of String(header ?? '').split(';')) {
    const at = part.indexOf('=');
    if (at < 0) continue;
    const name = part.slice(0, at).trim();
    if (name && !(name in cookies)) cookies[name] = decodeURIComponent(part.slice(at + 1).trim());
  }
  return cookies;
}

export function cookieHeader(name, value, { secure, maxAge = null, httpOnly = true } = {}) {
  const parts = [`${name}=${encodeURIComponent(value)}`, 'Path=/', 'SameSite=Lax'];
  if (httpOnly) parts.push('HttpOnly');
  if (secure) parts.push('Secure');
  if (maxAge !== null) parts.push(`Max-Age=${maxAge}`);
  return parts.join('; ');
}

function plainAddress(address) {
  return String(address ?? '').replace(/^::ffff:/, '');
}

/**
 * The client's address. ``X-Forwarded-For`` is believed only when the connection comes from a
 * trusted proxy, and then only its last element (the one the proxy itself added).
 */
export function clientIp(req, trusted) {
  const peer = plainAddress(req.socket.remoteAddress);
  const forwarded = req.headers['x-forwarded-for'];
  if (forwarded && trusted.includes(peer)) {
    const last = String(forwarded).split(',').pop().trim();
    if (last) return plainAddress(last);
  }
  return peer;
}

export async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw new HttpError(413, 'The request is too large.');
    chunks.push(chunk);
  }
  const text = Buffer.concat(chunks).toString('utf8');
  const type = String(req.headers['content-type'] ?? '').split(';')[0].trim();
  if (type === 'application/json') {
    try {
      const value = JSON.parse(text || '{}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    } catch {
      throw new HttpError(400, 'Invalid JSON.');
    }
  }
  return Object.fromEntries(new URLSearchParams(text));
}

export function basicAuthHeader(req) {
  return req.headers.authorization ?? '';
}

export class Reply {
  constructor(status = 200, body = '', headers = {}) {
    this.status = status;
    this.body = body;
    this.headers = headers;
    this.cookies = [];
  }

  setCookie(text) {
    this.cookies.push(text);
    return this;
  }
}

export function html(body, status = 200) {
  return new Reply(status, body, { 'Content-Type': 'text/html; charset=utf-8' });
}

export function json(value, status = 200, headers = {}) {
  return new Reply(status, JSON.stringify(value), { 'Content-Type': 'application/json; charset=utf-8', ...headers });
}

export function redirect(location, status = 303) {
  return new Reply(status, '', { Location: location });
}

export function send(res, reply) {
  const headers = { ...SECURITY_HEADERS, ...reply.headers };
  if (reply.cookies.length) headers['Set-Cookie'] = reply.cookies;
  res.writeHead(reply.status, headers);
  res.end(reply.body);
}

/** A path inside this service (never an address on another site). */
export function safeNext(value) {
  const text = String(value ?? '');
  if (!text.startsWith('/') || text.startsWith('//') || text.includes('\\') || /[\r\n]/.test(text)) return '/profile';
  return text;
}

export class Csrf {
  constructor({ secure, publicUrl }) {
    this.name = secure ? '__Host-csrf' : 'csrf';
    this.secure = secure;
    this.origin = new URL(publicUrl).origin;
  }

  /** The token of this browser: the cookie's value, or a new one (and the cookie to set). */
  token(cookies) {
    const have = cookies[this.name];
    if (have && /^[A-Za-z0-9_-]{30,}$/.test(have)) return { value: have, fresh: false };
    return { value: randomToken(24), fresh: true };
  }

  cookie(value) {
    return cookieHeader(this.name, value, { secure: this.secure });
  }

  /** Double-submit cookie plus the Origin check; throws 403 otherwise. */
  verify(req, cookies, submitted) {
    const origin = req.headers.origin;
    if (origin && origin !== this.origin) throw new HttpError(403, 'Invalid request (origin).');
    const cookie = cookies[this.name];
    const value = String(submitted ?? req.headers['x-csrf-token'] ?? '');
    if (!cookie || !value || !safeEqual(cookie, value)) {
      throw new HttpError(403, 'This page has expired, please reload it.');
    }
  }
}

export function escapeHtml(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}

export function tokenEquals(a, b) {
  return safeEqual(String(a), String(b));
}

export { crypto };
