// Bot Portal direct backend (Cloudflare Worker, free plan)
// Portal -> this Worker -> IVEX panel API directly. No agent/browser wait.
// Secrets (set in Cloudflare, never in code/chat):
//   PANEL_USERNAME  - IVEX panel login username (secret/var, never in code)
//   PANEL_PASSWORD  - IVEX panel owner password
//   OWNER_PASSWORD  - portal owner-control password (start/stop/restart/diagnostics)
//   PORTAL_PIN      - optional shared PIN for public song/visit; if set, portal must send it
// Vars:
//   PANEL_BASE      - e.g. https://1644607-cb.ivex.club
//   Optional exact panel paths if they differ: PANEL_START_PATH, PANEL_STOP_PATH,
//   PANEL_RESTART_PATH, PANEL_DIAGNOSTICS_PATH, PANEL_STATUS_PATH, PANEL_LOGOUT_PATH

let cachedToken = null;

const cors = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type, Authorization',
};
const json = (obj, status = 200) =>
  new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json', ...cors } });

async function panelLogin(env) {
  const r = await fetch(env.PANEL_BASE + '/api/jack/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: env.PANEL_USERNAME || '', email: env.PANEL_USERNAME || '', password: env.PANEL_PASSWORD }),
  });
  const data = await r.json().catch(() => ({}));
  if (!data.success || !data.data?.token) throw new Error(data.message || 'Panel login failed');
  cachedToken = data.data.token;
  return cachedToken;
}

async function panelRaw(env, method, path, body) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const token = cachedToken || (await panelLogin(env));
    const r = await fetch(env.PANEL_BASE + path, {
      method,
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401 && attempt === 0) { cachedToken = null; continue; }
    const data = await r.json().catch(() => ({ success: false, message: 'No response from the panel' }));
    return { status: r.status, data };
  }
}
async function panel(env, method, path, body) {
  return (await panelRaw(env, method, path, body)).data;
}

// Try candidate panel paths in order; only a 404 moves to the next candidate,
// so a real panel error is returned exactly and an action is never repeated
// after the panel accepted it.
async function panelFirst(env, method, paths, body) {
  let last = null;
  for (const path of paths) {
    const res = await panelRaw(env, method, path, body);
    last = { path, ...res };
    if (res.status !== 404) return last;
  }
  return last;
}
const paths = (env, key, defaults) => env[key] ? [env[key]] : defaults;

/* ---------- Owner auth (password only in env secret) ---------- */
const ownerPassword = env => env.OWNER_PASSWORD || env.PORTAL_OWNER_PASSWORD || '';
function safeEqual(a, b) {
  a = String(a || ''); b = String(b || '');
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
async function hmacHex(secret, text) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(text));
  return [...new Uint8Array(sig)].map(x => x.toString(16).padStart(2, '0')).join('');
}
const sessionSecret = env => env.OWNER_SESSION_SECRET || (ownerPassword(env) + '|' + (env.PANEL_PASSWORD || ''));
async function makeOwnerToken(env) {
  const exp = Date.now() + 12 * 3600 * 1000;
  return exp + '.' + await hmacHex(sessionSecret(env), 'owner|' + exp);
}
async function ownerAuthorized(request, env, body) {
  if (!ownerPassword(env)) return false;
  if (body && safeEqual(body.password, ownerPassword(env))) return true;
  const auth = request.headers.get('Authorization') || '';
  const token = auth.startsWith('Bearer ') ? auth.slice(7) : '';
  const [exp, sig] = token.split('.');
  if (!exp || !sig || Number(exp) < Date.now()) return false;
  return safeEqual(sig, await hmacHex(sessionSecret(env), 'owner|' + exp));
}

const CONTROL = {
  start:       { env: 'PANEL_START_PATH',       method: 'POST', label: 'Bot started',
                 paths: ['/api/jack/start', '/api/jack/bot/start', '/api/jack/controls/start', '/api/jack/start-bot'] },
  stop:        { env: 'PANEL_STOP_PATH',        method: 'POST', label: 'Bot stopped',
                 paths: ['/api/jack/stop', '/api/jack/shutdown', '/api/jack/bot/stop', '/api/jack/controls/stop', '/api/jack/stop-bot'] },
  restart:     { env: 'PANEL_RESTART_PATH',     method: 'POST', label: 'Bot restarted',
                 paths: ['/api/jack/restart', '/api/jack/bot/restart', '/api/jack/controls/restart', '/api/jack/restart-bot'] },
  diagnostics: { env: 'PANEL_DIAGNOSTICS_PATH', method: 'GET',  label: 'Diagnostics',
                 paths: ['/api/jack/diagnostics', '/api/jack/diagnostic', '/api/jack/health', '/api/jack/controls/diagnostics'] },
  'logout-all': { env: 'PANEL_LOGOUT_PATH', method: 'POST', label: 'All panel sessions logged out',
                 paths: ['/api/jack/logout-all', '/api/jack/logout-all-sessions', '/api/jack/controls/logout-all', '/api/jack/auth/logout-all'] },
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === 'OPTIONS') return new Response(null, { headers: cors });

    let body = {};
    if (request.method === 'POST') body = await request.json().catch(() => ({}));

    try {
      /* ----- Owner control panel (password from env secret) ----- */
      if (url.pathname.startsWith('/owner/')) {
        if (!ownerPassword(env)) return json({ success: false, message: 'Owner password is not set on the server' }, 503);
        if (url.pathname === '/owner/login' && request.method === 'POST') {
          if (!safeEqual(body.password, ownerPassword(env)))
            return json({ success: false, message: 'Incorrect owner password' }, 403);
          return json({ success: true, token: await makeOwnerToken(env) });
        }
        if (!(await ownerAuthorized(request, env, body)))
          return json({ success: false, message: 'Incorrect owner password' }, 403);

        if (url.pathname === '/owner/status') {
          const [visit, stream, control] = await Promise.all([
            panel(env, 'GET', '/api/jack/club-visit-status').catch(e => ({ success: false, message: String(e.message || e) })),
            panel(env, 'GET', '/api/jack/stream-state').catch(e => ({ success: false, message: String(e.message || e) })),
            panelFirst(env, 'GET', paths(env, 'PANEL_STATUS_PATH',
              ['/api/jack/status', '/api/jack/bot-status', '/api/jack/controls/status', '/api/jack/overview']))
              .catch(e => ({ status: 0, data: { success: false, message: String(e.message || e) } })),
          ]);
          return json({ success: true, visit, stream,
            control: control.status === 404 ? null : control.data });
        }

        const action = url.pathname.slice('/owner/'.length);
        const spec = CONTROL[action];
        if (spec && request.method === 'POST') {
          const res = await panelFirst(env, spec.method, paths(env, spec.env, spec.paths), {});
          if (res.status === 404)
            return json({ success: false, status: 'error',
              message: 'Panel control endpoint not found. Set ' + spec.env + ' on the Worker.' }, 502);
          const ok = res.data.success !== false && res.status < 400;
          if (ok && action === 'logout-all') cachedToken = null;
          return json(ok
            ? { success: true, status: action, message: res.data.message || spec.label, result: res.data }
            : { success: false, status: 'error', message: res.data.message || (spec.label + ' failed'), result: res.data },
            ok ? 200 : 502);
        }
        return json({ success: false, message: 'Not found' }, 404);
      }

      /* ----- Public portal (optional shared PIN) ----- */
      if (env.PORTAL_PIN && body.pin !== env.PORTAL_PIN && url.searchParams.get('pin') !== env.PORTAL_PIN) {
        return json({ success: false, message: 'Incorrect PIN' }, 403);
      }

      if (url.pathname === '/song' && request.method === 'POST') {
        const song = String(body.song || '').trim();
        if (!song) return json({ success: false, message: 'Please write a song name' }, 400);
        const res = await panel(env, 'POST', '/api/jack/music/play', { songName: song });
        return json(res.success
          ? { success: true, status: 'playing', song }
          : { success: false, status: 'error', message: res.message || 'The song could not be played' });
      }

      if (url.pathname === '/visit' && request.method === 'POST') {
        const code = String(body.club_code || '').trim();
        if (!/^\d{4,10}$/.test(code)) return json({ success: false, message: 'Please enter a valid club code' }, 400);
        const res = await panel(env, 'POST', '/api/jack/update-club-code', { clubCode: code });
        if (res.onCooldown) {
          return json({ success: false, status: 'cooldown', message: res.message || 'Cooldown is in progress', cooldownRemaining: res.cooldownRemaining ?? null });
        }
        return json(res.success
          ? { success: true, status: 'visit_started', club_code: code, returnsAt: res.returnsAt || null }
          : { success: false, status: 'error', message: res.message || 'The bot could not start the visit' });
      }

      if (url.pathname === '/status') {
        const [visit, stream] = await Promise.all([
          panel(env, 'GET', '/api/jack/club-visit-status'),
          panel(env, 'GET', '/api/jack/stream-state'),
        ]);
        return json({ success: true, visit, stream });
      }

      return json({ success: false, message: 'Not found' }, 404);
    } catch (e) {
      return json({ success: false, status: 'error', message: String(e.message || e) }, 502);
    }
  },
};
