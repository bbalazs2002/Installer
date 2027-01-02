// The application-facing routes (API port): machine to machine, authenticated with the client's
// own secret (HTTP Basic). Nothing here is reachable from a browser session.

import { AuthError } from './auth.js';
import { HttpError, Reply, json, readBody } from './http.js';

const unauthorized = () =>
  json({ error: 'invalid_client' }, 401, { 'WWW-Authenticate': 'Basic realm="auth", charset="UTF-8"' });

export function createApi({ auth }) {
  return async function handle(req) {
    const url = new URL(req.url, 'http://auth');
    if (req.method === 'GET' && url.pathname === '/healthz') return json({ ok: true });
    if (req.method !== 'POST' || !url.pathname.startsWith('/api/v1/')) {
      return json({ error: 'not_found' }, 404);
    }
    const client = await auth.authenticateClient(req.headers.authorization ?? '');
    if (!client) return unauthorized();
    const body = await readBody(req);
    switch (url.pathname) {
      case '/api/v1/token':
        try {
          return json(await auth.exchangeCode(client, body));
        } catch (error) {
          if (error instanceof AuthError) return json({ error: 'invalid_grant' }, 400);
          throw error;
        }
      case '/api/v1/session/check':
        return json(await auth.checkSession(client, body.sid));
      case '/api/v1/users/check':
        try {
          return json(await auth.checkUsers(client, body.ids));
        } catch (error) {
          if (error instanceof AuthError) return json({ error: 'invalid_request' }, 400);
          throw error;
        }
      case '/api/v1/session/end':
        await auth.endSession(client, body.sid);
        return json({ ok: true });
      default:
        return json({ error: 'not_found' }, 404);
    }
  };
}

export { HttpError, Reply };
