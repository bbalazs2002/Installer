// The pages (Hungarian, no external resource, no inline script). Everything that reaches a page
// goes through ``escapeHtml``.

import qrcode from 'qrcode-generator';
import { escapeHtml as h } from './http.js';
import { otpauthUri } from './crypto.js';

export function layout(title, body, { wide = false } = {}) {
  return `<!doctype html>
<html lang="hu">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${h(title)}</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<main class="${wide ? 'wide' : 'narrow'}">
${body}
</main>
</body>
</html>`;
}

const csrfField = (token) => `<input type="hidden" name="_csrf" value="${h(token)}">`;

function notice(kind, text) {
  return text ? `<p class="notice ${kind}" role="${kind === 'error' ? 'alert' : 'status'}">${h(text)}</p>` : '';
}

export function errorPage(message, title = 'Hiba') {
  return layout(title, `<h1>${h(title)}</h1>${notice('error', message)}`);
}

export function loginPage({ csrf, next = '', error = '', email = '', appName = '' }) {
  const why = appName ? `<p class="lead">${h(appName)} használatához jelentkezz be.</p>` : '';
  return layout(
    'Belépés',
    `<h1>Belépés</h1>${why}${notice('error', error)}
<form method="post" action="/login" id="login-form" data-check="/login/check" autocomplete="off">
${csrfField(csrf)}
<input type="hidden" name="next" value="${h(next)}">
<section class="card" id="card-1">
  <label>E-mail cím<input type="email" name="email" value="${h(email)}" required autofocus autocomplete="username"></label>
  <label>Jelszó<input type="password" name="password" required autocomplete="current-password"></label>
  <p class="error" id="check-error" role="alert" hidden></p>
  <button type="button" id="next-button" class="primary">Tovább</button>
</section>
<section class="card" id="card-2">
  <label>Hitelesítő alkalmazás kódja<input type="text" name="code" inputmode="numeric" pattern="[0-9 ]*" maxlength="8" autocomplete="one-time-code"></label>
  <details><summary>Nincs nálam a telefon</summary>
    <label>Egyszer használható tartalékkód<input type="text" name="recovery" autocomplete="off"></label>
  </details>
  <div class="row"><button type="button" id="back-button">Vissza</button><button type="submit" class="primary">Belépés</button></div>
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

function authenticatorBlock({ secret, account, issuer }) {
  const uri = otpauthUri({ issuer, account, secret });
  const spaced = secret.replace(/(.{4})/g, '$1 ').trim();
  return `<div class="qr">${qrSvg(uri)}</div>
<p>Olvasd be a kódot a hitelesítő alkalmazással, vagy add meg kézzel ezt a kulcsot:</p>
<p class="secret"><code>${h(spaced)}</code></p>`;
}

export function setupPage({ csrf, setup, secret, tag, issuer, error = '' }) {
  const password = setup.reset_password
    ? `<label>Új jelszó (legalább 12 karakter)<input type="password" name="password" required minlength="12" autocomplete="new-password"></label>
<label>Jelszó újra<input type="password" name="password2" required minlength="12" autocomplete="new-password"></label>`
    : '';
  const totp = setup.reset_totp
    ? `<h2>Hitelesítő alkalmazás</h2>${authenticatorBlock({ secret, account: setup.email, issuer })}
<input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
<label>A kód az alkalmazásból<input type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"></label>`
    : '';
  return layout(
    'Fiók beállítása',
    `<h1>Üdv, ${h(setup.name)}!</h1>
<p class="lead">Állítsd be a belépésedet (${h(setup.email)}).</p>${notice('error', error)}
<form method="post" autocomplete="off">${csrfField(csrf)}${password}${totp}<button type="submit" class="primary">Mentés</button></form>`,
  );
}

export function recoveryCodesPage({ codes, email }) {
  return layout(
    'Tartalékkódok',
    `<h1>Mentsd el a tartalékkódokat</h1>
<p class="lead">Ha elveszíted a telefonodat, ezekkel léphetsz be. Mindegyik csak egyszer használható, és ezután nem látod őket újra.</p>
<ul class="codes">${codes.map((c) => `<li><code>${h(c)}</code></li>`).join('')}</ul>
<p>A fiókod (${h(email)}) kész. <a href="/login">Belépés</a></p>`,
  );
}

export function connectPage({ csrf, client, user, params }) {
  const hidden = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method']
    .map((k) => `<input type="hidden" name="${k}" value="${h(params[k])}">`)
    .join('');
  return layout(
    'Alkalmazás összekapcsolása',
    `<h1>${h(client.display_name)}</h1>
<p class="lead">Az alkalmazás a belépéshez megkapja a nevedet (${h(user.name)}) és az e-mail címedet (${h(user.email)}). A jelszavadat és a kódjaidat soha nem látja.</p>
<form method="post" action="/authorize/confirm">${csrfField(csrf)}${hidden}
<div class="row"><a class="button" href="/profile">Mégse</a><button type="submit" class="primary">Összekapcsolás és belépés</button></div></form>`,
  );
}

const EVENT_NAMES = {
  login: 'Belépés',
  app_login: 'Belépés alkalmazásba',
  linked: 'Alkalmazás összekapcsolva',
  unlinked: 'Alkalmazás szétkapcsolva',
  password_changed: 'Jelszó módosítva',
  email_changed: 'E-mail cím módosítva',
  totp_rebound: 'Hitelesítő alkalmazás cserélve',
  recovery_renewed: 'Új tartalékkódok',
  setup_done: 'Fiók beállítva',
  reset_done: 'Fiók újra beállítva',
  logout: 'Kilépés',
  logout_others: 'Kilépés a többi eszközről',
  logout_everywhere: 'Kilépés mindenhonnan',
};

function when(value) {
  return h(new Date(value).toISOString().replace('T', ' ').slice(0, 16) + ' UTC');
}

function agent(text) {
  const ua = String(text ?? '');
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Ismeretlen böngésző';
  const os = /Windows/.test(ua) ? 'Windows' : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Mac OS/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
  return h(`${browser}${os ? `, ${os}` : ''}`);
}

export function profilePage({ csrf, data, notice: note = '', error = '' }) {
  const { user, devices, apps, events, recoveryLeft, currentDeviceId } = data;
  const post = (action, label, extra = '', cls = '') =>
    `<form method="post" action="${action}" class="inline">${csrfField(csrf)}${extra}<button type="submit" class="${cls}">${label}</button></form>`;
  const deviceRows = devices
    .map(
      (d) => `<tr><td>${agent(d.user_agent)}${d.id === currentDeviceId ? ' <strong>(ez az eszköz)</strong>' : ''}<br><small>${h(d.ip ?? '')}</small></td>
<td>${when(d.last_seen_at)}</td><td>${(d.apps ?? []).map(h).join(', ')}</td></tr>`,
    )
    .join('');
  const appRows = apps.length
    ? apps
        .map(
          (a) => `<tr><td>${h(a.display_name)}</td><td>${a.last_used_at ? when(a.last_used_at) : '–'}</td>
<td>${post('/profile/unlink', 'Szétkapcsolás', `<input type="hidden" name="client_id" value="${h(a.client_id)}">`)}</td></tr>`,
        )
        .join('')
    : '<tr><td colspan="3">Még nincs összekapcsolt alkalmazás.</td></tr>';
  const eventRows = events
    .map((e) => `<tr><td>${when(e.at)}</td><td>${h(EVENT_NAMES[e.type] ?? e.type)}${e.client_id ? ` (${h(e.client_id)})` : ''}</td><td>${h(e.ip ?? '')}</td></tr>`)
    .join('');
  const reauth = `<label>Jelenlegi jelszó<input type="password" name="current_password" required autocomplete="current-password"></label>
<label>Kód a hitelesítő alkalmazásból<input type="text" name="current_code" inputmode="numeric" maxlength="8" autocomplete="one-time-code"></label>`;
  return layout(
    'Fiók',
    `<h1>${h(user.name)}</h1><p class="lead">${h(user.email)}${user.is_admin ? ' · adminisztrátor' : ''}</p>
${notice('ok', note)}${notice('error', error)}
<section><h2>Összekapcsolt alkalmazások</h2><table><thead><tr><th>Alkalmazás</th><th>Utoljára</th><th></th></tr></thead><tbody>${appRows}</tbody></table></section>
<section><h2>Bejelentkezett eszközök</h2><table><thead><tr><th>Eszköz</th><th>Utolsó aktivitás</th><th>Alkalmazások</th></tr></thead><tbody>${deviceRows}</tbody></table>
${post('/profile/logout-others', 'Kilépés a többi eszközről')} ${post('/profile/logout-everywhere', 'Kilépés mindenhonnan')} ${post('/logout', 'Kilépés', '', 'primary')}</section>
<section><h2>Név</h2><form method="post" action="/profile/name">${csrfField(csrf)}<label>Név<input type="text" name="name" value="${h(user.name)}" required maxlength="100"></label><button type="submit">Mentés</button></form></section>
<section><h2>E-mail cím</h2><form method="post" action="/profile/email">${csrfField(csrf)}<label>Új e-mail cím<input type="email" name="email" required></label>${reauth}<button type="submit">Módosítás</button></form></section>
<section><h2>Jelszó</h2><form method="post" action="/profile/password">${csrfField(csrf)}<label>Új jelszó (legalább 12 karakter)<input type="password" name="password" required minlength="12" autocomplete="new-password"></label>${reauth}<button type="submit">Módosítás</button></form></section>
<section><h2>Hitelesítő alkalmazás és tartalékkódok</h2><p>Megmaradt tartalékkódok: ${recoveryLeft}.</p>
<p><a class="button" href="/profile/totp">Új telefon beállítása</a></p>
<form method="post" action="/profile/recovery">${csrfField(csrf)}${reauth}<button type="submit">Új tartalékkódok kérése</button></form></section>
<section><h2>Legutóbbi események</h2><table><tbody>${eventRows}</tbody></table></section>`,
    { wide: true },
  );
}

export function rebindPage({ csrf, secret, tag, account, issuer, error = '' }) {
  return layout(
    'Új telefon',
    `<h1>Új hitelesítő alkalmazás</h1>${notice('error', error)}
<form method="post" action="/profile/totp" autocomplete="off">${csrfField(csrf)}
${authenticatorBlock({ secret, account, issuer })}
<input type="hidden" name="secret" value="${h(secret)}"><input type="hidden" name="tag" value="${h(tag)}">
<label>Az új alkalmazás kódja<input type="text" name="code" inputmode="numeric" maxlength="8" required autocomplete="one-time-code"></label>
<label>Jelenlegi jelszó<input type="password" name="current_password" required autocomplete="current-password"></label>
<label>Jelenlegi kód vagy tartalékkód<input type="text" name="current_code" autocomplete="off"></label>
<div class="row"><a class="button" href="/profile">Mégse</a><button type="submit" class="primary">Csere</button></div></form>`,
  );
}

export function newCodesPage({ codes }) {
  return layout(
    'Új tartalékkódok',
    `<h1>Új tartalékkódok</h1><p class="lead">A régiek érvénytelenek. Mentsd el ezeket; többé nem látod őket.</p>
<ul class="codes">${codes.map((c) => `<li><code>${h(c)}</code></li>`).join('')}</ul><p><a href="/profile">Vissza a fiókhoz</a></p>`,
  );
}

export function loggedOutPage() {
  return layout('Kiléptél', '<h1>Kiléptél</h1><p><a href="/login">Belépés</a></p>');
}
