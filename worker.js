/* Enigma Owner API (Cloudflare Worker)
   Env: FIREBASE_URL, FIREBASE_TOKEN, DASH_PIN (owner first password), DASH_SECRET, DASH_TOPIC, DM_TOPIC
   Optional: SERVER_PINS = {"<server_id>":"first_password"}  (used when Firebase has no server_pins/<id>) */
const enc = new TextEncoder();
const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
async function hmac(secret, msg) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", key, enc.encode(msg)));
}
async function pbkdf2(pin, salt) {
  const k = await crypto.subtle.importKey("raw", enc.encode(pin), "PBKDF2", false, ["deriveBits"]);
  return hex(await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: enc.encode(salt), iterations: 100000 }, k, 256));
}
function same(a, b) { // constant-time compare
  a = String(a); b = String(b);
  let d = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) d |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return d === 0;
}
const fb = (env, path, method, body) => fetch(env.FIREBASE_URL + "/" + path + ".json?auth=" + encodeURIComponent(env.FIREBASE_TOKEN || ""),
  body === undefined ? { method } : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
async function fbGet(env, path) { try { const r = await fb(env, path, "GET"); if (r.ok) return await r.json(); } catch (e) {} return null; }
async function matches(v, pin) { // true/false, or null when no password is saved
  if (v && typeof v === "object" && v.s && v.h) return same(await pbkdf2(pin, v.s), v.h); // new hashed format
  if (typeof v === "string" && v) return same(pin, v);                                     // old plain format
  if (typeof v === "number") return same(pin, String(v));
  return null;
}
/* Firebase read: "koi value nahi" aur "read fail" alag hain (fail par galat 401 nahi, 503 dete hain) */
async function fbStrict(env, path) {
  try {
    const r = await fb(env, path, "GET");
    if (r.status === 401 || r.status === 403) return { v: null }; // rules deny = value nahi (purana behaviour)
    if (!r.ok) return { err: true };
    return { v: await r.json() };
  } catch (e) { return { err: true }; }
}
/* server="" -> owner password. server=<id> -> that server password (or owner master password).
   Return: "master" | "server" | "error" (Firebase unreachable) | false */
async function checkPin(env, pin, server) {
  if (!pin) return false;
  if (server) {
    const sp = await fbStrict(env, "server_pins/" + server); if (sp.err) return "error";
    const m = await matches(sp.v, pin);
    if (m === true) return "server";
    if (m === null) { try { const e = JSON.parse(env.SERVER_PINS || "{}"); if (e[server] && same(pin, e[server])) return "server"; } catch (e) {} }
    return await checkPin(env, pin, "");
  }
  const op = await fbStrict(env, "dashboard_pin"); if (op.err) return "error";
  const m = await matches(op.v, pin);
  if (m !== null) return m ? "master" : false;
  return env.DASH_PIN && same(pin, env.DASH_PIN) ? "master" : false; // fallback: first password
}
/* ---- login session token (12h). Dashboard password browser mein save nahi karta, sirf ye token.
   Token HMAC se check hota hai: Firebase / PBKDF2 ki zaroorat nahi, isliye baar baar login nahi mangta ---- */
const SESS_TTL = 12 * 3600;
const tokSig = (env, p) => hmac("sess|" + env.DASH_SECRET, p);
async function mkToken(env, who, server) {
  const iat = Math.floor(Date.now() / 1000);
  const p = ["tk1", who, server || "-", iat, iat + SESS_TTL].join(".");
  return p + "." + await tokSig(env, p);
}
const revCache = new Map();
async function revokedAfter(env, scope) { // password change ke baad purane tokens band
  const c = revCache.get(scope); if (c && Date.now() - c.t < 30000) return c.v;
  const r = await fbStrict(env, "revoked/" + scope);
  const v = r.err ? 0 : (Number(r.v) || 0); // read fail: token ka HMAC hi kaafi hai
  revCache.set(scope, { t: Date.now(), v }); return v;
}
async function readToken(env, t) {
  const a = String(t || "").split("."); if (a.length !== 6 || a[0] !== "tk1") return null;
  if (!same(await tokSig(env, a.slice(0, 5).join(".")), a[5])) return null;
  const iat = +a[3], exp = +a[4], now = Date.now() / 1000;
  if (!(exp > now) || !(iat <= now + 60)) return null;
  const who = a[1], server = a[2] === "-" ? "" : a[2];
  if (who !== "master" && who !== "server") return null;
  if (iat <= await revokedAfter(env, who === "master" ? "owner" : server)) return null;
  return { who, server };
}
const SERVER_CMDS = ["startbot","stopbot","maintenance_on","maintenance_off","stopmusic","say","sayall","leaveserver","timeout","untimeout",
  "kick","ban","unban","block","unblock","dmuser","nick","avatar","tone",
  "membersearch","spamword_add","spamword_remove","spamword_list","blockedlist",
  "tone_add","tone_remove","tone_restore","tone_list",
  "specific_add","specific_remove","specific_restore","specific_list"].map(x => "owner_server_" + x);
/* Signed command -> Firebase queue (primary; ntfy publish is rate-limited).
   ntfy is only a fallback if the Firebase write fails. */
async function queueCommand(env, type, details, req) {
  const ts = Math.floor(Date.now() / 1000);
  const sig = await hmac(env.DASH_SECRET, type + "|" + details + "|" + ts);
  const id = ts + "-" + hex(crypto.getRandomValues(new Uint8Array(8)));
  const w = await fb(env, "dashboard_cmds/" + id, "PUT",
    { type, details, ts, sig, req: req || "" });
  if (w.ok) return true;
  const r = await fetch("https://ntfy.adminforge.de/" + env.DASH_TOPIC,
    { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type, details, ts, sig, req: req || "" }) });
  return r.ok;
}
/* best-effort brute-force roak (har IP: 8 galat try / 10 min) */
const fails = new Map();
const limited = ip => { const f = fails.get(ip); return !!f && f.n >= 8 && Date.now() - f.t < 600000; };
const noteFail = ip => { const f = fails.get(ip); if (f && Date.now() - f.t < 600000) { f.n++; f.t = Date.now(); } else fails.set(ip, { n: 1, t: Date.now() }); };
const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Allow-Methods": "GET,POST,OPTIONS" };
const json = (o, s = 200) => new Response(JSON.stringify(o), { status: s, headers: { ...cors, "Content-Type": "application/json" } });

export default { async fetch(req, env) {
  if (req.method === "OPTIONS") return new Response(null, { headers: cors });
  const url = new URL(req.url), ip = req.headers.get("CF-Connecting-IP") || "?";
  let body = {}; if (req.method === "POST") { try { body = await req.json(); } catch (e) {} }
  const cred = String(body.pin || url.searchParams.get("pin") || "");
  const server = String(body.server || url.searchParams.get("server") || "");
  if (server && !/^\d{15,25}$/.test(server)) return json({ ok: false, error: "bad server id" }, 400);
  let who = false;
  if (cred.startsWith("tk1.")) { // login token
    const t = await readToken(env, cred);
    if (t && (t.who === "master" || (server && t.server === server))) who = t.who;
    if (!who) return json({ ok: false, error: "session expired" }, 401);
  } else {                        // password
    if (limited(ip)) return json({ ok: false, error: "too many attempts" }, 429);
    who = await checkPin(env, cred, server);
    if (who === "error") return json({ ok: false, error: "Password store is unreachable. Try again in a moment." }, 503);
    if (!who) { noteFail(ip); return json({ ok: false, error: "wrong password" }, 401); }
    fails.delete(ip);
  }

  if (url.pathname === "/login") return json({ ok: true, who, token: await mkToken(env, who, who === "master" ? "" : server) });

  if (url.pathname === "/changepin") { // password goes directly from Worker to Firebase (not through ntfy)
    const nw = String(body.newPin || "");
    if (nw.length < 6 || nw.length > 64) return json({ ok: false, error: "New password must be 6 to 64 characters" }, 400);
    const path = server ? "server_pins/" + server : "dashboard_pin";
    const old = await fbGet(env, path);
    const salt = hex(crypto.getRandomValues(new Uint8Array(16)));
    const w = await fb(env, path, "PUT", { s: salt, h: await pbkdf2(nw, salt) });
    if (!w.ok) return json({ ok: false, error: "Password save failed (HTTP " + w.status + "). Please try again later." }, 502);
    const chk = await checkPin(env, nw, server);
    if (!chk || chk === "error" || (server && chk !== "server")) { // saved but Worker could not read it back: restore the old one
      try { await fb(env, path, old === null ? "DELETE" : "PUT", old === null ? undefined : old); } catch (e) {}
      return json({ ok: false, error: "Password change could not be confirmed, so it was cancelled. The old password is still active." }, 500);
    }
    const scope = server || "owner"; // is password ke purane login tokens band
    try { await fb(env, "revoked/" + scope, "PUT", Math.floor(Date.now() / 1000)); revCache.delete(scope); } catch (e) {}
    return json({ ok: true });
  }

  if (url.pathname === "/avatar") { // gallery upload: image to Firebase, small command through ntfy
    const img = String(body.image || "");
    if (!server) return json({ ok: false, error: "server missing" }, 400);
    if (img.length > 900000 || !/^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+\/=]+$/.test(img)) return json({ ok: false, error: "Image is invalid or too large" }, 400);
    const w = await fb(env, "server_avatars/" + server, "PUT", img);
    if (!w.ok) return json({ ok: false, error: "Picture save failed (HTTP " + w.status + ")" }, 502);
    const ok = await queueCommand(env, "owner_server_avatar",
      server + " | fb:upload", "");
    return json({ ok });
  }

  if (url.pathname === "/command") {
    const type = String(body.type || ""), details = String(body.details || "");
    const req = /^[A-Za-z0-9_-]{8,40}$/.test(String(body.req || ""))
      ? String(body.req) : "";
    if (!type.startsWith("owner_") || details.length > 3000) return json({ ok: false }, 400);
    if (server && who !== "master") { // server owner: only fixed commands for their own server
      if (!SERVER_CMDS.includes(type) || details.split(" | ")[0].trim() !== server) return json({ ok: false, error: "not allowed" }, 403);
    }
    if (server && who === "master" && type.startsWith("owner_server_")
        && details.split(" | ")[0].trim() !== server)
      return json({ ok: false, error: "not allowed" }, 403);
    const ok = await queueCommand(env, type, details, req);
    return json({ ok, req });
  }

  if (url.pathname === "/result") { // dashboard reads a bot result by req id
    const req = String(body.req || "");
    if (!/^[A-Za-z0-9_-]{8,40}$/.test(req))
      return json({ ok: false, error: "bad request id" }, 400);
    const v = await fbGet(env, "dashboard_results/" + req);
    if (!v || typeof v !== "object") return json({ ok: true, ready: false });
    if (server && who !== "master" && String(v.server || "") !== server
        && !(v.kind === "error" && !v.server))
      return json({ ok: false, error: "not allowed" }, 403);
    if (Date.now() / 1000 - Number(v.ts || 0) > 600)
      return json({ ok: true, ready: false });
    return json({ ok: true, ready: true, result: v });
  }

  if (url.pathname === "/dm") { // DM inbox is for the bot owner only (Firebase)
    if (server) return json({ ok: false, error: "not allowed" }, 403);
    const v = await fbGet(env, "dm_inbox");
    let items = (v && typeof v === "object") ? Object.values(v) : [];
    items = items.filter(x => x && typeof x === "object" && x.text)
      .sort((a, b) => Number(a.ts || 0) - Number(b.ts || 0));
    return json({ ok: true, items: items.slice(-50).reverse() });
  }
  return json({ ok: false }, 404);
} };
