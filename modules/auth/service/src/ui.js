// The browser-facing routes (UI port).

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { AuthError } from './auth.js';
import {
  Csrf,
  HttpError,
  Reply,
  clientIp,
  cookieHeader,
  html,
  json,
  parseCookies,
  readBody,
  redirect,
  safeNext,
} from './http.js';
import * as pages from './pages.js';

const STATIC = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'static');
const STATIC_TYPES = { 'style.css': 'text/css; charset=utf-8', 'login.js': 'text/javascript; charset=utf-8' };
const AUTHORIZE_PARAMS = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method'];

export function createUi({ auth, config }) {
  const secure = config.secureCookies;
  const sessionCookie = secure ? '__Host-auth_session' : 'auth_session';
  const csrfCheck = new Csrf({ secure, publicUrl: config.publicUrl });

  const setSession = (reply, token) =>
    reply.setCookie(cookieHeader(sessionCookie, token, { secure, maxAge: config.deviceSessionMaxDays * 86400 }));
  const clearSession = (reply) => reply.setCookie(cookieHeader(sessionCookie, '', { secure, maxAge: 0 }));

  /** The request's context: cookies, csrf token, ip, device session (if any). */
  async function context(req) {
    const cookies = parseCookies(req.headers.cookie);
    const token = csrfCheck.token(cookies);
    const device = await auth.findDeviceSession(cookies[sessionCookie]);
    if (device) await auth.touchDeviceSession(device);
    return { req, cookies, csrf: token.value, freshCsrf: token.fresh, device, ip: clientIp(req, config.trustedProxies) };
  }

  const finish = (ctx, reply) => {
    if (ctx.freshCsrf) reply.setCookie(csrfCheck.cookie(ctx.csrf));
    return reply;
  };

  const page = (ctx, body, status = 200) => finish(ctx, html(body, status));

  async function form(ctx) {
    const body = await readBody(ctx.req);
    csrfCheck.verify(ctx.req, ctx.cookies, body._csrf);
    return body;
  }

  const needLogin = (ctx) => {
    if (ctx.device) return null;
    const next = encodeURIComponent(ctx.req.url);
    return redirect(`/login?next=${next}`);
  };

  // ------------------------------------------------------------------------------- login

  async function loginGet(ctx, url) {
    const next = safeNext(url.searchParams.get('next') ?? '');
    if (ctx.device) return redirect(next);
    let appName = '';
    if (next.startsWith('/authorize?')) {
      const client = await auth.getClient(new URL(next, config.publicUrl).searchParams.get('client_id') ?? '');
      appName = client?.display_name ?? '';
    }
    return page(ctx, pages.loginPage({ csrf: ctx.csrf, next: url.searchParams.get('next') ? next : '', appName }));
  }

  async function loginCheck(ctx) {
    const body = await readBody(ctx.req);
    csrfCheck.verify(ctx.req, ctx.cookies, body._csrf);
    const result = await auth.loginCheck({ email: body.email, password: body.password, ip: ctx.ip });
    if (result.blocked) return json({ ok: false, error: 'Túl sok sikertelen próbálkozás. Próbáld később.' }, 429);
    return json(result.ok ? { ok: true } : { ok: false, error: 'Hibás e-mail cím vagy jelszó.' });
  }

  async function loginPost(ctx) {
    const body = await form(ctx);
    const next = safeNext(body.next);
    const result = await auth.login({
      email: body.email,
      password: body.password,
      code: body.code,
      recovery: body.recovery,
      ip: ctx.ip,
      userAgent: ctx.req.headers['user-agent'],
    });
    if (!result.ok) {
      const error = result.blocked
        ? 'Túl sok sikertelen próbálkozás. Próbáld később.'
        : 'A belépés nem sikerült. Ellenőrizd az adataidat és a kódot.';
      return page(ctx, pages.loginPage({ csrf: ctx.csrf, next: body.next ? next : '', error, email: String(body.email ?? '') }), 401);
    }
    return finish(ctx, setSession(redirect(next), result.token));
  }

  async function logout(ctx) {
    await form(ctx);
    if (ctx.device) await auth.logoutDevice(ctx.device.id, ctx.device.user_id, ctx.ip);
    return finish(ctx, clearSession(html(pages.loggedOutPage())));
  }

  // ------------------------------------------------------------------------------ authorize

  const authorizeParams = (source) => Object.fromEntries(AUTHORIZE_PARAMS.map((k) => [k, source[k] ?? '']));

  async function toApplication(ctx, client, params) {
    const code = await auth.issueCode({ client, device: ctx.device, params });
    const target = new URL(params.redirect_uri);
    target.searchParams.set('code', code);
    target.searchParams.set('state', params.state);
    return finish(ctx, redirect(target.toString()));
  }

  async function authorizeGet(ctx, url) {
    const params = authorizeParams(Object.fromEntries(url.searchParams));
    const checked = await auth.checkAuthorize(params);
    if (checked.error) return page(ctx, pages.errorPage(checked.error), 400);
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const { client } = checked;
    if (!(await auth.hasAccess(client, ctx.device.user_id))) {
      return page(ctx, pages.errorPage(`Nincs hozzáférésed ehhez az alkalmazáshoz: ${client.display_name}.`, 'Nincs hozzáférés'), 403);
    }
    if (await auth.hasLink(ctx.device.user_id, client.id)) return toApplication(ctx, client, params);
    return page(ctx, pages.connectPage({ csrf: ctx.csrf, client, user: ctx.device, params }));
  }

  async function authorizeConfirm(ctx) {
    const body = await form(ctx);
    const params = authorizeParams(body);
    const checked = await auth.checkAuthorize(params);
    if (checked.error) return page(ctx, pages.errorPage(checked.error), 400);
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    if (!(await auth.hasAccess(checked.client, ctx.device.user_id))) {
      return page(ctx, pages.errorPage('Nincs hozzáférésed ehhez az alkalmazáshoz.', 'Nincs hozzáférés'), 403);
    }
    await auth.link(ctx.device.user_id, checked.client.id, ctx.ip);
    return toApplication(ctx, checked.client, params);
  }

  // -------------------------------------------------------------------------------- setup

  async function setupGet(ctx, token) {
    const setup = await auth.findSetup(token);
    if (!setup) return page(ctx, pages.errorPage('A link lejárt vagy már felhasználták. Kérj újat a karbantartótól.', 'Érvénytelen link'), 404);
    const secret = setup.reset_totp ? auth.newSetupSecret() : '';
    return page(
      ctx,
      pages.setupPage({ csrf: ctx.csrf, setup, secret, tag: secret ? auth.setupTag(token, secret) : '', issuer: config.issuer }),
    );
  }

  async function setupPost(ctx, token) {
    const body = await form(ctx);
    try {
      const done = await auth.completeSetup(token, body);
      return finish(ctx, html(pages.recoveryCodesPage({ codes: done.recoveryCodes, email: done.email })));
    } catch (error) {
      if (!(error instanceof AuthError) || error.code === 'expired') {
        if (error instanceof AuthError) return page(ctx, pages.errorPage(error.message, 'Érvénytelen link'), 400);
        throw error;
      }
      const setup = await auth.findSetup(token);
      // A new secret would invalidate the QR the person just scanned: the form carries the old one.
      return page(
        ctx,
        pages.setupPage({ csrf: ctx.csrf, setup, secret: body.secret ?? '', tag: body.tag ?? '', issuer: config.issuer, error: error.message }),
        400,
      );
    }
  }

  // ------------------------------------------------------------------------------- profile

  async function profileView(ctx, extra = {}, status = 200) {
    const data = await auth.profile(ctx.device.user_id, ctx.device.id);
    return page(ctx, pages.profilePage({ csrf: ctx.csrf, data, ...extra }), status);
  }

  /** A profile action; an AuthError shows on the profile page, nothing else is caught. */
  async function profileAction(ctx, work, okText) {
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const body = await form(ctx);
    try {
      const result = await work(body);
      if (result instanceof Reply) return finish(ctx, result);
      return profileView(ctx, { notice: okText });
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return profileView(ctx, { error: error.message }, 400);
    }
  }

  async function reauth(ctx, body) {
    const ok = await auth.reauthenticate(ctx.device.user_id, body.current_password, {
      code: body.current_code,
      recovery: body.current_code,
      ip: ctx.ip,
    });
    if (!ok) throw new AuthError('A jelenlegi jelszó vagy kód nem egyezik.', 'reauth');
  }

  const profileRoutes = {
    'POST /profile/name': (ctx) =>
      profileAction(ctx, (b) => auth.rename(ctx.device.user_id, b.name), 'A név mentve.'),
    'POST /profile/email': (ctx) =>
      profileAction(
        ctx,
        async (b) => {
          await reauth(ctx, b);
          await auth.changeEmail(ctx.device.user_id, b.email, ctx.ip);
        },
        'Az e-mail cím módosítva.',
      ),
    'POST /profile/password': (ctx) =>
      profileAction(
        ctx,
        async (b) => {
          await reauth(ctx, b);
          await auth.changePassword(ctx.device.user_id, b.password, ctx.ip);
        },
        'A jelszó módosítva.',
      ),
    'POST /profile/recovery': (ctx) =>
      profileAction(ctx, async (b) => {
        await reauth(ctx, b);
        return html(pages.newCodesPage({ codes: await auth.newRecoveryCodes(ctx.device.user_id, ctx.ip) }));
      }),
    'POST /profile/unlink': (ctx) =>
      profileAction(ctx, (b) => auth.unlink(ctx.device.user_id, b.client_id, ctx.ip), 'Az alkalmazás szétkapcsolva.'),
    'POST /profile/logout-others': (ctx) =>
      profileAction(ctx, () => auth.logoutOtherDevices(ctx.device.user_id, ctx.device.id, ctx.ip), 'Kiléptél a többi eszközről.'),
    'POST /profile/logout-everywhere': (ctx) =>
      profileAction(ctx, async () => {
        await auth.logoutEverywhere(ctx.device.user_id, ctx.ip);
        return clearSession(html(pages.loggedOutPage()));
      }),
  };

  async function rebindGet(ctx) {
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const { secret, tag } = auth.newRebind(ctx.device.user_id);
    return page(ctx, pages.rebindPage({ csrf: ctx.csrf, secret, tag, account: ctx.device.email, issuer: config.issuer }));
  }

  async function rebindPost(ctx) {
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const body = await form(ctx);
    try {
      await reauth(ctx, body);
      await auth.rebindTotp(ctx.device.user_id, body, ctx.ip);
      return profileView(ctx, { notice: 'Az új hitelesítő alkalmazás beállítva.' });
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return page(
        ctx,
        pages.rebindPage({ csrf: ctx.csrf, secret: body.secret ?? '', tag: body.tag ?? '', account: ctx.device.email, issuer: config.issuer, error: error.message }),
        400,
      );
    }
  }

  // ------------------------------------------------------------------------------- statics

  function staticFile(name) {
    const type = STATIC_TYPES[name];
    if (!type) return null;
    return new Reply(200, fs.readFileSync(path.join(STATIC, name)), {
      'Content-Type': type,
      'Cache-Control': 'public, max-age=3600',
    });
  }

  // -------------------------------------------------------------------------------- router

  return async function handle(req) {
    const url = new URL(req.url, config.publicUrl);
    const route = `${req.method} ${url.pathname}`;
    if (req.method === 'GET' && url.pathname === '/healthz') return json({ ok: true });
    if (req.method === 'GET' && url.pathname.startsWith('/static/')) {
      return staticFile(url.pathname.slice('/static/'.length)) ?? new Reply(404, 'Nincs ilyen oldal.');
    }
    if (url.pathname.startsWith('/api/')) return new Reply(404, 'Nincs ilyen oldal.');
    const ctx = await context(req);
    if (route === 'GET /') return finish(ctx, redirect(ctx.device ? '/profile' : '/login'));
    if (route === 'GET /login') return loginGet(ctx, url);
    if (route === 'POST /login/check') return loginCheck(ctx);
    if (route === 'POST /login') return loginPost(ctx);
    if (route === 'POST /logout') return logout(ctx);
    if (route === 'GET /authorize') return authorizeGet(ctx, url);
    if (route === 'POST /authorize/confirm') return authorizeConfirm(ctx);
    const setup = /^\/setup\/([A-Za-z0-9_-]{20,128})$/.exec(url.pathname);
    if (setup && req.method === 'GET') return setupGet(ctx, setup[1]);
    if (setup && req.method === 'POST') return setupPost(ctx, setup[1]);
    if (route === 'GET /profile') {
      return needLogin(ctx) ?? profileView(ctx);
    }
    if (route === 'GET /profile/totp') return rebindGet(ctx);
    if (route === 'POST /profile/totp') return rebindPost(ctx);
    if (profileRoutes[route]) return profileRoutes[route](ctx);
    return new Reply(404, 'Nincs ilyen oldal.', { 'Content-Type': 'text/plain; charset=utf-8' });
  };
}

export { HttpError };
