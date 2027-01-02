// The pages (English, or Hungarian by the visitor's choice; no external resource, no inline
// script). Everything that reaches a page goes through ``escapeHtml``.
//
// The ids and classes are a public contract (modules/auth/docs/theming.md): an application styles
// its sign-in and registration pages through them. They are never removed or renamed in a minor
// release. Every page gets a ``view``: ``{ t, lang, here, domain, brand }`` (the translator, the
// language, the path to come back to, this service's domain, the application's look or null).

import qrcode from 'qrcode-generator';
import { MIN_PASSWORD } from './auth.js';
import { escapeHtml as h } from './http.js';
import { otpauthUri } from './crypto.js';

const LANG_NAMES = { en: 'English', hu: 'Magyar' };

function languageSwitch({ lang, here }) {
  const links = Object.entries(LANG_NAMES).map(([code, name]) =>
    code === lang
      ? `<strong class="language-current" lang="${code}">${name}</strong>`
      : `<a class="language-link" lang="${code}" href="/lang/${code}?next=${encodeURIComponent(here ?? '/')}">${name}</a>`,
  );
  return `<nav id="language-switch" class="language-switch" aria-label="Language">${links.join(' · ')}</nav>`;
}

function brandHeader(view) {
  const { brand } = view;
  if (!brand) return '';
  const logo = brand.logo
    ? `<img id="brand-logo" class="brand-logo" src="/brand/${h(brand.id)}/${h(brand.logo)}?v=${h(brand.version)}" alt="${h(brand.name)}">`
    : '';
  const tagline = brand.tagline ? `<p id="brand-tagline" class="brand-tagline">${h(brand.tagline)}</p>` : '';
  return `<header id="brand-header" class="brand-header">${logo}<span id="brand-name" class="brand-name">${h(brand.name)}</span>${tagline}</header>`;
}

function stylesheets(view) {
  const { brand } = view;
  const own = brand?.styled ? `<link rel="stylesheet" href="/brand/${h(brand.id)}/style.css?v=${h(brand.version)}">` : '';
  // ``base: none``: the application's style sheet replaces ours (it has to be there).
  const base = brand?.styled && brand.base === 'none' ? '' : '<link rel="stylesheet" href="/static/style.css">';
  return `${base}${own}`;
}

/**
 * The frame every page shares. ``page`` names the page (``data-page``, ``page-<name>``);
 * ``notice`` is ``{ kind: 'error' | 'ok', text }`` or null.
 */
export function layout(view, { page, title, heading = title, lead = '', notice = null, body = '', wide = false }) {
  const note = notice?.text
    ? `<p id="page-notice" class="notice notice-${notice.kind}" role="${notice.kind === 'error' ? 'alert' : 'status'}">${h(notice.text)}</p>`
    : '';
  const app = view.brand ? ` data-app="${h(view.brand.id)}"` : '';
  return `<!doctype html>
<html lang="${view.lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${h(title)}</title>
<link rel="icon" type="image/svg+xml" href="/static/logo.svg">
${stylesheets(view)}
</head>
<body id="page" class="page page-${page}" data-page="${page}"${app}>
<main id="main" class="main ${wide ? 'main-wide' : 'main-narrow'}">
${brandHeader(view)}${view.brand ? '' : '<img id="auth-logo" class="auth-logo" src="/static/logo.svg" alt="" width="56" height="56">'}
<h1 id="page-title" class="page-title">${h(heading)}</h1>
${lead ? `<p id="page-lead" class="page-lead">${h(lead)}</p>` : ''}
${note}
${body}
<footer id="page-footer" class="page-footer">
<p id="auth-origin" class="auth-origin">${h(view.t('Sign-in by {domain}', { domain: view.domain ?? '' }))}</p>
${languageSwitch(view)}
</footer>
</main>
</body>
</html>`;
}

const csrfField = (token) => `<input type="hidden" name="_csrf" value="${h(token)}">`;
const error = (text) => (text ? { kind: 'error', text } : null);

const field = (kind, id, label, attributes) =>
  `<label class="field field-${kind}"><span class="field-label">${h(label)}</span><input class="field-input" id="${id}" ${attributes}></label>`;

export function errorPage({ view, message, title, page = 'error' }) {
  const heading = title ?? view.t('Error');
  return layout(view, { page, title: heading, notice: error(message) });
}

export function loginPage({ view, csrf, next = '', error: problem = '', email = '', appName = '' }) {
  const { t } = view;
  return layout(view, {
    page: 'login',
    title: t('Sign in'),
    lead: appName ? t('Sign in to use {app}.', { app: appName }) : '',
    notice: error(problem),
    body: `<form method="post" action="/login" id="login-form" class="form" data-check="/login/check" data-msg-fields="${h(t('Enter the e-mail address and the password.'))}" data-msg-wrong="${h(t('Wrong e-mail address or password.'))}" data-msg-connection="${h(t('The connection was lost, try again.'))}" autocomplete="off">
${csrfField(csrf)}
<input type="hidden" name="next" value="${h(next)}">
<section id="login-step-password" class="card step step-password">
  ${field('email', 'login-email', t('E-mail address'), `type="email" name="email" value="${h(email)}" required autofocus autocomplete="username"`)}
  ${field('password', 'login-password', t('Password'), 'type="password" name="password" required autocomplete="current-password"')}
  <p id="login-check-error" class="form-error" role="alert" hidden></p>
  <div class="button-row"><button type="button" id="login-next" class="button button-primary js-only">${h(t('Continue'))}</button></div>
</section>
<section id="login-step-code" class="card step step-code">
  ${field('code', 'login-code', t('Code of the authenticator app'), 'type="text" name="code" inputmode="numeric" pattern="[0-9 ]*" maxlength="8" autocomplete="one-time-code"')}
  <details id="login-recovery" class="recovery"><summary class="recovery-summary">${h(t('I do not have my phone'))}</summary>
    ${field('recovery', 'login-recovery-code', t('One-time recovery code'), 'type="text" name="recovery" autocomplete="off"')}
  </details>
  <div class="button-row"><button type="button" id="login-back" class="button js-only">${h(t('Back'))}</button><button type="submit" id="login-submit" class="button button-primary">${h(t('Sign in'))}</button></div>
</section>
</form>
<script src="/static/login.js"></script>`,
  });
}

export function qrSvg(text) {
  const qr = qrcode(0, 'M');
  qr.addData(text);
  qr.make();
  return qr.createSvgTag({ cellSize: 5, margin: 2, scalable: true });
}

function authenticatorBlock({ view, secret, account, issuer, prefix }) {
  const uri = otpauthUri({ issuer, account, secret });
  const spaced = secret.replace(/(.{4})/g, '$1 ').trim();
  return `<div id="${prefix}-qr" class="qr">${qrSvg(uri)}</div>
<p class="qr-help">${h(view.t('Scan the code with the authenticator app, or enter this key by hand:'))}</p>
<p id="${prefix}-secret" class="secret"><code class="secret-key">${h(spaced)}</code></p>`;
}

/**
 * The setup of an account. The password comes first and the authenticator (QR code and code)
 * second: the script asks the server to check the password before it shows the QR code, so nobody
 * has added a profile to the phone when the password turns out to be unacceptable. Without the
 * script both parts are on the page and one post carries everything.
 */
export function setupPage({
  view,
  csrf,
  token,
  setup,
  secret,
  tag,
  issuer,
  error: problem = '',
  invite = null,
}) {
  const { t } = view;
  const both = setup.reset_password && setup.reset_totp;
  // An invitation (invite = { name }) asks the new person's name as well and checks at its own address.
  const checkUrl = invite ? `/invite/${token}/check` : `/setup/${token}/check`;
  const nameField = invite
    ? field('name', 'setup-name', t('Your name'), `type="text" name="name" value="${h(invite.name)}" required maxlength="100" autocomplete="name"`)
    : '';
  const password = setup.reset_password
    ? `<section id="setup-step-password" class="card step step-password">
  ${nameField}
  ${field('password', 'setup-password', t('New password (at least {n} characters)', { n: MIN_PASSWORD }), `type="password" name="password" required minlength="${MIN_PASSWORD}" autocomplete="new-password"`)}
  ${field('password2', 'setup-password2', t('Repeat the password'), `type="password" name="password2" required minlength="${MIN_PASSWORD}" autocomplete="new-password"`)}
  <p id="setup-check-error" class="form-error" role="alert" hidden></p>
  <div class="button-row">${both ? `<button type="button" id="setup-next" class="button button-primary js-only">${h(t('Continue'))}</button>` : `<button type="submit" id="setup-submit" class="button button-primary">${h(t('Save'))}</button>`}</div>
</section>`
    : '';
  const totp = setup.reset_totp
    ? `<section id="setup-step-authenticator" class="card step step-authenticator">
  <h2 class="step-title">${h(t('Authenticator app'))}</h2>${authenticatorBlock({ view, secret, account: setup.email, issuer, prefix: 'setup' })}
  <input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
  ${field('code', 'setup-code', t('The code from the app'), 'type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"')}
  ${both ? '<p id="setup-code-error" class="form-error" role="alert" hidden></p>' : ''}
  <div class="button-row">${both ? `<button type="button" id="setup-back" class="button js-only">${h(t('Back'))}</button>` : '<span></span>'}<button type="submit" id="setup-submit" class="button button-primary">${h(t('Save'))}</button></div>
</section>`
    : '';
  const texts = invite
    ? {
        page: 'invite',
        title: t('You are invited to {app}', { app: invite.app }),
        heading: t('You are invited to {app}', { app: invite.app }),
        lead: t('Create your account ({email}).', { email: setup.email }),
      }
    : {
        page: 'setup',
        title: t('Set up your account'),
        heading: t('Welcome, {name}!', { name: setup.name }),
        lead: t('Set up how you sign in ({email}).', { email: setup.email }),
      };
  return layout(view, {
    ...texts,
    notice: error(problem),
    body: `<form method="post" id="setup-form" class="form" data-check="${h(checkUrl)}" data-step="${both ? 'two' : 'one'}" data-msg-connection="${h(t('The connection was lost, try again.'))}" autocomplete="off">${csrfField(csrf)}${password}${totp}</form>
<script src="/static/setup.js"></script>`,
  });
}

export function recoveryCodesPage({ view, codes, email, next: target = null }) {
  const { t } = view;
  const next = target || view.brand?.homepage || '/login';
  return layout(view, {
    page: 'recovery-codes',
    title: t('Recovery codes'),
    heading: t('Save the recovery codes'),
    lead: t('If you lose your phone, these let you sign in. Each works once, and you will not see them again.'),
    body: `<ul id="recovery-codes" class="codes">${codes.map((c) => `<li class="code-item"><code class="code">${h(c)}</code></li>`).join('')}</ul>
<p id="recovery-done" class="page-done">${h(t('Your account ({email}) is ready.', { email }))}</p>
<div class="button-row"><a id="recovery-continue" class="button button-primary" href="${h(next)}">${h(t('Sign in'))}</a></div>`,
  });
}

export function connectPage({ view, csrf, client, user, params, cancelHref }) {
  const { t } = view;
  const hidden = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method']
    .map((k) => `<input type="hidden" name="${k}" value="${h(params[k])}">`)
    .join('');
  return layout(view, {
    page: 'connect',
    title: t('Connect the application'),
    heading: client.display_name,
    lead: t('The application gets your name ({name}) and your e-mail address ({email}) to sign you in. It never sees your password or your codes.', { name: user.name, email: user.email }),
    body: `<form method="post" action="/authorize/confirm" id="connect-form" class="form">${csrfField(csrf)}${hidden}
<div class="button-row"><a id="connect-cancel" class="button" href="${h(cancelHref)}">${h(t('Cancel'))}</a><button type="submit" id="connect-submit" class="button button-primary">${h(t('Connect and sign in'))}</button></div></form>`,
  });
}

/**
 * The person is signed in but may not use the application (or may not accept the invitation).
 * ``backHref`` sends them back to the application; ``switchAction`` (a POST with ``hidden``
 * fields) signs out of the device and continues the same request at the sign-in page.
 */
export function noAccessPage({ view, csrf, user, message, backHref = '', switchAction, hidden = {}, heading = null }) {
  const { t } = view;
  const fields = Object.entries(hidden)
    .map(([k, v]) => `<input type="hidden" name="${h(k)}" value="${h(v)}">`)
    .join('');
  const back = backHref
    ? `<a id="noaccess-back" class="button" href="${h(backHref)}">${h(view.brand ? t('Back to {app}', { app: view.brand.name }) : t('Back'))}</a>`
    : '<span></span>';
  return layout(view, {
    page: 'no-access',
    title: heading ?? t('No access'),
    lead: message,
    body: `<p id="noaccess-account" class="page-account">${h(t('You are signed in as {name} ({email}).', { name: user.name, email: user.email }))}</p>
<form method="post" action="${h(switchAction)}" id="noaccess-form" class="form">${csrfField(csrf)}${fields}
<div class="button-row">${back}<button type="submit" id="noaccess-switch" class="button button-primary">${h(t('Use another account'))}</button></div></form>`,
  });
}

/** An invitation for a person who already has an account, signed in with it: one button. */
export function inviteAcceptPage({ view, csrf, token, user, app }) {
  const { t } = view;
  return layout(view, {
    page: 'invite',
    title: t('You are invited to {app}', { app }),
    heading: t('You are invited to {app}', { app }),
    lead: t('You are signed in as {name} ({email}). Accepting lets you use {app}.', { name: user.name, email: user.email, app }),
    body: `<form method="post" action="/invite/${h(token)}/accept" id="invite-form" class="form">${csrfField(csrf)}
<div class="button-row"><span></span><button type="submit" id="invite-accept" class="button button-primary">${h(t('Accept the invitation'))}</button></div></form>`,
  });
}

const EVENT_NAMES = {
  login: 'Signed in',
  app_login: 'Signed in to an application',
  linked: 'Application connected',
  unlinked: 'Application disconnected',
  password_changed: 'Password changed',
  email_changed: 'E-mail address changed',
  totp_rebound: 'Authenticator app replaced',
  recovery_renewed: 'New recovery codes issued',
  setup_done: 'Account set up',
  invite_accepted: 'Invitation accepted',
  reset_done: 'Account set up again',
  logout: 'Signed out',
  logout_others: 'Signed out of the other devices',
  logout_everywhere: 'Signed out everywhere',
};

function when(value) {
  return h(new Date(value).toISOString().replace('T', ' ').slice(0, 16) + ' UTC');
}

function agent(text, t) {
  const ua = String(text ?? '');
  const browser = /Edg\//.test(ua)
    ? 'Edge'
    : /Firefox\//.test(ua)
      ? 'Firefox'
      : /Chrome\//.test(ua)
        ? 'Chrome'
        : /Safari\//.test(ua)
          ? 'Safari'
          : t('Unknown browser');
  const os = /Windows/.test(ua) ? 'Windows' : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Mac OS/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
  return h(`${browser}${os ? `, ${os}` : ''}`);
}

export function profilePage({ view, csrf, data, notice: note = '', error: problem = '', back = null }) {
  const { t } = view;
  const { user, devices, apps, events, recoveryLeft, currentDeviceId } = data;
  const post = (action, label, extra = '', cls = '') =>
    `<form method="post" action="${action}" class="inline">${csrfField(csrf)}${extra}<button type="submit" class="button ${cls}">${h(label)}</button></form>`;
  const deviceRows = devices
    .map(
      (d) => `<tr><td>${agent(d.user_agent, t)}${d.id === currentDeviceId ? ` <strong>${h(t('(this device)'))}</strong>` : ''}<br><small>${h(d.ip ?? '')}</small></td>
<td>${when(d.last_seen_at)}</td><td>${(d.apps ?? []).map(h).join(', ')}</td></tr>`,
    )
    .join('');
  const appRows = apps.length
    ? apps
        .map(
          (a) => `<tr><td>${h(a.display_name)}</td><td>${a.last_used_at ? when(a.last_used_at) : '–'}</td>
<td>${post('/profile/unlink', t('Disconnect'), `<input type="hidden" name="client_id" value="${h(a.client_id)}">`)}</td></tr>`,
        )
        .join('')
    : `<tr><td colspan="3">${h(t('No application is connected yet.'))}</td></tr>`;
  const eventRows = events
    .map((e) => `<tr><td>${when(e.at)}</td><td>${h(t(EVENT_NAMES[e.type] ?? e.type))}${e.client_id ? ` (${h(e.client_id)})` : ''}</td><td>${h(e.ip ?? '')}</td></tr>`)
    .join('');
  const reauth = `<label class="field"><span class="field-label">${h(t('Current password'))}</span><input class="field-input" type="password" name="current_password" required autocomplete="current-password"></label>
<label class="field"><span class="field-label">${h(t('Code from the authenticator app'))}</span><input class="field-input" type="text" name="current_code" inputmode="numeric" maxlength="8" autocomplete="one-time-code"></label>`;
  const input = (label, attributes) =>
    `<label class="field"><span class="field-label">${h(label)}</span><input class="field-input" ${attributes}></label>`;
  return layout(view, {
    page: 'profile',
    title: t('Account'),
    heading: user.name,
    lead: `${user.email}${user.is_admin ? ` · ${t('administrator')}` : ''}`,
    notice: problem ? error(problem) : note ? { kind: 'ok', text: note } : null,
    wide: true,
    body: `${back ? `<p id="profile-back" class="profile-back"><a class="button" href="${h(back.href)}">${h(t('Back to {app}', { app: back.name }))}</a></p>` : ''}<section class="card"><h2>${h(t('Connected applications'))}</h2><table><thead><tr><th>${h(t('Application'))}</th><th>${h(t('Last used'))}</th><th></th></tr></thead><tbody>${appRows}</tbody></table></section>
<section class="card"><h2>${h(t('Signed-in devices'))}</h2><table><thead><tr><th>${h(t('Device'))}</th><th>${h(t('Last activity'))}</th><th>${h(t('Applications'))}</th></tr></thead><tbody>${deviceRows}</tbody></table>
<div class="button-row button-row-start">${post('/profile/logout-others', t('Sign out of the other devices'))}${post('/profile/logout-everywhere', t('Sign out everywhere'))}${post('/logout', t('Sign out'), '', 'button-primary')}</div></section>
<section class="card"><h2>${h(t('Name'))}</h2><form method="post" action="/profile/name">${csrfField(csrf)}${input(t('Name'), `type="text" name="name" value="${h(user.name)}" required maxlength="100"`)}<button type="submit" class="button">${h(t('Save'))}</button></form></section>
<section class="card"><h2>${h(t('E-mail address'))}</h2><form method="post" action="/profile/email">${csrfField(csrf)}${input(t('New e-mail address'), 'type="email" name="email" required')}${reauth}<button type="submit" class="button">${h(t('Change'))}</button></form></section>
<section class="card"><h2>${h(t('Password'))}</h2><form method="post" action="/profile/password">${csrfField(csrf)}${input(t('New password (at least {n} characters)', { n: MIN_PASSWORD }), `type="password" name="password" required minlength="${MIN_PASSWORD}" autocomplete="new-password"`)}${input(t('Repeat the new password'), `type="password" name="password2" required minlength="${MIN_PASSWORD}" autocomplete="new-password"`)}${reauth}<button type="submit" class="button">${h(t('Change'))}</button></form></section>
<section class="card"><h2>${h(t('Authenticator app and recovery codes'))}</h2><p>${h(t('Recovery codes left: {n}.', { n: recoveryLeft }))}</p>
<p><a class="button" href="/profile/totp">${h(t('Change phone'))}</a></p>
<form method="post" action="/profile/recovery">${csrfField(csrf)}${reauth}<button type="submit" class="button">${h(t('Get new recovery codes'))}</button></form></section>
<section class="card" id="profile-delete"><h2>${h(t('Delete the account'))}</h2><p>${h(t('This removes your account, your devices and every connection to an application. It cannot be undone.'))}</p>
<form method="post" action="/profile/delete">${csrfField(csrf)}${input(t('Type your e-mail address to confirm'), `type="email" name="confirm_email" required autocomplete="off" placeholder="${h(user.email)}"`)}${reauth}<button type="submit" class="button button-danger">${h(t('Delete my account'))}</button></form></section>
<section class="card"><h2>${h(t('Recent events'))}</h2><table><tbody>${eventRows}</tbody></table></section>`,
  });
}

export function rebindPage({ view, csrf, secret, tag, account, issuer, error: problem = '' }) {
  const { t } = view;
  const input = (label, attributes) =>
    `<label class="field"><span class="field-label">${h(label)}</span><input class="field-input" ${attributes}></label>`;
  return layout(view, {
    page: 'rebind',
    title: t('Change phone'),
    heading: t('New authenticator app'),
    notice: error(problem),
    body: `<form method="post" action="/profile/totp" class="form" autocomplete="off">${csrfField(csrf)}
${authenticatorBlock({ view, secret, account, issuer, prefix: 'rebind' })}
<input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
${input(t('The code of the new app'), 'type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"')}
${input(t('Current password'), 'type="password" name="current_password" required autocomplete="current-password"')}
${input(t('Current code or recovery code'), 'type="text" name="current_code" autocomplete="off"')}
<div class="button-row"><a class="button" href="/profile">${h(t('Cancel'))}</a><button type="submit" class="button button-primary">${h(t('Replace'))}</button></div></form>`,
  });
}

export function newCodesPage({ view, codes }) {
  const { t } = view;
  return layout(view, {
    page: 'new-codes',
    title: t('New recovery codes'),
    lead: t('The old ones are void. Save these; you will not see them again.'),
    body: `<ul class="codes">${codes.map((c) => `<li class="code-item"><code class="code">${h(c)}</code></li>`).join('')}</ul><p><a href="/profile">${h(t('Back to the account'))}</a></p>`,
  });
}

export function accountDeletedPage({ view }) {
  const { t } = view;
  return layout(view, {
    page: 'account-deleted',
    title: t('Your account was deleted'),
    lead: t('Your account and its connections are gone.'),
    body: `<p><a id="deleted-home" class="button" href="/login">${h(t('Sign in'))}</a></p>`,
  });
}

export function loggedOutPage({ view }) {
  const { t } = view;
  return layout(view, {
    page: 'logged-out',
    title: t('You have signed out'),
    body: `<p><a id="logged-out-login" class="button" href="/login">${h(t('Sign in'))}</a></p>`,
  });
}
