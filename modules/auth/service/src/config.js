// The configuration comes from the environment, which the installer module writes into
// ``service.env`` (mode 600). Nothing secret is ever printed.

function need(env, name) {
  const value = env[name];
  if (!value) throw new Error(`${name} is not set`);
  return value;
}

function number(env, name, fallback, { min = 1 } = {}) {
  const raw = env[name];
  if (raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < min) throw new Error(`${name} must be a number >= ${min}`);
  return value;
}

export function loadConfig(env = process.env) {
  const publicUrl = need(env, 'PUBLIC_URL').replace(/\/+$/, '');
  if (!/^https?:\/\//.test(publicUrl)) throw new Error('PUBLIC_URL must be an http(s) address');
  return {
    publicUrl,
    secureCookies: publicUrl.startsWith('https://'),
    databaseUrl: need(env, 'DATABASE_URL'),
    totpKey: need(env, 'TOTP_KEY'),
    totpKeyPrevious: env.TOTP_KEY_PREVIOUS || null,
    uiPort: number(env, 'UI_PORT', 2590),
    apiPort: number(env, 'API_PORT', 2591),
    host: env.LISTEN_HOST || '0.0.0.0',
    // Only these addresses are believed when they send X-Forwarded-For (the last element).
    trustedProxies: (env.TRUSTED_PROXIES || '127.0.0.1,::1').split(',').map((s) => s.trim()),
    deviceSessionIdleDays: number(env, 'DEVICE_SESSION_IDLE_DAYS', 14),
    deviceSessionMaxDays: number(env, 'DEVICE_SESSION_MAX_DAYS', 90),
    appCheckMaxSeconds: number(env, 'APP_CHECK_MAX_SECONDS', 60),
    loginMaxFailures: number(env, 'LOGIN_MAX_FAILURES', 5),
    ipLockoutMinutes: number(env, 'IP_LOCKOUT_MINUTES', 15),
    inviteValidHours: number(env, 'INVITE_VALID_HOURS', 72),
    hashConcurrency: number(env, 'HASH_CONCURRENCY', 2),
    issuer: env.TOTP_ISSUER || new URL(publicUrl).hostname,
  };
}

export const VERSION = '1.3.1';
