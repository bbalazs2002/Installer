// The browser-facing routes (UI port).

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { AuthError, normalizeEmail } from './auth.js';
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
import { isBrandPath } from './brand.js';
import { DEFAULT_LANG, LANGS, translator } from './i18n.js';
import * as pages from './pages.js';

const STATIC = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'static');
const STATIC_TYPES = { 'style.css': 'text/css; charset=utf-8', 'login.js': 'text/javascript; charset=utf-8', 'setup.js': 'text/javascript; charset=utf-8', 'logo.svg': 'image/svg+xml' };
const AUTHORIZE_PARAMS = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method'];

/** The address of an application: the origin of its first registered redirect address. */
const originOf = (client) => {
  try {
    return new URL(client.redirect_uris?.[0] ?? '').origin;
  } catch {
    return '';
  }
};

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
    const here = req.method === 'GET' || /^\/(login|setup\/|invite\/)/.test(req.url) ? req.url : '/';
    const ctx = {
      req,
      cookies,
      csrf: token.value,
      freshCsrf: token.fresh,
      device,
      ip: clientIp(req, config.trustedProxies),
      here,
      cookieLang: LANGS.includes(cookies.lang) ? cookies.lang : null,
    };
    useBrand(ctx, null);
    return ctx;
  }

  /**
   * Makes the request show an application's look (``brand`` from ``auth.brandOf``) or, with null,
   * the default. The language: the visitor's choice, else the application's default, else English.
   */
  function useBrand(ctx, brand) {
    const lang = ctx.cookieLang ?? brand?.meta.defaultLanguage ?? DEFAULT_LANG;
    const t = translator(lang);
    const tagline = brand?.meta.tagline ?? {};
    ctx.lang = lang;
    ctx.t = t;
    ctx.view = {
      t,
      lang,
      here: ctx.here,
      domain: new URL(config.publicUrl).hostname,
      brand: brand
        ? {
            id: brand.client.id,
            name: brand.client.display_name,
            version: brand.version,
            styled: brand.styled,
            base: brand.meta.base ?? 'default',
            logo: brand.meta.logo ?? null,
            tagline: tagline[lang] ?? tagline.en ?? '',
            homepage: brand.meta.homepage || originOf(brand.client),
          }
        : null,
    };
  }

  /** The look of the application a ``next`` address (``/authorize?client_id=...``) is for. */
  async function useBrandOfNext(ctx, next) {
    const invite = /^\/invite\/([A-Za-z0-9_-]{20,128})(?:\?|$)/.exec(next);
    if (invite) {
      const found = await auth.findInvitation(invite[1]);
      const look = found ? await auth.brandOf(found.client_id) : null;
      if (look) useBrand(ctx, look);
      return look;
    }
    if (!next.startsWith('/authorize?')) return null;
    const id = new URL(next, config.publicUrl).searchParams.get('client_id') ?? '';
    const brand = await auth.brandOf(id);
    if (brand) useBrand(ctx, brand);
    return brand;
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
    const brand = await useBrandOfNext(ctx, next);
    const appName = brand?.client.display_name ?? '';
    return page(ctx, pages.loginPage({ view: ctx.view, csrf: ctx.csrf, next: url.searchParams.get('next') ? next : '', appName }));
  }

  async function loginCheck(ctx) {
    const body = await readBody(ctx.req);
    csrfCheck.verify(ctx.req, ctx.cookies, body._csrf);
    await useBrandOfNext(ctx, safeNext(body.next));
    const result = await auth.loginCheck({ email: body.email, password: body.password, ip: ctx.ip });
    if (result.blocked) return json({ ok: false, error: ctx.t('Too many failed attempts. Try again later.') }, 429);
    return json(result.ok ? { ok: true } : { ok: false, error: ctx.t('Wrong e-mail address or password.') });
  }

  async function loginPost(ctx) {
    const body = await form(ctx);
    const next = safeNext(body.next);
    await useBrandOfNext(ctx, next);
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
        ? ctx.t('Too many failed attempts. Try again later.')
        : ctx.t('The sign-in failed. Check your details and the code.');
      return page(ctx, pages.loginPage({ view: ctx.view, csrf: ctx.csrf, next: body.next ? next : '', error, email: String(body.email ?? ''), appName: ctx.view.brand?.name ?? '' }), 401);
    }
    return finish(ctx, setSession(redirect(next), result.token));
  }

  async function logout(ctx) {
    await form(ctx);
    if (ctx.device) await auth.logoutDevice(ctx.device.id, ctx.device.user_id, ctx.ip);
    return finish(ctx, clearSession(html(pages.loggedOutPage({ view: ctx.view }))));
  }

  /**
   * A sign-out an application started: ``GET /logout?client_id=...&redirect_uri=...&state=...``.
   * It ends this browser's session (and with it every application's session on this device),
   * then sends the person back to the address the application gave, if that is one registered for
   * it. Any other case shows the "signed out" page and redirects nowhere.
   */
  async function logoutFromApplication(ctx, url) {
    const id = url.searchParams.get('client_id') ?? '';
    const address = url.searchParams.get('redirect_uri') ?? '';
    const client = id ? await auth.getClient(id) : null;
    const valid = Boolean(client && !client.disabled_at && address && client.logout_redirect_uris.includes(address));
    if (ctx.device) await auth.logoutDevice(ctx.device.id, ctx.device.user_id, ctx.ip, client && !client.disabled_at ? client.id : null);
    if (!valid) return finish(ctx, clearSession(html(pages.loggedOutPage({ view: ctx.view }))));
    const target = new URL(address);
    const state = url.searchParams.get('state');
    if (state) target.searchParams.set('state', state);
    return finish(ctx, clearSession(redirect(target.toString())));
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

  /** Where a refusal goes: back to the application, as OAuth 2.0 says (only after ``checkAuthorize``). */
  function deniedUrl(params) {
    const target = new URL(params.redirect_uri);
    target.searchParams.set('error', 'access_denied');
    target.searchParams.set('state', params.state);
    return target.toString();
  }

  /** The request that started this, to continue it at the sign-in page after another account is chosen. */
  function authorizeAddress(params) {
    return `/authorize?${new URLSearchParams(Object.entries(params)).toString()}`;
  }

  async function noAccess(ctx, client, params, message) {
    useBrand(ctx, await auth.brandOf(client.id));
    return page(
      ctx,
      pages.noAccessPage({
        view: ctx.view,
        csrf: ctx.csrf,
        user: ctx.device,
        message,
        backHref: deniedUrl(params),
        switchAction: '/authorize/switch',
        hidden: params,
      }),
      403,
    );
  }

  async function authorizeGet(ctx, url) {
    const params = authorizeParams(Object.fromEntries(url.searchParams));
    const checked = await auth.checkAuthorize(params);
    if (checked.error) return page(ctx, pages.errorPage({ view: ctx.view, message: ctx.t(checked.error) }), 400);
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const { client } = checked;
    if (!(await auth.hasAccess(client, ctx.device.user_id))) {
      return noAccess(ctx, client, params, ctx.t('You have no access to this application: {app}.', { app: client.display_name }));
    }
    if (await auth.hasLink(ctx.device.user_id, client.id)) return toApplication(ctx, client, params);
    useBrand(ctx, await auth.brandOf(client.id));
    return page(ctx, pages.connectPage({ view: ctx.view, csrf: ctx.csrf, client, user: ctx.device, params, cancelHref: deniedUrl(params) }));
  }

  async function authorizeConfirm(ctx) {
    const body = await form(ctx);
    const params = authorizeParams(body);
    const checked = await auth.checkAuthorize(params);
    if (checked.error) return page(ctx, pages.errorPage({ view: ctx.view, message: ctx.t(checked.error) }), 400);
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    if (!(await auth.hasAccess(checked.client, ctx.device.user_id))) {
      return noAccess(ctx, checked.client, params, ctx.t('You have no access to this application: {app}.', { app: checked.client.display_name }));
    }
    await auth.link(ctx.device.user_id, checked.client.id, ctx.ip);
    return toApplication(ctx, checked.client, params);
  }

  /** *Use another account*: sign out of this device and continue the same request at the sign-in page. */
  async function authorizeSwitch(ctx) {
    const body = await form(ctx);
    const params = authorizeParams(body);
    const checked = await auth.checkAuthorize(params);
    if (checked.error) return page(ctx, pages.errorPage({ view: ctx.view, message: ctx.t(checked.error) }), 400);
    if (ctx.device) await auth.logoutDevice(ctx.device.id, ctx.device.user_id, ctx.ip);
    return finish(ctx, clearSession(redirect(`/login?next=${encodeURIComponent(authorizeAddress(params))}`)));
  }

  // ------------------------------------------------------------------------------ invitations

  const invitationGone = (ctx) =>
    invalidLink(ctx, ctx.t('The invitation has expired or was already used. Ask the maintainer for a new one.'), 404);

  /** The invitation of ``token`` (if it can still be accepted), the page wearing its application's look. */
  async function inviteOf(ctx, token) {
    const invitation = await auth.findInvitation(token);
    if (invitation) useBrand(ctx, await auth.brandOf(invitation.client_id));
    return invitation;
  }

  const appNameOf = (ctx, invitation) => ctx.view.brand?.name ?? invitation.client_id;

  /** Opening the link changes nothing. Who the address belongs to decides the page. */
  async function inviteGet(ctx, token) {
    const invitation = await inviteOf(ctx, token);
    if (!invitation) return invitationGone(ctx);
    const app = appNameOf(ctx, invitation);
    if (invitation.user) {
      if (!ctx.device) return finish(ctx, redirect(`/login?next=${encodeURIComponent(`/invite/${token}`)}`));
      if (ctx.device.user_id !== invitation.user.id) {
        return page(
          ctx,
          pages.noAccessPage({
            view: ctx.view,
            csrf: ctx.csrf,
            user: ctx.device,
            heading: ctx.t('This invitation is for another account'),
            message: ctx.t('The invitation to {app} was made for another e-mail address.', { app }),
            switchAction: `/invite/${token}/switch`,
          }),
          403,
        );
      }
      return page(ctx, pages.inviteAcceptPage({ view: ctx.view, csrf: ctx.csrf, token, user: ctx.device, app }));
    }
    const secret = auth.newSetupSecret();
    return page(ctx, inviteForm(ctx, token, invitation, secret, auth.setupTag(token, secret), {}));
  }

  function inviteForm(ctx, token, invitation, secret, tag, { error: problem = '', name = null } = {}) {
    return pages.setupPage({
      view: ctx.view,
      csrf: ctx.csrf,
      token,
      setup: { reset_password: true, reset_totp: true, email: invitation.email, name: invitation.name ?? '' },
      secret,
      tag,
      issuer: config.issuer,
      error: problem,
      invite: { app: appNameOf(ctx, invitation), name: name ?? invitation.name ?? '' },
    });
  }

  async function inviteCheck(ctx, token) {
    const body = await readBody(ctx.req);
    csrfCheck.verify(ctx.req, ctx.cookies, body._csrf);
    await inviteOf(ctx, token);
    try {
      await auth.checkInvitationSetup(token, body, body.step === 'password' ? 'password' : 'all');
      return json({ ok: true });
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return json({ ok: false, error: ctx.t(error.message), field: error.code });
    }
  }

  /** A new person accepts: the account, the access and the link are made, the device is signed in. */
  async function invitePost(ctx, token) {
    const body = await form(ctx);
    const invitation = await inviteOf(ctx, token);
    if (!invitation || invitation.user) return invitationGone(ctx);
    try {
      const done = await auth.acceptInvitationAsNew(token, body, { ip: ctx.ip, userAgent: ctx.req.headers['user-agent'] });
      useBrand(ctx, await auth.brandOf(done.client.id));
      const reply = html(pages.recoveryCodesPage({ view: ctx.view, codes: done.recoveryCodes, email: done.email, next: ctx.view.brand?.homepage || originOf(done.client) || '/profile' }));
      return finish(ctx, setSession(reply, done.token));
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      if (!(await auth.findInvitation(token)) || error.code === 'expired') return invitationGone(ctx);
      // The secret the person scanned stays: a new one would invalidate the QR code on the phone.
      return page(ctx, inviteForm(ctx, token, invitation, body.secret ?? '', body.tag ?? '', { error: ctx.t(error.message), name: body.name }), 400);
    }
  }

  async function inviteAccept(ctx, token) {
    const body = await form(ctx);
    void body;
    const invitation = await inviteOf(ctx, token);
    if (!invitation) return invitationGone(ctx);
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    try {
      const done = await auth.acceptInvitation(token, ctx.device.user_id, ctx.ip);
      useBrand(ctx, await auth.brandOf(done.client.id));
      return finish(ctx, redirect(ctx.view.brand?.homepage || originOf(done.client) || '/profile'));
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return invitationGone(ctx);
    }
  }

  /** *Use another account* on an invitation: sign out of the device, open the link again. */
  async function inviteSwitch(ctx, token) {
    await form(ctx);
    if (ctx.device) await auth.logoutDevice(ctx.device.id, ctx.device.user_id, ctx.ip);
    return finish(ctx, clearSession(redirect(`/invite/${token}`)));
  }

  // -------------------------------------------------------------------------------- setup

  /** The setup of ``token`` with the look of the application the invite belongs to. */
  async function setupOf(ctx, token) {
    const setup = await auth.findSetup(token);
    if (setup?.client_id) useBrand(ctx, await auth.brandOf(setup.client_id));
    return setup;
  }

  const invalidLink = (ctx, message, status) =>
    page(
      ctx,
      pages.errorPage({ view: ctx.view, message, title: ctx.t('Invalid link'), page: 'setup-invalid' }),
      status,
    );

  async function setupGet(ctx, token) {
    const setup = await setupOf(ctx, token);
    if (!setup) {
      return invalidLink(ctx, ctx.t('The link has expired or was already used. Ask the maintainer for a new one.'), 404);
    }
    const secret = setup.reset_totp ? auth.newSetupSecret() : '';
    return page(
      ctx,
      pages.setupPage({
        view: ctx.view,
        csrf: ctx.csrf,
        token,
        setup,
        secret,
        tag: secret ? auth.setupTag(token, secret) : '',
        issuer: config.issuer,
      }),
    );
  }

  /** The check the setup page's script makes before it moves on (it changes nothing). */
  async function setupCheck(ctx, token) {
    const body = await readBody(ctx.req);
    csrfCheck.verify(ctx.req, ctx.cookies, body._csrf);
    await setupOf(ctx, token);
    try {
      await auth.checkSetup(token, body, body.step === 'password' ? 'password' : 'all');
      return json({ ok: true });
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return json({ ok: false, error: ctx.t(error.message), field: error.code });
    }
  }

  async function setupPost(ctx, token) {
    const body = await form(ctx);
    const setup = await setupOf(ctx, token);
    try {
      const done = await auth.completeSetup(token, body);
      return finish(ctx, html(pages.recoveryCodesPage({ view: ctx.view, codes: done.recoveryCodes, email: done.email })));
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      const still = await auth.findSetup(token);
      if (!still || error.code === 'expired') return invalidLink(ctx, ctx.t(error.message), 400);
      // A new secret would invalidate the QR the person just scanned: the form carries the old one.
      return page(
        ctx,
        pages.setupPage({
          view: ctx.view,
          csrf: ctx.csrf,
          token,
          setup: still ?? setup,
          secret: body.secret ?? '',
          tag: body.tag ?? '',
          issuer: config.issuer,
          error: ctx.t(error.message),
        }),
        400,
      );
    }
  }

  // ------------------------------------------------------------------------------- profile

  async function profileView(ctx, extra = {}, status = 200) {
    const data = await auth.profile(ctx.device.user_id, ctx.device.id);
    const message = { ...extra };
    // ``/profile?client_id=<client>``: a way back to that application.
    const id = new URL(ctx.req.url, config.publicUrl).searchParams.get('client_id');
    const look = id ? await auth.brandOf(id) : null;
    const address = look ? look.meta.homepage || originOf(look.client) : '';
    if (address) message.back = { name: look.client.display_name, href: address };
    if (message.notice) message.notice = ctx.t(message.notice);
    return page(ctx, pages.profilePage({ view: ctx.view, csrf: ctx.csrf, data, ...message }), status);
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
      return profileView(ctx, { error: ctx.t(error.message) }, 400);
    }
  }

  async function reauth(ctx, body) {
    const ok = await auth.reauthenticate(ctx.device.user_id, body.current_password, {
      code: body.current_code,
      recovery: body.current_code,
      ip: ctx.ip,
    });
    if (!ok) throw new AuthError('The current password or code does not match.', 'reauth');
  }

  const profileRoutes = {
    'POST /profile/name': (ctx) =>
      profileAction(ctx, (b) => auth.rename(ctx.device.user_id, b.name), 'The name was saved.'),
    'POST /profile/email': (ctx) =>
      profileAction(
        ctx,
        async (b) => {
          await reauth(ctx, b);
          await auth.changeEmail(ctx.device.user_id, b.email, ctx.ip);
        },
        'The e-mail address was changed.',
      ),
    'POST /profile/password': (ctx) =>
      profileAction(
        ctx,
        async (b) => {
          if (b.password !== b.password2) throw new AuthError('The two passwords do not match.', 'bad_password');
          await reauth(ctx, b);
          await auth.changePassword(ctx.device.user_id, b.password, ctx.ip);
        },
        'The password was changed.',
      ),
    'POST /profile/delete': (ctx) =>
      profileAction(ctx, async (b) => {
        const user = await auth.getUser(ctx.device.user_id);
        if (normalizeEmail(b.confirm_email ?? '') !== user.email) {
          throw new AuthError('The e-mail address does not match.', 'bad_confirm');
        }
        await reauth(ctx, b);
        await auth.deleteUser(user.id);
        return clearSession(html(pages.accountDeletedPage({ view: ctx.view })));
      }),
    'POST /profile/recovery': (ctx) =>
      profileAction(ctx, async (b) => {
        await reauth(ctx, b);
        return html(pages.newCodesPage({ view: ctx.view, codes: await auth.newRecoveryCodes(ctx.device.user_id, ctx.ip) }));
      }),
    'POST /profile/unlink': (ctx) =>
      profileAction(ctx, (b) => auth.unlink(ctx.device.user_id, b.client_id, ctx.ip), 'The application was disconnected.'),
    'POST /profile/logout-others': (ctx) =>
      profileAction(ctx, () => auth.logoutOtherDevices(ctx.device.user_id, ctx.device.id, ctx.ip), 'You were signed out of the other devices.'),
    'POST /profile/logout-everywhere': (ctx) =>
      profileAction(ctx, async () => {
        await auth.logoutEverywhere(ctx.device.user_id, ctx.ip);
        return clearSession(html(pages.loggedOutPage({ view: ctx.view })));
      }),
  };

  async function rebindGet(ctx) {
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const { secret, tag } = auth.newRebind(ctx.device.user_id);
    return page(ctx, pages.rebindPage({ view: ctx.view, csrf: ctx.csrf, secret, tag, account: ctx.device.email, issuer: config.issuer }));
  }

  async function rebindPost(ctx) {
    const missing = needLogin(ctx);
    if (missing) return finish(ctx, missing);
    const body = await form(ctx);
    try {
      await reauth(ctx, body);
      await auth.rebindTotp(ctx.device.user_id, body, ctx.ip);
      return profileView(ctx, { notice: 'The new authenticator app is set up.' });
    } catch (error) {
      if (!(error instanceof AuthError)) throw error;
      return page(
        ctx,
        pages.rebindPage({ view: ctx.view, csrf: ctx.csrf, secret: body.secret ?? '', tag: body.tag ?? '', account: ctx.device.email, issuer: config.issuer, error: ctx.t(error.message) }),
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

  /** ``/brand/<client>/<file>``: what an application gave for its pages (public, from the database). */
  async function brandFile(url) {
    const match = /^\/brand\/([a-z][a-z0-9-]{0,40})\/(.+)$/.exec(url.pathname);
    let file = null;
    if (match) {
      let name = '';
      try {
        name = decodeURIComponent(match[2]);
      } catch {
        name = '';
      }
      if (isBrandPath(name)) {
        const brand = await auth.brandOf(match[1]);
        if (brand) file = await auth.brandFile(match[1], name);
        if (file) {
          const current = url.searchParams.get('v') === brand.version;
          return new Reply(200, file.body, {
            'Content-Type': file.content_type,
            'Cache-Control': current ? 'public, max-age=31536000, immutable' : 'public, max-age=300',
            // A file of an application is opened nowhere as a page: no script, no frame, nothing.
            'Content-Security-Policy': file.content_type === 'image/svg+xml' ? "default-src 'none'; style-src 'unsafe-inline'; sandbox" : "default-src 'none'; sandbox",
          });
        }
      }
    }
    return new Reply(404, 'Page not found.', { 'Content-Type': 'text/plain; charset=utf-8' });
  }

  // -------------------------------------------------------------------------------- router

  return async function handle(req) {
    const url = new URL(req.url, config.publicUrl);
    const route = `${req.method} ${url.pathname}`;
    if (req.method === 'GET' && url.pathname === '/healthz') return json({ ok: true });
    if (req.method === 'GET' && url.pathname.startsWith('/static/')) {
      return staticFile(url.pathname.slice('/static/'.length)) ?? new Reply(404, 'Page not found.');
    }
    if (req.method === 'GET' && url.pathname.startsWith('/brand/')) return brandFile(url);
    if (url.pathname.startsWith('/api/')) return new Reply(404, 'Page not found.');
    const ctx = await context(req);
    const lang = /^\/lang\/([a-z]{2})$/.exec(url.pathname);
    if (lang && req.method === 'GET') {
      if (!LANGS.includes(lang[1])) return new Reply(404, 'Page not found.', { 'Content-Type': 'text/plain; charset=utf-8' });
      const reply = redirect(safeNext(url.searchParams.get('next') ?? '/'));
      reply.setCookie(cookieHeader('lang', lang[1], { secure, maxAge: 365 * 86400, httpOnly: false }));
      return finish(ctx, reply);
    }
    if (route === 'GET /') return finish(ctx, redirect(ctx.device ? '/profile' : '/login'));
    if (route === 'GET /login') return loginGet(ctx, url);
    if (route === 'POST /login/check') return loginCheck(ctx);
    if (route === 'POST /login') return loginPost(ctx);
    if (route === 'POST /logout') return logout(ctx);
    if (route === 'GET /logout') return logoutFromApplication(ctx, url);
    if (route === 'GET /authorize') return authorizeGet(ctx, url);
    if (route === 'POST /authorize/confirm') return authorizeConfirm(ctx);
    if (route === 'POST /authorize/switch') return authorizeSwitch(ctx);
    const invite = /^\/invite\/([A-Za-z0-9_-]{20,128})(\/(?:check|accept|switch))?$/.exec(url.pathname);
    if (invite) {
      const [, token, action] = invite;
      if (req.method === 'GET' && !action) return inviteGet(ctx, token);
      if (req.method === 'POST' && !action) return invitePost(ctx, token);
      if (req.method === 'POST' && action === '/check') return inviteCheck(ctx, token);
      if (req.method === 'POST' && action === '/accept') return inviteAccept(ctx, token);
      if (req.method === 'POST' && action === '/switch') return inviteSwitch(ctx, token);
    }
    const setup = /^\/setup\/([A-Za-z0-9_-]{20,128})$/.exec(url.pathname);
    const setupCheckRoute = /^\/setup\/([A-Za-z0-9_-]{20,128})\/check$/.exec(url.pathname);
    if (setupCheckRoute && req.method === 'POST') return setupCheck(ctx, setupCheckRoute[1]);
    if (setup && req.method === 'GET') return setupGet(ctx, setup[1]);
    if (setup && req.method === 'POST') return setupPost(ctx, setup[1]);
    if (route === 'GET /profile') {
      return needLogin(ctx) ?? profileView(ctx);
    }
    if (route === 'GET /profile/totp') return rebindGet(ctx);
    if (route === 'POST /profile/totp') return rebindPost(ctx);
    if (profileRoutes[route]) return profileRoutes[route](ctx);
    return new Reply(404, 'Page not found.', { 'Content-Type': 'text/plain; charset=utf-8' });
  };
}

export { HttpError };
