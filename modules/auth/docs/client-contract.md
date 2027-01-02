# Signing in with the auth service: what an application does

For developers of applications that the installer installs. The installer registers the
application with the service and gives it five environment variables; the application does the
rest over HTTP. The flow is OAuth 2.0 authorization code with PKCE (S256), made small.

## In `deploy.json` (`schemaVersion: 3`)

```json
"modules": {
  "auth": {
    "required": true,
    "description": "Investment",
    "callbackPath": "/auth/callback",
    "logoutPath": "/",
    "access": "all",
    "branding": {
      "theme": "auth-theme.tar.gz", "logo": "logo.svg",
      "tagline": { "en": "Your money", "hu": "A pénzed" }, "defaultLanguage": "hu"
    }
  }
}
```

`logoutPath` (default `/`) is where the service may send people back after a sign-out the
application started (step 5). `branding` is optional: `tagline` (per language, `en` and `hu`),
`defaultLanguage` (`en` or `hu`) and `homepage`, and `theme`, the name of an archive the
application's release carries (`.tar.gz` with the style sheet, the logo and the fonts), with
`logo` and `base`. They are applied every time the application is installed or updated, so the
release is the only source of the look (see [theming](theming.md)). It needs installer 1.2.0.

`homepage` is where *Back to the application* leads (the profile page, the end of an
invitation); left out it is the application's own address, and a path (`/start`) is added to it.

`access: "listed"` lets only the accounts a maintainer lists (`installer auth access grant`) use
the application. `env` may rename the variables: `{"clientId": "MY_CLIENT_ID"}`.

The compose file joins the external network named by `${AUTH_NETWORK}` (the installer writes it
into `compose.env`), so the application can reach the service at `AUTH_API_URL`:

```yaml
services:
  app:
    networks: [default, auth]
networks:
  auth:
    name: ${AUTH_NETWORK}
    external: true
```

## The five variables

| Variable | Meaning |
|---|---|
| `AUTH_PUBLIC_URL` | where the browser goes to sign in, e.g. `https://auth.example.com` |
| `AUTH_API_URL` | where the application talks to the service, `http://auth:2591` (inside Docker only) |
| `AUTH_CLIENT_ID` | the application's client id |
| `AUTH_CLIENT_SECRET` | the client's secret (shown masked; the installer's menu renews it) |
| `AUTH_REDIRECT_URI` | the callback address registered for the client (`https://app.example.com/auth/callback`) |

## The flow

1. **Start.** The application makes a random `state` and a random `code_verifier` (43-128
   characters of `A-Za-z0-9-._~`), keeps both in the browser's session, and redirects the
   browser to
   `AUTH_PUBLIC_URL/authorize?client_id=…&redirect_uri=…&state=…&code_challenge=BASE64URL(SHA256(code_verifier))&code_challenge_method=S256`.
   The redirect address must equal the registered one exactly.
2. **The person signs in** at the service (first time: agrees to link the application). The
   browser returns to `redirect_uri?code=…&state=…`. Check that `state` is the one you made.
   When the person cancels, or the account may not use the application, the browser returns to
   `redirect_uri?error=access_denied&state=…` instead: show your own page, not an error. (The
   service only does this for a registered `redirect_uri`.) A person without access can also
   choose *Use another account* on the service's page.
3. **Exchange the code** within 60 seconds, once:
   `POST AUTH_API_URL/api/v1/token` with HTTP Basic (`client_id:client_secret`) and JSON
   `{"code": "…", "code_verifier": "…", "redirect_uri": "…"}`. The answer is
   `{"sid": "…", "user": {"id","email","name","emailVerified"}, "checkAfter": 60}`. Any failure is `400
   {"error":"invalid_grant"}` (a used code ends the session it made). Keep `sid` in your own
   session (never in a place JavaScript can read); it is not the browser login.
4. **Keep checking.** At least every `checkAfter` seconds (a minute is the limit the service
   gives), `POST /api/v1/session/check` (same Basic) with `{"sid": "…"}`. The answer is
   `{"active": true, "user": {...}, "checkAfter": 60}` or `{"active": false, "reason": …}` with
   `logout`, `device_logout`, `unlinked`, `access_revoked`, `user_disabled`, `user_deleted` or
   `expired`. When it is not active, end your own session. A person who signs out of the service
   (or one device) is signed out of your application at the next check, so that is the longest
   delay. A session that is checked also keeps the person's browser login alive.
5. **Sign out.** Two ways, and they do different things:
   - `POST /api/v1/session/end` with `{"sid": "…"}` ends the application's own session only (the
     person stays signed in to the service and to the other applications).
   - Sending the browser to
     `AUTH_PUBLIC_URL/logout?client_id=…&redirect_uri=…&state=…` signs the person out of the
     service on **this device**, which ends the sessions of every application there (other devices
     are left alone), and redirects to `redirect_uri` with your `state`. The address must be one
     registered for the client: the application's public address plus `logoutPath`. Anything else
     shows the "signed out" page and redirects nowhere. Also end your own session before you
     redirect.
   Sending the browser to `AUTH_PUBLIC_URL/profile` lets the person manage devices and sign out
   everywhere.

**Deleted accounts.** `POST /api/v1/users/check` (same Basic) with `{"ids": ["…", …]}` (at most
100) answers `{"users": {"<id>": "active|disabled|unlinked|deleted|unknown"}}`: `unlinked` is a
person whose access or link was removed, `deleted` an account that no longer exists (the
service keeps the id of an account that had been linked to the application, and nothing else),
`unknown` an id this application never had. An application that keeps people's data by `id` uses
it to find the ones it must remove.

## Invitations

A maintainer makes a link for an address with `installer auth invite add <client> --email
ADDRESS` and sends it by hand (the service sends no mail). The link creates nothing and grants
nothing until the person accepts it on the service's page: a new person chooses a name, a
password and an authenticator; a person who has an account signs in and presses *Accept*. For
an application with `access: "listed"` accepting also grants the access; one with `"all"` is
open, and the link only connects it. Only the invited address can accept, the link works once
and expires (`INVITE_VALID_HOURS`). The person then returns to the application's `homepage`.

Errors of the client itself are `401` (`invalid_client`); five wrong secrets in a row lock the
client for 15 minutes. The secret is only ever sent from the application's server to
`AUTH_API_URL`, never to a browser.

## What the service gives and never gives

The application learns the account's `id` (stable), `email`, `name` and `emailVerified`.
**Identify people by `id` only**: an address can change, and is not proof of who someone is.
`emailVerified` is `true` for an address a maintainer entered, and `false` after the person
changed it in the profile (the service sends no mail yet, so it cannot confirm an address; the
flag is there so an application can tell the two apart later). Accounts that were made before
this flag count as verified. Never the password, the
codes or anything about other applications. An account that is disabled or deleted, or that
breaks the link with the application, ends the application's sessions at the next check.
