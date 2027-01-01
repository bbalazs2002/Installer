// The pages (English, or Hungarian by the visitor's choice; no external resource, no inline
// script). Everything that reaches a page goes through ``escapeHtml``. Every page gets a
// ``view``: ``{ t, lang, here }`` (the translator, the language, the path to come back to).

import qrcode from 'qrcode-generator';
import { MIN_PASSWORD } from './auth.js';
import { escapeHtml as h } from './http.js';
import { otpauthUri } from './crypto.js';

const LANG_NAMES = { en: 'English', hu: 'Magyar' };

function languageSwitch({ lang, here }) {
  const links = Object.entries(LANG_NAMES).map(([code, name]) =>
    code === lang
      ? `<strong lang="${code}">${name}</strong>`
      : `<a lang="${code}" href="/lang/${code}?next=${encodeURIComponent(here ?? '/')}">${name}</a>`,
  );
  return `<p class="lang">${links.join(' · ')}</p>`;
}

export function layout(view, title, body, { wide = false } = {}) {
  return `<!doctype html>
<html lang="${view.lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${h(title)}</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<main class="${wide ? 'wide' : 'narrow'}">
${body}
${languageSwitch(view)}
</main>
</body>
</html>`;
}

const csrfField = (token) => `<input type="hidden" name="_csrf" value="${h(token)}">`;

function notice(kind, text) {
  return text ? `<p class="notice ${kind}" role="${kind === 'error' ? 'alert' : 'status'}">${h(text)}</p>` : '';
}

export function errorPage({ view, message, title }) {
  const heading = title ?? view.t('Error');
  return layout(view, heading, `<h1>${h(heading)}</h1>${notice('error', message)}`);
}

export function loginPage({ view, csrf, next = '', error = '', email = '', appName = '' }) {
  const { t } = view;
  const why = appName ? `<p class="lead">${h(t('Sign in to use {app}.', { app: appName }))}</p>` : '';
  return layout(
    view,
    t('Sign in'),
    `<h1>${h(t('Sign in'))}</h1>${why}${notice('error', error)}
<form method="post" action="/login" id="login-form" data-check="/login/check" data-msg-fields="${h(t('Enter the e-mail address and the password.'))}" data-msg-wrong="${h(t('Wrong e-mail address or password.'))}" data-msg-connection="${h(t('The connection was lost, try again.'))}" autocomplete="off">
${csrfField(csrf)}
<input type="hidden" name="next" value="${h(next)}">
<section class="card" id="card-1">
  <label>${h(t('E-mail address'))}<input type="email" name="email" value="${h(email)}" required autofocus autocomplete="username"></label>
  <label>${h(t('Password'))}<input type="password" name="password" required autocomplete="current-password"></label>
  <p class="error" id="check-error" role="alert" hidden></p>
  <button type="button" id="next-button" class="primary js-only">${h(t('Continue'))}</button>
</section>
<section class="card" id="card-2">
  <label>${h(t('Code of the authenticator app'))}<input type="text" name="code" inputmode="numeric" pattern="[0-9 ]*" maxlength="8" autocomplete="one-time-code"></label>
  <details><summary>${h(t('I do not have my phone'))}</summary>
    <label>${h(t('One-time recovery code'))}<input type="text" name="recovery" autocomplete="off"></label>
  </details>
  <div class="row"><button type="button" id="back-button" class="js-only">${h(t('Back'))}</button><button type="submit" class="primary">${h(t('Sign in'))}</button></div>
</section>
</form>
<script src="/static/login.js"></script>`,
  );
}

export function qrSvg(text) {
  const qr = qrcode(0, 'M');
  qr.addData(text);
  qr.make();
  return qr.createSvgTag({ cellSize: 5, margin: 2, scalable: true });
}

function authenticatorBlock({ view, secret, account, issuer }) {
  const uri = otpauthUri({ issuer, account, secret });
  const spaced = secret.replace(/(.{4})/g, '$1 ').trim();
  return `<div class="qr">${qrSvg(uri)}</div>
<p>${h(view.t('Scan the code with the authenticator app, or enter this key by hand:'))}</p>
<p class="secret"><code>${h(spaced)}</code></p>`;
}

/**
 * The setup of an account. The password comes first and the authenticator (QR code and code)
 * second: the script asks the server to check the password before it shows the QR code, so nobody
 * has added a profile to the phone when the password turns out to be unacceptable. Without the
 * script both parts are on the page and one post carries everything.
 */
export function setupPage({ view, csrf, token, setup, secret, tag, issuer, error = '' }) {
  const { t } = view;
  const both = setup.reset_password && setup.reset_totp;
  const password = setup.reset_password
    ? `<section class="card" id="card-1">
  <label>${h(t('New password (at least {n} characters)', { n: MIN_PASSWORD }))}<input type="password" name="password" required minlength="${MIN_PASSWORD}" autocomplete="new-password"></label>
  <label>${h(t('Repeat the password'))}<input type="password" name="password2" required minlength="${MIN_PASSWORD}" autocomplete="new-password"></label>
  <p class="error" id="check-error" role="alert" hidden></p>
  ${both ? `<button type="button" id="next-button" class="primary js-only">${h(t('Continue'))}</button>` : `<button type="submit" class="primary">${h(t('Save'))}</button>`}
</section>`
    : '';
  const totp = setup.reset_totp
    ? `<section class="card" id="card-2">
  <h2>${h(t('Authenticator app'))}</h2>${authenticatorBlock({ view, secret, account: setup.email, issuer })}
  <input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
  <label>${h(t('The code from the app'))}<input type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"></label>
  ${both ? '<p class="error" id="code-error" role="alert" hidden></p>' : ''}
  <div class="row">${both ? `<button type="button" id="back-button" class="js-only">${h(t('Back'))}</button>` : '<span></span>'}<button type="submit" class="primary">${h(t('Save'))}</button></div>
</section>`
    : '';
  return layout(
    view,
    t('Set up your account'),
    `<h1>${h(t('Welcome, {name}!', { name: setup.name }))}</h1>
<p class="lead">${h(t('Set up how you sign in ({email}).', { email: setup.email }))}</p>${notice('error', error)}
<form method="post" id="setup-form" data-check="/setup/${h(token)}/check" data-step="${both ? 'two' : 'one'}" data-msg-connection="${h(t('The connection was lost, try again.'))}" autocomplete="off">${csrfField(csrf)}${password}${totp}</form>
<script src="/static/setup.js"></script>`,
  );
}

export function recoveryCodesPage({ view, codes, email }) {
  const { t } = view;
  return layout(
    view,
    t('Recovery codes'),
    `<h1>${h(t('Save the recovery codes'))}</h1>
<p class="lead">${h(t('If you lose your phone, these let you sign in. Each works once, and you will not see them again.'))}</p>
<ul class="codes">${codes.map((c) => `<li><code>${h(c)}</code></li>`).join('')}</ul>
<p>${h(t('Your account ({email}) is ready.', { email }))} <a href="/login">${h(t('Sign in'))}</a></p>`,
  );
}

export function connectPage({ view, csrf, client, user, params }) {
  const { t } = view;
  const hidden = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method']
    .map((k) => `<input type="hidden" name="${k}" value="${h(params[k])}">`)
    .join('');
  return layout(
    view,
    t('Connect the application'),
    `<h1>${h(client.display_name)}</h1>
<p class="lead">${h(t('The application gets your name ({name}) and your e-mail address ({email}) to sign you in. It never sees your password or your codes.', { name: user.name, email: user.email }))}</p>
<form method="post" action="/authorize/confirm">${csrfField(csrf)}${hidden}
<div class="row"><a class="button" href="/profile">${h(t('Cancel'))}</a><button type="submit" class="primary">${h(t('Connect and sign in'))}</button></div></form>`,
  );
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

export function profilePage({ view, csrf, data, notice: note = '', error = '' }) {
  const { t } = view;
  const { user, devices, apps, events, recoveryLeft, currentDeviceId } = data;
  const post = (action, label, extra = '', cls = '') =>
    `<form method="post" action="${action}" class="inline">${csrfField(csrf)}${extra}<button type="submit" class="${cls}">${h(label)}</button></form>`;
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
  const reauth = `<label>${h(t('Current password'))}<input type="password" name="current_password" required autocomplete="current-password"></label>
<label>${h(t('Code from the authenticator app'))}<input type="text" name="current_code" inputmode="numeric" maxlength="8" autocomplete="one-time-code"></label>`;
  return layout(
    view,
    t('Account'),
    `<h1>${h(user.name)}</h1><p class="lead">${h(user.email)}${user.is_admin ? ` · ${h(t('administrator'))}` : ''}</p>
${notice('ok', note)}${notice('error', error)}
<section><h2>${h(t('Connected applications'))}</h2><table><thead><tr><th>${h(t('Application'))}</th><th>${h(t('Last used'))}</th><th></th></tr></thead><tbody>${appRows}</tbody></table></section>
<section><h2>${h(t('Signed-in devices'))}</h2><table><thead><tr><th>${h(t('Device'))}</th><th>${h(t('Last activity'))}</th><th>${h(t('Applications'))}</th></tr></thead><tbody>${deviceRows}</tbody></table>
${post('/profile/logout-others', t('Sign out of the other devices'))} ${post('/profile/logout-everywhere', t('Sign out everywhere'))} ${post('/logout', t('Sign out'), '', 'primary')}</section>
<section><h2>${h(t('Name'))}</h2><form method="post" action="/profile/name">${csrfField(csrf)}<label>${h(t('Name'))}<input type="text" name="name" value="${h(user.name)}" required maxlength="100"></label><button type="submit">${h(t('Save'))}</button></form></section>
<section><h2>${h(t('E-mail address'))}</h2><form method="post" action="/profile/email">${csrfField(csrf)}<label>${h(t('New e-mail address'))}<input type="email" name="email" required></label>${reauth}<button type="submit">${h(t('Change'))}</button></form></section>
<section><h2>${h(t('Password'))}</h2><form method="post" action="/profile/password">${csrfField(csrf)}<label>${h(t('New password (at least {n} characters)', { n: MIN_PASSWORD }))}<input type="password" name="password" required minlength="${MIN_PASSWORD}" autocomplete="new-password"></label>${reauth}<button type="submit">${h(t('Change'))}</button></form></section>
<section><h2>${h(t('Authenticator app and recovery codes'))}</h2><p>${h(t('Recovery codes left: {n}.', { n: recoveryLeft }))}</p>
<p><a class="button" href="/profile/totp">${h(t('Set up a new phone'))}</a></p>
<form method="post" action="/profile/recovery">${csrfField(csrf)}${reauth}<button type="submit">${h(t('Get new recovery codes'))}</button></form></section>
<section><h2>${h(t('Recent events'))}</h2><table><tbody>${eventRows}</tbody></table></section>`,
    { wide: true },
  );
}

export function rebindPage({ view, csrf, secret, tag, account, issuer, error = '' }) {
  const { t } = view;
  return layout(
    view,
    t('New phone'),
    `<h1>${h(t('New authenticator app'))}</h1>${notice('error', error)}
<form method="post" action="/profile/totp" autocomplete="off">${csrfField(csrf)}
${authenticatorBlock({ view, secret, account, issuer })}
<input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
<label>${h(t('The code of the new app'))}<input type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"></label>
<label>${h(t('Current password'))}<input type="password" name="current_password" required autocomplete="current-password"></label>
<label>${h(t('Current code or recovery code'))}<input type="text" name="current_code" autocomplete="off"></label>
<div class="row"><a class="button" href="/profile">${h(t('Cancel'))}</a><button type="submit" class="primary">${h(t('Replace'))}</button></div></form>`,
  );
}

export function newCodesPage({ view, codes }) {
  const { t } = view;
  return layout(
    view,
    t('New recovery codes'),
    `<h1>${h(t('New recovery codes'))}</h1><p class="lead">${h(t('The old ones are void. Save these; you will not see them again.'))}</p>
<ul class="codes">${codes.map((c) => `<li><code>${h(c)}</code></li>`).join('')}</ul><p><a href="/profile">${h(t('Back to the account'))}</a></p>`,
  );
}

export function loggedOutPage({ view }) {
  const { t } = view;
  return layout(view, t('You have signed out'), `<h1>${h(t('You have signed out'))}</h1><p><a href="/login">${h(t('Sign in'))}</a></p>`);
}
