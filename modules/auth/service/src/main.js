// Starts the service: migrations, the two servers (browser and application), a cleanup timer.

import http from 'node:http';
import { Auth } from './auth.js';
import { createApi } from './api.js';
import { loadConfig, VERSION } from './config.js';
import { Hasher, SecretBox } from './crypto.js';
import { createPool, migrate } from './db.js';
import { HttpError, Reply, send } from './http.js';
import { createUi } from './ui.js';

function serve(handler, label) {
  return http.createServer(async (req, res) => {
    try {
      send(res, await handler(req));
    } catch (error) {
      if (error instanceof HttpError) {
        send(res, new Reply(error.status, error.message, { 'Content-Type': 'text/plain; charset=utf-8' }));
      } else if (error?.busy) {
        send(res, new Reply(503, 'A szolgáltatás most túlterhelt, próbáld újra.', { 'Retry-After': '5', 'Content-Type': 'text/plain; charset=utf-8' }));
      } else {
        console.error(`[${label}] ${req.method} ${req.url.split('?')[0]}:`, error);
        send(res, new Reply(500, 'Belső hiba.', { 'Content-Type': 'text/plain; charset=utf-8' }));
      }
    }
  });
}

export async function start(env = process.env) {
  const config = loadConfig(env);
  const pool = createPool(config.databaseUrl);
  await migrate(pool);
  const auth = new Auth({
    pool,
    config,
    box: new SecretBox({ current: config.totpKey, previous: config.totpKeyPrevious }),
    hasher: new Hasher({ limit: config.hashConcurrency }),
  });
  const ui = serve(createUi({ auth, config }), 'ui');
  const api = serve(createApi({ auth, config }), 'api');
  await Promise.all([
    new Promise((resolve) => ui.listen(config.uiPort, config.host, resolve)),
    new Promise((resolve) => api.listen(config.apiPort, config.host, resolve)),
  ]);
  const timer = setInterval(() => auth.cleanup().catch((e) => console.error('cleanup:', e)), 60 * 60 * 1000);
  console.log(`auth ${VERSION} is up (ui ${config.uiPort}, api ${config.apiPort})`);
  const stop = async () => {
    clearInterval(timer);
    await Promise.all([new Promise((r) => ui.close(r)), new Promise((r) => api.close(r))]);
    await pool.end();
  };
  return { config, auth, ui, api, stop };
}

if (process.argv[1] && process.argv[1].replace(/\\/g, '/').endsWith('src/main.js')) {
  const running = await start();
  for (const signal of ['SIGTERM', 'SIGINT']) {
    process.on(signal, () => running.stop().then(() => process.exit(0)));
  }
}
