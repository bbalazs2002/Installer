# Theming the sign-in and registration pages

An application can give the pages people see while they sign in to it, or register for it, its
own look. It gives a **style sheet** (and the files the sheet uses); the service makes the HTML,
so no markup and no script comes from the application. The ids and classes below are a **public
contract**: a minor release may add some, it never removes or renames one.

## Which pages, and where their style comes from

**Base** is the service's own sheet (`/static/style.css`); **own** is the application's
(`/brand/<client>/style.css`), loaded after the base (or instead of it, with `base: none`).

| Page (`data-page`) | Address | Shown when | Style |
|---|---|---|---|
| `login` | `/login` | signing in (two steps: e-mail and password, then the code) | base + own |
| `connect` | `/authorize` | the first time a person connects the application | base + own |
| `setup` | `/setup/<token>` | registration, or a reset, from an invite | base + own |
| `recovery-codes` | `/setup/<token>` (after saving) | the ten one-time codes, shown once | base + own |
| `invite` | `/invite/<token>` | an invitation to the application (a new person's form, or an account's *Accept* button) | base + own |
| `no-access` | `/authorize`, `/invite/<token>` | the signed-in account may not use the application, or is not the invited one | base + own |
| `account-deleted` | `/profile/delete` | the person deleted the account | base |
| `setup-invalid` | `/setup/<token>`, `/invite/<token>` | the link is used up, revoked or has expired | base |
| `error` | `/authorize` | the application is unknown or the request is wrong | base |
| `logged-out` | `/logout` | a sign-out the person started, or one an application started with an address the service does not accept | base |
| `profile` | `/profile` and its actions | the person's account | base |
| `rebind` | `/profile/totp` | a new authenticator app | base |
| `new-codes` | `/profile/recovery` | new recovery codes | base |

The application's look appears on the pages of **its own** sign-in (`/login` reached from its
`/authorize`, and `/authorize`) and on the registration of an invite that was made for it
(`installer auth user add --app <client>`, `user reset --app <client>`), on an invitation and on
the *No access* page. Everything else (the
profile, errors, sign-out pages, and `/login` opened directly) has the default look.

Other addresses are not pages: `/` redirects, `/lang/<en|hu>` sets the language, `/logout?...`
signs out (below), `/login/check` and `/setup/<token>/check` answer JSON to the page's script,
`/static/...` are the service's files and `/brand/<client>/...` the application's, `/healthz`
answers for the health check.

## The files

A folder, for example `auth-theme/`, with a `style.css` and whatever it uses:

```
auth-theme/
  style.css        required
  logo.svg         the logo (named by `logo`); png, jpg, webp, gif, svg, ico
  fonts/app.woff2  woff, woff2, ttf, otf
  background.jpg
```

The application's release process packs it (`tar -czf auth-theme.tar.gz -C auth-theme .`), adds
the archive to the release's assets and to `SHA256SUMS`, and `deploy.json` names it:

```json
"modules": { "auth": { "required": true, "callbackPath": "/auth/callback",
  "branding": { "theme": "auth-theme.tar.gz", "logo": "logo.svg", "base": "none" } } }
```

The installer (1.2.0 or later) downloads and checks the archive and gives it to the auth module,
which reads it in memory (nothing is extracted) and sets the look on every install and update;
a release without `theme` leaves the pages default. Every file
reaches the page as `/brand/<client>/<path>`, so the sheet uses ordinary relative addresses:
`url(fonts/app.woff2)`. The archive replaces all earlier files; hidden files (a name that starts
with a dot) are left out; absolute and `..` paths and links are refused. Limits: 64 files,
512 KB each, 2 MB together (unpacked), and the archive itself at most 32 MiB.

The service checks every file by its first bytes, not by its name. `.js`, `.html` and other types
are refused, and so is an SVG with a `<script>`, a `<foreignObject>`, an event handler or a
`javascript:` address. An archive the service refuses stops the application's update before it is switched, with the
reason.

More settings (in the `branding` part of `deploy.json`):

| Option | Meaning |
|---|---|
| `logo` | the logo, a file of the archive; shown in `#brand-logo` |
| `base: "none"` | the application's sheet **replaces** the default one (default: `default`, the sheets are stacked) |
| `tagline: {"en": …, "hu": …}` | a line under the name, at most 120 characters, per language |
| `defaultLanguage` (`en` or `hu`) | the language of the pages for a visitor who has not chosen one (default: English) |
| `homepage` | where the registration's last page leads (default: `/login`) |

The look of an application lives in the service's database, and `installer auth backup` saves
it. Clients registered by hand (`installer auth client add`) have no look of their own.

## What protects the pages

The files are served from the service's own address, so the policy of the pages stays as strict
as it is: `default-src 'self'`, `script-src 'self'`, `style-src 'self'`, `img-src 'self'`,
`frame-ancestors 'none'`. A style sheet can therefore load nothing from elsewhere (no external
font, image or `@import`), and there is no way to put a script on a page. A sheet may change how a
page looks as much as it wants, including hiding the line that says which service the person is
on (`#auth-origin`); the address bar still tells.

## The pages' structure

Every page has this frame. Page-specific elements are listed below it.

```html
<html lang="en|hu" class="js">            <!-- "js" only when the page's script runs -->
<body id="page" class="page page-login" data-page="login" data-app="garage">
  <main id="main" class="main main-narrow">        <!-- main-wide on the profile -->
    <header id="brand-header" class="brand-header">        <!-- only when the application is known -->
      <img id="brand-logo" class="brand-logo">              <!-- only with a logo -->
      <span id="brand-name" class="brand-name">Garage</span>
      <p id="brand-tagline" class="brand-tagline">          <!-- only with a tagline -->
    </header>
    <img id="auth-logo" class="auth-logo">                  <!-- the service's own logo; only when no application is known -->
    <h1 id="page-title" class="page-title">
    <p id="page-lead" class="page-lead">                    <!-- when there is one -->
    <p id="page-notice" class="notice notice-error|notice-ok">   <!-- an error or a confirmation -->
    ...the page...
    <footer id="page-footer" class="page-footer">
      <p id="auth-origin" class="auth-origin">Sign-in by auth.example.com</p>
      <nav id="language-switch" class="language-switch">
        <a class="language-link" lang="hu">Magyar</a> · <strong class="language-current" lang="en">English</strong>
```

`data-app` (the client id) is there only on a page with an application's look. Shared classes:
`.card` (a box), `.step` (a step of a two-step form), `.form`, `.field` (a label with its input),
`.field-label`, `.field-input`, `.form-error` (a message under a field; hidden until needed),
`.button`, `.button-primary`, `.button-row`, `.codes` and `.code-item` / `.code` (recovery codes),
`.qr`, `.secret`. The attribute `[hidden]` hides an element; `.js-only` elements (the "Continue"
and "Back" buttons) show only when the script runs (`html.js`).

### `login`

```
form#login-form.form
  section#login-step-password.card.step.step-password
    label.field.field-email      input#login-email.field-input
    label.field.field-password   input#login-password.field-input
    p#login-check-error.form-error
    button#login-next.button.button-primary.js-only
  section#login-step-code.card.step.step-code
    label.field.field-code       input#login-code.field-input
    details#login-recovery.recovery   summary.recovery-summary
      label.field.field-recovery input#login-recovery-code.field-input
    div.button-row  button#login-back.button.js-only   button#login-submit.button.button-primary
```

With the script, the two steps show one after the other (the second card's `hidden` attribute
is set and removed); without it both show and one button sends the form.

### `connect`

```
form#connect-form.form
  div.button-row  a#connect-cancel.button   button#connect-submit.button.button-primary
```

`#page-title` is the application's name and `#page-lead` says what it will learn.

### `setup`

```
form#setup-form.form
  section#setup-step-password.card.step.step-password        (when a password is asked)
    label.field.field-password   input#setup-password.field-input
    label.field.field-password2  input#setup-password2.field-input
    p#setup-check-error.form-error
    button#setup-next.button.button-primary.js-only           (or button#setup-submit when it is the only step)
  section#setup-step-authenticator.card.step.step-authenticator   (when an authenticator is asked)
    h2.step-title
    div#setup-qr.qr   p.qr-help   p#setup-secret.secret > code.secret-key
    label.field.field-code       input#setup-code.field-input
    p#setup-code-error.form-error
    div.button-row  button#setup-back.button.js-only   button#setup-submit.button.button-primary
```

The password step comes first and is checked by the server before the authenticator step (the QR
code) shows, so nobody adds a profile to the phone for a password that is then refused.

### `recovery-codes`

```
ul#recovery-codes.codes > li.code-item > code.code      (ten of them)
p#recovery-done.page-done
div.button-row > a#recovery-continue.button.button-primary   (to the homepage, or /login)
```

### `invite`

For a new person it is the `setup` form (same ids) with `label.field.field-name >
input#setup-name.field-input` above the passwords; its script checks at `/invite/<token>/check`.
For a person with an account:

```
form#invite-form.form
  div.button-row  button#invite-accept.button.button-primary
```

`#page-lead` names the signed-in account. The recovery codes page follows a new person's form.

### `no-access`

```
p#noaccess-account.page-account
form#noaccess-form.form
  div.button-row  a#noaccess-back.button   button#noaccess-switch.button.button-primary
```

`#noaccess-back` returns to the application (`?error=access_denied`); `#noaccess-switch` signs
the person out of this device and opens the sign-in again. On the profile, when the person
came from an application, `a#profile-back` leads back to it.

### `setup-invalid`, `error`, `logged-out`

The frame, with `#page-notice` carrying the message; `logged-out` has `a#logged-out-login.button`.

## A small example

```css
:root { --accent: #b3451f; }
body { background: #1b1410 url(background.jpg) center / cover; color: #f3e9e0; font-family: "App Sans", system-ui; }
.main-narrow { max-width: 24rem; }
.brand-logo { max-height: 3.5rem; }
.card { background: rgba(0, 0, 0, .55); border-color: transparent; }
.button-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
#login-submit { text-transform: uppercase; letter-spacing: .05em; }
#auth-origin { font-size: .8rem; }
@font-face { font-family: "App Sans"; src: url(fonts/app.woff2) format("woff2"); }
@media (prefers-color-scheme: light) { body { background-color: #f3e9e0; color: #1b1410; } }
```

There is no dark-mode setting: the sheet decides, with `prefers-color-scheme` as above.

## Signing out from the application

The application sends the browser to

```
AUTH_PUBLIC_URL/logout?client_id=<client>&redirect_uri=<an address registered for it>&state=<any>
```

The service ends this browser's session and, with it, the sessions of **every application on
this device** (other devices are left alone). Then it redirects to `redirect_uri` with `state`
added, and shows no page. The address must be one the client registered (an installed
application registers its public address plus `logoutPath` of its `deploy.json` section, default
`/`; another client: `installer auth client add --logout-redirect ADDRESS`, or later
`installer auth client logout-redirect <client> ADDRESS...`). When the client is unknown or the
address is not registered, nothing is redirected: the person sees the "signed out" page.
