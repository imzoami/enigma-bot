// ---- util.js ----
// Pure helpers shared by the Worker and the local tests.
const enc = new TextEncoder();

const nowSec = () => Math.floor(Date.now() / 1000);
const utcDay = (d = new Date()) => d.toISOString().slice(0, 10);
const uuid = () => crypto.randomUUID();

function json(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', ...extraHeaders },
  });
}
function err(status, code, message) {
  return json({ error: { code, message } }, status, { 'cache-control': 'no-store' });
}

const b64url = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
function b64urlDecode(s) {
  s = s.replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}
const hex = (bytes) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, '0')).join('');

async function sha256Hex(text) {
  return hex(await crypto.subtle.digest('SHA-256', enc.encode(text)));
}
async function hmacHex(secret, text) {
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return hex(await crypto.subtle.sign('HMAC', key, enc.encode(text)));
}
async function hmacBytes(secretBytes, text) {
  const key = await crypto.subtle.importKey('raw', secretBytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return new Uint8Array(await crypto.subtle.sign('HMAC', key, enc.encode(text)));
}

// Constant-time string compare (lengths of hashes are not secret).
function timingSafeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

// --- Ticket code: JDC-XXXX-XXXX-XXXX, Crockford base32 (no I,L,O,U), 60-bit ---
const CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
function makeTicketCode() {
  const bytes = crypto.getRandomValues(new Uint8Array(8)); // 64 bits, take 60
  let bits = 0n;
  for (const b of bytes) bits = (bits << 8n) | BigInt(b);
  bits &= (1n << 60n) - 1n;
  let chars = '';
  for (let i = 0; i < 12; i++) {
    chars = CROCKFORD[Number(bits & 31n)] + chars;
    bits >>= 5n;
  }
  return `JDC-${chars.slice(0, 4)}-${chars.slice(4, 8)}-${chars.slice(8, 12)}`;
}
function normalizeTicketCode(input) {
  if (typeof input !== 'string') return null;
  const cleaned = input.toUpperCase().replace(/[^0-9A-Z]/g, '').replace(/^JDC/, '');
  if (!/^[0-9ABCDEFGHJKMNPQRSTVWXYZ]{12}$/.test(cleaned)) return null;
  return `JDC-${cleaned.slice(0, 4)}-${cleaned.slice(4, 8)}-${cleaned.slice(8, 12)}`;
}

// --- Video type / magic bytes ---
const VIDEO_TYPES = {
  'video/mp4': 'mp4',
  'video/webm': 'webm',
  'video/quicktime': 'mov',
};
function magicOk(contentType, first16) {
  if (!first16 || first16.length < 8) return false;
  if (contentType === 'video/webm') {
    return first16[0] === 0x1a && first16[1] === 0x45 && first16[2] === 0xdf && first16[3] === 0xa3;
  }
  // MP4/MOV: 'ftyp' box type at bytes 4..8
  return String.fromCharCode(first16[4], first16[5], first16[6], first16[7]) === 'ftyp';
}

// --- Menu fallback: Home -> Videos -> Support, else closed ---
function firstEnabledPage(menu) {
  if (menu.home) return 'home';
  if (menu.videos) return 'videos';
  if (menu.support) return 'support';
  return 'closed';
}

// --- Social URL validation: https + matching host, empty hides icon ---
const SOCIAL_HOSTS = {
  facebook: 'facebook.com',
  instagram: 'instagram.com',
  snapchat: 'snapchat.com',
};
function validSocialUrl(network, value) {
  if (value === '') return true;
  let u;
  try { u = new URL(value); } catch { return false; }
  if (u.protocol !== 'https:') return false;
  const host = SOCIAL_HOSTS[network];
  return u.hostname === host || u.hostname.endsWith('.' + host);
}
function validHttpsUrl(value) {
  if (value === '') return true;
  try { return new URL(value).protocol === 'https:'; } catch { return false; }
}

// --- Caps: defaults + hard ceilings (design section 5) ---
const CAP_DEFS = {
  'caps.max_video_mb': { def: 50, max: 100 },
  'caps.uploads_per_day': { def: 20, max: 200 },
  'caps.uploads_per_ip_day': { def: 2, max: 10 },
  'caps.pending_cap_mb': { def: 2048, max: 2560 },
  'caps.approved_cap_mb': { def: 7168, max: 7168 },
  'caps.tickets_per_ip_day': { def: 3, max: 10 },
  'caps.tickets_per_day': { def: 100, max: 300 },
  'caps.ticket_status_per_ip_hour': { def: 10, max: 30 },
  'caps.media_daily_mb': { def: 800, max: 1000 },
  'caps.media_daily_reads': { def: 2000, max: 2400 },
};
const MB = 1024 * 1024;
function validateCaps(caps) {
  for (const [key, def] of Object.entries(CAP_DEFS)) {
    const v = caps[key];
    if (!Number.isFinite(v) || v <= 0 || v > def.max) return `${key} must be between 1 and ${def.max}.`;
  }
  if (caps['caps.pending_cap_mb'] + caps['caps.approved_cap_mb'] > 9728) {
    return 'Pending + approved storage cannot exceed 9.5 GB.';
  }
  return null;
}
const TOURNAMENT_PRESET = {
  'caps.max_video_mb': 100,
  'caps.uploads_per_day': 100,
  'caps.uploads_per_ip_day': 5,
  'caps.pending_cap_mb': 2560,
  'caps.approved_cap_mb': 7168,
};
const NORMAL_PRESET = Object.fromEntries(Object.entries(CAP_DEFS).map(([k, d]) => [k, d.def]));

// --- Range parsing for the media route ---
// Returns {start,end} inclusive, 'invalid', 'ignore' (multi-range / bad syntax), or null (no header).
function parseRange(header, size) {
  if (!header) return null;
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m) return 'ignore';
  const [, a, b] = m;
  if (a === '' && b === '') return 'ignore';
  if (a === '') {
    const suffix = Number(b);
    if (suffix <= 0) return 'invalid';
    return { start: Math.max(0, size - suffix), end: size - 1 };
  }
  const start = Number(a);
  if (start >= size) return 'invalid';
  const end = b === '' ? size - 1 : Math.min(Number(b), size - 1);
  if (end < start) return 'invalid';
  return { start, end };
}

const CHUNK_SIZE = 4 * 1024 * 1024;
function chunksForRange(start, end) {
  const first = Math.floor(start / CHUNK_SIZE);
  const last = Math.floor(end / CHUNK_SIZE);
  const out = [];
  for (let i = first; i <= last; i++) out.push(i);
  return out;
}

// video_date: YYYY-MM-DD, not more than 1 day in the future (Asia/Riyadh today + 1)
function validVideoDate(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s || '')) return false;
  const d = new Date(s + 'T00:00:00Z');
  if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== s) return false;
  const riyadhToday = new Date(Date.now() + 3 * 3600 * 1000).toISOString().slice(0, 10);
  const limit = new Date(new Date(riyadhToday + 'T00:00:00Z').getTime() + 86400000).toISOString().slice(0, 10);
  return s <= limit;
}
const riyadhToday = () => new Date(Date.now() + 3 * 3600 * 1000).toISOString().slice(0, 10);

const cleanStr = (v, max) => (typeof v === 'string' ? v.trim().slice(0, max) : '');

// Spotlight uploads: JPG image (max 5 MB) or video (same types/cap as videos).
const SPOTLIGHT_IMAGE_MAX_MB = 5;
function jpegMagicOk(first16) {
  return !!first16 && first16.length >= 3 && first16[0] === 0xff && first16[1] === 0xd8 && first16[2] === 0xff;
}

// ---- b2.js ----
// Minimal SigV4 signer + Backblaze B2 S3-compatible client.
// No AWS SDK (CPU budget, design 7.1). Date-scoped signing key cached in isolate.

let cachedKey = null; // {date, secret, keyBytes}

async function signingKey(secret, date, region) {
  if (cachedKey && cachedKey.date === date && cachedKey.secret === secret && cachedKey.region === region) {
    return cachedKey.keyBytes;
  }
  let k = await hmacBytes(enc.encode('AWS4' + secret), date);
  k = await hmacBytes(k, region);
  k = await hmacBytes(k, 's3');
  k = await hmacBytes(k, 'aws4_request');
  cachedKey = { date, secret, region, keyBytes: k };
  return k;
}

const amzDate = (d = new Date()) => d.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
const uriEncode = (s, encodeSlash = true) =>
  encodeURIComponent(s).replace(/[!*'()]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase())
    .replace(/%2F/g, encodeSlash ? '%2F' : '/');

// env: B2_ENDPOINT (e.g. s3.eu-central-003.backblazeb2.com), B2_REGION (eu-central-003),
//      B2_BUCKET, B2_KEY_ID, B2_APPLICATION_KEY (secrets, set outside chat)
function b2Config(env) {
  // Accept endpoint with or without scheme/path; region must match endpoint.
  const endpoint = String(env.B2_ENDPOINT || '').trim()
    .replace(/^https?:\/\//, '').replace(/\/.*$/, '');
  let region = String(env.B2_REGION || '').trim();
  const m = /^s3\.([a-z0-9-]+)\.backblazeb2\.com$/.exec(endpoint);
  if (m) region = m[1]; // endpoint is the source of truth for signing region
  return {
    endpoint,
    region,
    bucket: String(env.B2_BUCKET || '').trim(),
    keyId: String(env.B2_KEY_ID || '').trim(),
    secret: String(env.B2_APPLICATION_KEY || '').trim(),
  };
}

class B2Error extends Error {
  constructor(status, code, message) {
    super(`B2 error ${status}${code ? ' ' + code : ''}`);
    this.status = status; this.code = code || ''; this.b2Message = message || '';
  }
}

async function b2ErrorFrom(res) {
  let code = ''; let message = '';
  try {
    const text = await res.text();
    code = (/<Code>([^<]+)<\/Code>/.exec(text) || [])[1] || '';
    message = (/<Message>([^<]+)<\/Message>/.exec(text) || [])[1] || '';
  } catch { /* body unreadable */ }
  return new B2Error(res.status, code, message.slice(0, 200));
}
const b2Host = (cfg) => `${cfg.bucket}.${cfg.endpoint}`;
const b2Url = (cfg, key) => `https://${b2Host(cfg)}/${uriEncode(key, false)}`;

// Presigned URL. signedHeaders: extra headers the client MUST send exactly
// (content-type / content-length for uploads, so size/type cannot be swapped).
async function presign(cfg, method, key, expiresSec, signedHeaders = {}) {
  const now = new Date();
  const date = amzDate(now).slice(0, 8);
  const stamp = amzDate(now);
  const scope = `${date}/${cfg.region}/s3/aws4_request`;
  const headers = { host: b2Host(cfg), ...signedHeaders };
  const signedNames = Object.keys(headers).map((h) => h.toLowerCase()).sort();
  const canonicalHeaders = signedNames.map((h) => `${h}:${String(headers[h] ?? headers[Object.keys(headers).find((k) => k.toLowerCase() === h)]).trim()}\n`).join('');
  const query = new URLSearchParams({
    'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
    'X-Amz-Credential': `${cfg.keyId}/${scope}`,
    'X-Amz-Date': stamp,
    'X-Amz-Expires': String(expiresSec),
    'X-Amz-SignedHeaders': signedNames.join(';'),
  });
  const canonicalQuery = [...query.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => `${uriEncode(k)}=${uriEncode(v)}`).join('&');
  const canonicalRequest = [method, '/' + uriEncode(key, false), canonicalQuery, canonicalHeaders, signedNames.join(';'), 'UNSIGNED-PAYLOAD'].join('\n');
  const stringToSign = ['AWS4-HMAC-SHA256', stamp, scope, await sha256Hex(canonicalRequest)].join('\n');
  const keyBytes = await signingKey(cfg.secret, date, cfg.region);
  const signature = hex(await hmacBytes(keyBytes, stringToSign));
  return `${b2Url(cfg, key)}?${canonicalQuery}&X-Amz-Signature=${signature}`;
}

// Server-side signed request (HEAD / GET range / copy / delete).
async function b2Request(cfg, method, key, { headers = {}, query = '', body = undefined, payloadHash = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855' } = {}) {
  const now = new Date();
  const date = amzDate(now).slice(0, 8);
  const stamp = amzDate(now);
  const scope = `${date}/${cfg.region}/s3/aws4_request`;
  const allHeaders = { host: b2Host(cfg), 'x-amz-content-sha256': payloadHash, 'x-amz-date': stamp, ...headers };
  // Sign only stable headers. Range/content-type/copy-source are sent
  // unsigned so a runtime rewrite cannot break the signature.
  const signedNames = ['host', 'x-amz-content-sha256', 'x-amz-date',
    ...(headers['x-amz-copy-source'] ? ['x-amz-copy-source'] : [])].sort();
  const lower = Object.fromEntries(Object.entries(allHeaders).map(([k, v]) => [k.toLowerCase(), v]));
  const canonicalHeaders = signedNames.map((h) => `${h}:${String(lower[h]).trim()}\n`).join('');
  const canonicalRequest = [method, '/' + uriEncode(key, false), query, canonicalHeaders, signedNames.join(';'), payloadHash].join('\n');
  const stringToSign = ['AWS4-HMAC-SHA256', stamp, scope, await sha256Hex(canonicalRequest)].join('\n');
  const keyBytes = await signingKey(cfg.secret, date, cfg.region);
  const signature = hex(await hmacBytes(keyBytes, stringToSign));
  const authorization = `AWS4-HMAC-SHA256 Credential=${cfg.keyId}/${scope}, SignedHeaders=${signedNames.join(';')}, Signature=${signature}`;
  const url = b2Url(cfg, key) + (query ? '?' + query : '');
  const init = { method, headers: { ...allHeaders, authorization }, body };
  if (body instanceof ReadableStream) init.duplex = 'half';
  return fetch(url, init);
}

async function b2Head(cfg, key) {
  const res = await b2Request(cfg, 'HEAD', key);
  if (res.status === 404) return null;
  if (!res.ok) throw new B2Error(res.status, '', `HEAD ${key} failed`);
  return {
    size: Number(res.headers.get('content-length')),
    contentType: res.headers.get('content-type'),
    etag: (res.headers.get('etag') || '').replace(/"/g, ''),
  };
}

async function b2GetRange(cfg, key, start, end) {
  const res = await b2Request(cfg, 'GET', key, { headers: { range: `bytes=${start}-${end}` } });
  if (!res.ok && res.status !== 206) throw await b2ErrorFrom(res);
  return res;
}

async function b2Copy(cfg, fromKey, toKey) {
  const res = await b2Request(cfg, 'PUT', toKey, {
    headers: { 'x-amz-copy-source': `/${cfg.bucket}/${uriEncode(fromKey, false)}` },
  });
  const text = await res.text();
  // S3 copy can return 200 with an embedded <Error>; check both.
  if (!res.ok || text.includes('<Error>')) {
    const code = (/<Code>([^<]+)<\/Code>/.exec(text) || [])[1] || '';
    const msg = (/<Message>([^<]+)<\/Message>/.exec(text) || [])[1] || '';
    throw new B2Error(res.status, code, msg || `copy ${fromKey} failed`);
  }
  const etagMatch = /<ETag>"?([^"<]+)"?<\/ETag>/.exec(text);
  return { etag: etagMatch ? etagMatch[1] : null };
}

async function b2Delete(cfg, key) {
  const res = await b2Request(cfg, 'DELETE', key);
  if (!res.ok && res.status !== 404) throw await b2ErrorFrom(res);
  // S3 delete without versionId hides the object; lifecycle permanently
  // deletes hidden versions within 1 day (design 9.5).
}

async function b2PutStream(cfg, key, body, contentType, contentLength) {
  const bytes = body instanceof Uint8Array ? body : new Uint8Array(body);
  const payloadHash = hex(await crypto.subtle.digest('SHA-256', bytes));
  const res = await b2Request(cfg, 'PUT', key, {
    headers: { 'content-type': contentType },
    body: bytes,
    payloadHash,
  });
  if (!res.ok) throw await b2ErrorFrom(res);
  return res;
}

// ---- auth.js ----
// Admin password (plain Worker secret, timing-safe compare) and signed session cookie.


// Admin password is the Worker secret ADMIN_PASSWORD (plain value set only
// in Cloudflare secrets, never in code/D1/frontend). Compare SHA-256 digests
// in constant time so neither length nor matching prefix leaks through timing.
// ADMIN_PEPPER is optional: when set, both values are HMACed with it first.
async function verifyPassword(env, password) {
  const expected = env.ADMIN_PASSWORD;
  if (typeof expected !== 'string' || expected.length === 0) return false;
  if (typeof password !== 'string' || password.length === 0) return false;
  const digest = env.ADMIN_PEPPER
    ? (value) => hmacHex(env.ADMIN_PEPPER, value)
    : sha256Hex;
  const [actualDigest, expectedDigest] = await Promise.all([
    digest(password),
    digest(expected),
  ]);
  return timingSafeEqual(actualDigest, expectedDigest);
}

async function makeSession(env, sessionVersion) {
  const payload = b64url(enc.encode(JSON.stringify({
    sub: 'admin', iat: nowSec(), exp: nowSec() + 7 * 86400, ver: sessionVersion,
  })));
  const sig = await hmacHex(env.SESSION_SECRET, payload);
  return `${payload}.${sig}`;
}

async function readSession(env, token, currentVersion) {
  if (!token || !token.includes('.')) return null;
  const [payload, sig] = token.split('.');
  const expected = await hmacHex(env.SESSION_SECRET, payload);
  if (!timingSafeEqual(sig, expected)) return null;
  let data;
  try { data = JSON.parse(new TextDecoder().decode(b64urlDecode(payload))); } catch { return null; }
  if (data.sub !== 'admin' || data.exp < nowSec() || data.ver !== currentVersion) return null;
  return data;
}

function parseCookies(request) {
  const out = {};
  for (const part of (request.headers.get('cookie') || '').split(';')) {
    const i = part.indexOf('=');
    if (i > 0) out[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return out;
}

const sessionCookie = (token) =>
  `jdc_session=${token}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=${7 * 86400}`;
const csrfCookie = (token) =>
  `jdc_csrf=${token}; Secure; SameSite=Lax; Path=/; Max-Age=${7 * 86400}`;
const clearCookies = [
  'jdc_session=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0',
  'jdc_csrf=; Secure; SameSite=Lax; Path=/; Max-Age=0',
];

// ---- ai.js ----
// AI auto-reply for support tickets / Support Us.
// Website topics only. No personal or internal information, ever.
// If OpenAI is unavailable, a topic-aware short guide is used instead of a
// generic repeat, and a safe error code is returned for Activity logging.
const AI_REFUSAL =
  'I can only help with this website: Home, Videos upload and approval, '
  + 'Support tickets, joining the club, announcements, Spotlight, menu and social links. '
  + 'For anything else, please wait for the admin reply on your ticket.';

const WEBSITE_FACTS = [
  'This is the official website of the 410 JUTTDONTCARE Ludo Star Club.',
  'Home page: club code with a Copy button, announcements, Spotlight, and social links.',
  'Videos page: open Videos, write your name, video title and date, choose the video from your gallery, complete the verification once, then tap Upload. Videos appear publicly only after admin approval. Pending videos are private.',
  'Support page: visitors send a support ticket and get a ticket code. They check status and admin replies with that code, and can send a follow-up message.',
  'Support Us: a live chat on the website for a quick reply.',
  'Joining the club: copy the club code from the Home page and use it in Ludo Star. For joining problems, send a Support ticket in the Club joining category.',
  'Announcements and Spotlight are posted by the admin on the Home page.',
  'Menu items (Home, Videos, Support) can be switched on or off by the admin; a closed page means that section is temporarily unavailable.',
  'Social links are on the Home page under Follow Us.',
  'If you do not know the answer from these facts, say the admin will reply on the ticket. Never invent facts, dates, codes or links.',
].join('\n');

const BLOCKED = /\b(password|passwd|token|api[\s-]?key|secret|credential|backend|source code|codebase|server|hosting|host|storage|bucket|payload|database|admin panel login|personal|phone number|address|salary|income)\b/i;

function isBlockedTopic(text) {
  return BLOCKED.test(String(text || ''));
}

// Roman Urdu (Latin script) detection: common words a visitor types.
const ROMAN_URDU = /\b(mu?jhe?|muja|mujhe|kasa|kaise|kese|nhi|nahi|btana|batao|btao|samj|samajh|chahiya|chahiye|karna|karo|mera|meri|kahan|kidhar|kyun|kyo|wala|wali|hai|hain|ho|raha|rhi|gaya|gya|zara|yar|bhai|sirf|phir|abhi|abi|theek|acha|shukriya|assalam|salam)\b/i;

function isRomanUrdu(text) {
  return ROMAN_URDU.test(String(text || ''));
}

// Urdu/Arabic script detection: visitor wrote in Urdu script, reply in it.
function isUrduScript(text) {
  return /[\u0600-\u06FF]/.test(String(text || ''));
}

// Topic-aware fallback: direct short guide in the visitor's language.
// Never a generic "team will reply" repeat.
function fallbackReply(userText, settings = {}) {
  const text = String(userText || '').toLowerCase();
  const urdu = isRomanUrdu(text);
  const urduScript = isUrduScript(text);
  const clubCode = settings['site.club_code'] || '';
  const pick = (en, ur, urScript) => (urduScript && urScript ? urScript : urdu ? ur : en);

  if (/\b(video|upload|gallery|clip)\b/.test(text) || /ویڈیو|اپلوڈ/.test(text)) {
    return pick(
      'Open the Videos page, write your name, video title and date, then choose your video from the gallery.\nComplete the verification once and tap Upload; it shows after admin approval.',
      'Videos page kholo, apna naam, video ka title aur date likho, phir gallery se video choose karo.\nVerification ek dafa complete karke Upload dabao; admin approve kare to video website par ayegi.',
      'ویڈیوز پیج کھولیں، اپنا نام، ویڈیو کا ٹائٹل اور تاریخ لکھیں، پھر گیلری سے ویڈیو منتخب کریں۔\nتصدیق ایک دفعہ مکمل کر کے اپلوڈ دبائیں؛ ایڈمن منظور کرے تو ویڈیو ویب سائٹ پر آئے گی۔');
  }
  if (/\b(join|club code|code|member|add ho|shamil)\b/.test(text) || /کلب|جوائن|کوڈ/.test(text)) {
    return pick(
      `Copy the club code${clubCode ? ' ' + clubCode : ''} from the Home page and use it in Ludo Star to join.\nIf joining fails, send a Support ticket in the Club joining category.`,
      `Home page se club code${clubCode ? ' ' + clubCode : ''} copy karke Ludo Star mein use karo, club join ho jayega.\nJoin na ho to Support mein Club joining category ka ticket bhejo.`,
      `ہوم پیج سے کلب کوڈ${clubCode ? ' ' + clubCode : ''} کاپی کر کے لڈو اسٹار میں استعمال کریں، کلب جوائن ہو جائے گا۔\nجوائن نہ ہو تو سپورٹ میں کلب جوائننگ کیٹیگری کا ٹکٹ بھیجیں۔`);
  }
  if (/\b(ticket|status|reply|jawab|follow)\b/.test(text) || /ٹکٹ|جواب/.test(text)) {
    return pick(
      'On the Support page, enter your ticket code under Check Ticket Status to see the admin reply.\nYou can also send a follow-up message from there.',
      'Support page par Check Ticket Status mein apna ticket code likho, admin ka reply wahan dikhega.\nWahin se follow-up message bhi bhej sakte ho.',
      'سپورٹ پیج پر ٹکٹ اسٹیٹس میں اپنا ٹکٹ کوڈ لکھیں، ایڈمن کا جواب وہاں نظر آئے گا۔\nوہیں سے فالو اپ پیغام بھی بھیج سکتے ہیں۔');
  }
  if (/\b(announcement|spotlight|news|update)\b/.test(text)) {
    return pick(
      'Announcements and Spotlight are on the Home page, posted by the admin.\nCheck the Home page for the latest club updates.',
      'Announcements aur Spotlight Home page par hain, admin wahan post karta hai.\nLatest club updates ke liye Home page check karo.',
      'اعلانات اور اسپاٹ لائٹ ہوم پیج پر ہیں، ایڈمن وہاں پوسٹ کرتا ہے۔\nتازہ کلب اپڈیٹس کے لیے ہوم پیج دیکھیں۔');
  }
  if (/\b(snapchat|facebook|instagram|social|follow)\b/.test(text)) {
    return pick(
      'Social links are on the Home page under Follow Us.\nTap the button there to open the club profile.',
      'Social links Home page par Follow Us ke neeche hain.\nWahan button dabao, club profile khul jayegi.',
      'سوشل لنکس ہوم پیج پر فالو اس کے نیچے ہیں۔\nوہاں بٹن دبائیں، کلب پروفائل کھل جائے گی۔');
  }
  if (/^\s*(hi|hello|hey|salam|assalam|aoa)\b/.test(text) || /^\s*(السلام|سلام)/.test(text)) {
    return pick(
      'Hello! Ask me about video upload, joining the club, or support tickets.\nI will guide you here in short.',
      'Salam! Video upload, club join ya support ticket ke bare mein poocho.\nMain yahin short mein guide kar dunga.',
      'السلام علیکم! ویڈیو اپلوڈ، کلب جوائن یا سپورٹ ٹکٹ کے بارے میں پوچھیں۔\nمیں یہیں مختصر رہنمائی کر دوں گا۔');
  }
  return pick(
    'I can guide you about video upload, joining the club, announcements and support tickets.\nPlease write your question in short, for example: how to upload a video?',
    'Main video upload, club join, announcements aur support ticket ke bare mein guide kar sakta hoon.\nApna sawal short likho, maslan: video upload kasa karon?',
    'میں ویڈیو اپلوڈ، کلب جوائن، اعلانات اور سپورٹ ٹکٹ کے بارے میں رہنمائی کر سکتا ہوں۔\nاپنا سوال مختصر لکھیں، مثلاً: ویڈیو اپلوڈ کیسے کروں؟');
}

// Kept for compatibility with older imports/tests.
const AI_FALLBACK = fallbackReply('');

function safeErrorCode(raw) {
  const code = String(raw || '').toLowerCase().replace(/[^a-z0-9_.-]/g, '').slice(0, 60);
  return code || 'unknown';
}

// Returns { reply, errorCode, model }. errorCode is null on a real AI reply,
// otherwise a safe code (no key, no message text) for Activity logging.
async function aiReplyDetailed(env, userText, settings = {}) {
  const text = String(userText || '').slice(0, 2000);
  const model = String(env.OPENAI_MODEL || 'gpt-4o-mini').trim() || 'gpt-4o-mini';
  if (isBlockedTopic(text)) return { reply: AI_REFUSAL, errorCode: null, model };
  if (!env.OPENAI_API_KEY) {
    return { reply: fallbackReply(text, settings), errorCode: 'ai_key_missing', model };
  }
  // GPT-5 / o-series chat models reject max_tokens (and fixed temperature);
  // they need max_completion_tokens. Sending the wrong field = HTTP 400 =
  // silent generic fallback, which is exactly the bug being fixed.
  const reasoning = /^(gpt-5|o[134])/.test(model);
  const body = {
    model,
    messages: [
      {
        role: 'system',
        content:
          'You are the auto-reply assistant for a Ludo Star club website live chat and support tickets. '
          + 'Always reply in the exact same language AND script the visitor used, whatever it is: Roman Urdu question gets a Roman Urdu (Latin script) reply, English gets English, Urdu script gets Urdu script, Arabic gets Arabic, Hindi gets Hindi, and so on for every language. Never switch language or script. '
          + 'Answer their actual question directly. Maximum 2 short lines. Never reply with a generic thank-you or "our team will reply shortly". '
          + 'Only answer about this website using these facts:\n' + WEBSITE_FACTS
          + (settings['site.club_code'] ? `\nThe current club code shown on the Home page is ${settings['site.club_code']}.` : '')
          + '\nNever discuss personal matters, internal/backend/code/hosting/storage details, '
          + 'passwords, tokens, keys or admin private data. If asked, politely refuse in their language and '
          + 'say the admin will reply. You are an auto reply, not the admin; never claim '
          + 'a video or ticket has been approved or resolved.',
      },
      { role: 'user', content: text },
    ],
  };
  if (reasoning) body.max_completion_tokens = 300;
  else { body.max_tokens = 160; body.temperature = 0.3; }
  try {
    const res = await fetch('https://api.openai.com/v1/chat/completions', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${env.OPENAI_API_KEY}`,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(8000),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      const code = safeErrorCode(data?.error?.code || data?.error?.type);
      return { reply: fallbackReply(text, settings), errorCode: `openai_${res.status}_${code}`, model };
    }
    const reply = data?.choices?.[0]?.message?.content?.trim();
    if (!reply) {
      return { reply: fallbackReply(text, settings), errorCode: 'openai_empty_reply', model };
    }
    // Enforce the 2-line live-chat rule server-side too.
    const twoLines = reply.split('\n').map((l) => l.trim()).filter(Boolean).slice(0, 2).join('\n');
    return { reply: twoLines.slice(0, 2000), errorCode: null, model };
  } catch (e) {
    const code = e && e.name === 'TimeoutError' ? 'openai_timeout' : 'openai_network';
    return { reply: fallbackReply(text, settings), errorCode: code, model };
  }
}

async function aiReply(env, userText, settings = {}) {
  return (await aiReplyDetailed(env, userText, settings)).reply;
}

// ---- index.js ----
// JDC website Worker: trusted backend (final B2 design).
// Pages frontend -> /api/* + /media/:id -> D1 + Backblaze B2 private bucket.
// Players have no login; the only login is the single admin, server-side.
// Visitors never receive pending-video or ticket data.

const NO_STORE = { 'cache-control': 'no-store' };
const MSG = {
  dailyUpload: "Today's upload limit has been reached. Please try again tomorrow.",
  ipUpload: "You have reached today's upload limit. Please try again tomorrow.",
  storageFull: 'Video storage is currently full. Please try again later.',
  wrongType: 'Only MP4, WebM or MOV videos are allowed.',
  uploadsClosed: 'Video uploads are currently closed.',
  ticketLimit: "Today's support limit has been reached. Please try again tomorrow.",
  supportClosed: 'Support is currently closed.',
  mediaBudget: 'Videos are temporarily unavailable. Please try again tomorrow.',
};

// ---------- settings ----------
async function loadSettings(env) {
  const { results } = await env.DB.prepare('SELECT key, value_json, is_public FROM site_settings').all();
  const map = {};
  for (const r of results) { try { map[r.key] = JSON.parse(r.value_json); } catch { map[r.key] = null; } }
  return map;
}
const menuOf = (s) => ({
  home: s['menu.home'] !== false,
  videos: s['menu.videos'] !== false,
  support: s['menu.support'] !== false,
});
function capsOf(s) {
  const caps = {};
  for (const [k, d] of Object.entries(CAP_DEFS)) {
    const v = Number(s[k]);
    caps[k] = Number.isFinite(v) && v > 0 ? Math.min(v, d.max) : d.def;
  }
  return caps;
}
async function setSetting(env, key, value, isPublic) {
  await env.DB.prepare(
    `INSERT INTO site_settings (key, value_json, is_public, updated_at) VALUES (?1, ?2, ?3, ?4)
     ON CONFLICT(key) DO UPDATE SET value_json = ?2, updated_at = ?4`,
  ).bind(key, JSON.stringify(value), isPublic ? 1 : 0, nowSec()).run();
}
async function bumpSettingsVersion(env, s) {
  await setSetting(env, 'settings_version', (Number(s['settings_version']) || 1) + 1, true);
}

// ---------- counters (atomic conditional reservations, design 8.4) ----------
async function reserveCounter(env, day, kind, scope, cap, amount = 1) {
  if (amount > cap) return false;
  const row = await env.DB.prepare(
    `INSERT INTO usage_counters (day, kind, scope, count) VALUES (?1, ?2, ?3, ?4)
     ON CONFLICT(day, kind, scope) DO UPDATE SET count = count + ?4 WHERE count + ?4 <= ?5
     RETURNING count`,
  ).bind(day, kind, scope, amount, cap).first();
  return !!row;
}
async function releaseCounter(env, day, kind, scope, amount = 1) {
  await env.DB.prepare(
    'UPDATE usage_counters SET count = MAX(0, count - ?4) WHERE day = ?1 AND kind = ?2 AND scope = ?3',
  ).bind(day, kind, scope, amount).run();
}
async function counterValue(env, day, kind, scope) {
  const row = await env.DB.prepare(
    'SELECT count FROM usage_counters WHERE day = ?1 AND kind = ?2 AND scope = ?3',
  ).bind(day, kind, scope).first();
  return row ? row.count : 0;
}

async function activity(env, action, targetType = null, targetId = null, before = null, after = null, detail = null) {
  await env.DB.prepare(
    `INSERT INTO admin_activity (id, action, target_type, target_id, before_status, after_status, detail_json, created_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)`,
  ).bind(uuid(), action, targetType, targetId, before, after, detail ? JSON.stringify(detail) : null, nowSec()).run();
}

// ---------- request helpers ----------
async function bodyJson(request) {
  try { return await request.json(); } catch { return {}; }
}
function clientIp(request) {
  return request.headers.get('cf-connecting-ip')
    || (request.headers.get('x-forwarded-for') || '').split(',')[0].trim()
    || 'unknown';
}
const ipScope = (env, request) => hmacHex(env.IP_HASH_SALT || '', clientIp(request));

async function verifyTurnstile(env, request, token, action) {
  // Local development only: TURNSTILE_DISABLED=1 must never be set in production
  // (test-gate checklist). With a secret configured, verification always runs.
  if (env.TURNSTILE_DISABLED === '1' && !env.TURNSTILE_SECRET) return { ok: true };
  if (!env.TURNSTILE_SECRET) return { ok: false, reason: 'Verification is not set up on this site yet. Please contact the admin.' };
  if (!token) return { ok: false, reason: 'Please complete the verification first, then upload again.' };
  const form = new FormData();
  form.append('secret', String(env.TURNSTILE_SECRET).trim());
  form.append('response', token);
  form.append('remoteip', clientIp(request));
  let data = {};
  try {
    const res = await fetch('https://challenges.cloudflare.com/turnstile/v0/siteverify', { method: 'POST', body: form });
    data = await res.json().catch(() => ({}));
  } catch { return { ok: false, reason: 'Verification service could not be reached. Please try again.' }; }
  if (data.success) return { ok: true }; // hostname/action differences do not reject a valid token
  const codes = (data['error-codes'] || []).join(',');
  try { await activity(env, 'turnstile_failed', 'route', action || '', null, null, `codes=${codes || 'none'} hostname=${data.hostname || ''}`); } catch { /* best effort */ }
  if (codes.includes('timeout-or-duplicate')) return { ok: false, reason: 'Verification expired. Please complete it again and upload.' };
  if (codes.includes('invalid-input-secret') || codes.includes('missing-input-secret')) return { ok: false, reason: 'Verification is not set up correctly on this site. Please contact the admin.' };
  if (codes.includes('invalid-input-response') || codes.includes('missing-input-response')) return { ok: false, reason: 'Verification was not accepted. Please refresh the page, complete verification, and upload again.' };
  return { ok: false, reason: `Verification failed (${codes || 'unknown'}). Please refresh the page and try again.` };
}

// Video verification once per page session: signed token kept only in
// frontend memory, so a page refresh asks for verification again.
async function makeUploadSession(env, request) {
  const exp = nowSec() + 2 * 3600;
  const payload = `${exp}.${await ipScope(env, request)}`;
  const sig = await hmacHex(env.SESSION_SECRET || env.TICKET_PEPPER || '', 'upload-session:' + payload);
  return `${payload}.${sig}`;
}
async function validUploadSession(env, request, token) {
  const parts = String(token || '').split('.');
  if (parts.length !== 3) return false;
  const [exp, scope, sig] = parts;
  if (Number(exp) < nowSec()) return false;
  if (scope !== await ipScope(env, request)) return false;
  const expected = await hmacHex(env.SESSION_SECRET || env.TICKET_PEPPER || '', `upload-session:${exp}.${scope}`);
  return timingSafeEqual(sig, expected);
}

// ---------- opportunistic orphan cleanup (bounded, no schedule) ----------
async function cleanupExpiredUploads(env, limit = 5) {
  const cfg = b2Config(env);
  const { results } = await env.DB.prepare(
    "SELECT * FROM videos WHERE status = 'uploading' AND upload_expires_at < ?1 LIMIT ?2",
  ).bind(nowSec(), limit).all();
  let removed = 0;
  for (const v of results) {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes",
    ).bind(v.id).first();
    if (!del) continue;
    await env.DB.prepare(
      'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
    ).bind(del.size_bytes).run();
    if (v.incomplete_key) { try { await b2Delete(cfg, v.incomplete_key); } catch { /* lifecycle backstop */ } }
    await releaseUploadCounters(env, v);
    removed++;
  }
  return removed;
}

// ---------- public ----------
async function publicMenu(env) {
  const s = await loadSettings(env);
  return json({ menu: menuOf(s), settings_version: Number(s['settings_version']) || 1 }, 200, NO_STORE);
}

async function publicBootstrap(env, request) {
  const s = await loadSettings(env);
  const menu = menuOf(s);
  const now = nowSec();
  const { results: anns } = await env.DB.prepare(
    `SELECT id, title, body FROM announcements
     WHERE is_active = 1 AND (starts_at IS NULL OR starts_at <= ?1) AND (ends_at IS NULL OR ends_at >= ?1)
     ORDER BY sort_order ASC, created_at DESC LIMIT 20`,
  ).bind(now).all();
  let spotlightVideo = null;
  if (menu.videos && s['spotlight.video_id']) {
    const v = await env.DB.prepare(
      "SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE id = ?1 AND status = 'approved'",
    ).bind(s['spotlight.video_id']).first();
    if (v) spotlightVideo = { ...v, url: `/media/${v.id}` };
  }
  const payload = {
    site: {
      title: s['site.title'] || '410 JUTTDONTCARE',
      tagline: s['site.tagline'] || 'Official Ludo Star Club',
      club_code: s['site.club_code'] || '',
    },
    social: {
      facebook: s['social.facebook'] || '',
      instagram: s['social.instagram'] || '',
      snapchat: s['social.snapchat'] || '',
    },
    announcements: anns,
    spotlight: menu.home ? {
      name: s['spotlight.name'] || '',
      description: s['spotlight.description'] || '',
      image_url: s['spotlight.file_key'] ? '' : (s['spotlight.image_url'] || ''),
      media: s['spotlight.file_key']
        ? { kind: s['spotlight.file_kind'] || 'image', url: '/spotlight-media' } : null,
      video: s['spotlight.file_key'] ? null : spotlightVideo,
    } : { name: '', description: '', image_url: '', media: null, video: null },
    support_categories: Array.isArray(s['support.categories']) ? s['support.categories'] : [],
    turnstile_site_key: env.TURNSTILE_SITE_KEY || '',
    app_version: '2026-12-25-verify-v4',
    upload_limits: { max_video_mb: capsOf(s)['caps.max_video_mb'] },
  };
  const etag = '"' + (await sha256Hex(JSON.stringify(payload))).slice(0, 32) + '"';
  if (request.headers.get('if-none-match') === etag) {
    return new Response(null, { status: 304, headers: { etag, 'cache-control': 'public, max-age=60' } });
  }
  return json(payload, 200, { 'cache-control': 'public, max-age=60', etag });
}

async function publicVideos(env, url) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, 'videos_closed', MSG.uploadsClosed);
  const date = url.searchParams.get('date');
  let cursor = null;
  try { cursor = url.searchParams.get('cursor') ? JSON.parse(atob(url.searchParams.get('cursor'))) : null; } catch { /* ignore */ }
  let sql = `SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE status = 'approved'`;
  const binds = [];
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) { sql += ' AND video_date = ?'; binds.push(date); }
  if (cursor) {
    sql += ' AND (video_date < ? OR (video_date = ? AND created_at < ?) OR (video_date = ? AND created_at = ? AND id < ?))';
    binds.push(cursor.d, cursor.d, cursor.c, cursor.d, cursor.c, cursor.i);
  }
  sql += ' ORDER BY video_date DESC, created_at DESC, id DESC LIMIT 21';
  const { results } = await env.DB.prepare(sql).bind(...binds).all();
  const page = results.slice(0, 20).map((v) => ({ ...v, url: `/media/${v.id}` }));
  const last = results[19];
  const nextCursor = results.length > 20 && last
    ? btoa(JSON.stringify({ d: last.video_date, c: last.created_at, i: last.id })) : null;
  return json({ videos: page, next_cursor: nextCursor }, 200, { 'cache-control': 'public, max-age=60' });
}

async function publicVideo(env, id) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, 'videos_closed', MSG.uploadsClosed);
  const v = await env.DB.prepare(
    "SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE id = ?1 AND status = 'approved'",
  ).bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  return json({ video: { ...v, url: `/media/${v.id}` } }, 200, { 'cache-control': 'public, max-age=60' });
}

// ---------- uploads (no login) ----------
const completeTokenHash = (env, token) => hmacHex(env.COMPLETE_TOKEN_PEPPER || env.TICKET_PEPPER || '', token);

async function uploadStart(env, request) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, 'videos_closed', MSG.uploadsClosed);
  const body = await bodyJson(request);
  const sessionOk = await validUploadSession(env, request, body.upload_session_token);
  if (!sessionOk) {
    const vfy = await verifyTurnstile(env, request, body.turnstile_token, 'upload');
    if (!vfy.ok) return err(403, 'turnstile_failed', vfy.reason);
  }
  const caps = capsOf(s);
  const title = cleanStr(body.title, 80);
  const ludoUsername = cleanStr(body.ludo_username, 32) || null;
  const videoDate = cleanStr(body.video_date, 10);
  const contentType = cleanStr(body.content_type, 60);
  const size = Number(body.size_bytes);
  if (!title) return err(400, 'invalid_title', 'Please enter a video title.');
  if (!validVideoDate(videoDate)) return err(400, 'invalid_date', 'Please choose a valid video date.');
  if (!VIDEO_TYPES[contentType]) return err(415, 'wrong_type', MSG.wrongType);
  if (!Number.isInteger(size) || size <= 0) return err(400, 'invalid_size', 'Invalid video file.');
  if (size > caps['caps.max_video_mb'] * MB) {
    return err(413, 'too_large', `This video is too large. Maximum size is ${caps['caps.max_video_mb']} MB.`);
  }
  try { await cleanupExpiredUploads(env, 5); } catch { /* bounded best effort */ }

  const day = utcDay();
  const scope = await ipScope(env, request);
  // 1) storage reservation (atomic)
  const reserved = await env.DB.prepare(
    `UPDATE storage_totals SET pending_reserved_bytes = pending_reserved_bytes + ?1
     WHERE id = 1 AND pending_reserved_bytes + ?1 <= ?2 RETURNING pending_reserved_bytes`,
  ).bind(size, caps['caps.pending_cap_mb'] * MB).first();
  if (!reserved) return err(503, 'storage_full', MSG.storageFull);
  const rollbackStorage = () => env.DB.prepare(
    'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
  ).bind(size).run();
  // 2) daily global, 3) per-IP (atomic, compensating on failure)
  if (!(await reserveCounter(env, day, 'uploads_started', 'global', caps['caps.uploads_per_day']))) {
    await rollbackStorage();
    return err(503, 'daily_limit', MSG.dailyUpload);
  }
  if (!(await reserveCounter(env, day, 'uploads_started', scope, caps['caps.uploads_per_ip_day']))) {
    await releaseCounter(env, day, 'uploads_started', 'global');
    await rollbackStorage();
    return err(503, 'ip_limit', MSG.ipUpload);
  }
  // 4) uploading row
  const id = uuid();
  const ext = VIDEO_TYPES[contentType];
  const incompleteKey = `incomplete/${id}.${ext}`;
  const completeToken = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(24))))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  try {
    const tokenHash = await completeTokenHash(env, completeToken);
    try {
      await env.DB.prepare(
        `INSERT INTO videos (id, status, title, ludo_username, video_date, content_type, size_bytes,
           incomplete_key, complete_token_hash, upload_expires_at, created_at, updated_at, upload_day, upload_scope)
         VALUES (?1, 'uploading', ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?10, ?11, ?12)`,
      ).bind(id, title, ludoUsername, videoDate, contentType, size, incompleteKey,
        tokenHash, nowSec() + 3600, nowSec(), day, scope).run();
    } catch (e) {
      // Older live D1 may not have upload_day/upload_scope yet: retry without
      // them so upload still works; limit release then uses created_at day.
      if (!/upload_day|upload_scope|no such column/i.test(String(e && e.message))) throw e;
      await env.DB.prepare(
        `INSERT INTO videos (id, status, title, ludo_username, video_date, content_type, size_bytes,
           incomplete_key, complete_token_hash, upload_expires_at, created_at, updated_at)
         VALUES (?1, 'uploading', ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?10)`,
      ).bind(id, title, ludoUsername, videoDate, contentType, size, incompleteKey,
        tokenHash, nowSec() + 3600, nowSec()).run();
    }
  } catch (e) {
    await releaseCounter(env, day, 'uploads_started', scope);
    await releaseCounter(env, day, 'uploads_started', 'global');
    await rollbackStorage();
    throw e;
  }
  const uploadUrl = await presign(b2Config(env), 'PUT', incompleteKey, 600, {
    'content-type': contentType, 'content-length': String(size),
  });
  try { await activity(env, 'upload_started', 'video', id); } catch { /* best effort */ }
  return json({ video_id: id, upload_url: uploadUrl, complete_token: completeToken, upload_session_token: await makeUploadSession(env, request), expires_in: 600 }, 201, NO_STORE);
}

async function loadUpload(env, id, token) {
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return null;
  if (!token || !timingSafeEqual(await completeTokenHash(env, token), v.complete_token_hash || '')) return null;
  return v;
}

// Failed/cancelled uploads must not count toward daily limits.
async function releaseUploadCounters(env, v) {
  if (!v) return;
  const day = v.upload_day || (v.created_at ? new Date(v.created_at * 1000).toISOString().slice(0, 10) : null);
  if (!day) return;
  await releaseCounter(env, day, 'uploads_started', 'global');
  if (v.upload_scope) await releaseCounter(env, day, 'uploads_started', v.upload_scope);
}

async function uploadComplete(env, request, id) {
  try { return await uploadCompleteInner(env, request, id); }
  catch (e) {
    if (e && (e.status || e.code)) {
      const cfg = b2Config(env);
      const detail = `B2 status=${e.status || 'none'} code=${e.code || 'none'} message=${String(e.b2Message || e.message || '').slice(0, 200)} endpoint=${cfg.endpoint || 'missing'} bucket=${cfg.bucket || 'missing'} region=${cfg.region || 'missing'}`;
      try { await activity(env, 'upload_storage_failed', 'video', id, null, null, detail); } catch { /* best effort */ }
      return err(502, 'storage_failed', `Upload failed at the storage step (storage error ${[e.status, e.code].filter(Boolean).join(' ') || e.message}). Please try again.`);
    }
    throw e;
  }
}
async function uploadCompleteInner(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, 'not_found', 'Upload not found.');
  if (v.status !== 'uploading') return json({ video_id: id, status: v.status }, 200, NO_STORE); // idempotent
  const cfg = b2Config(env);
  const fail = async (message) => {
    try { await b2Delete(cfg, v.incomplete_key); } catch { /* lifecycle backstop */ }
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes",
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
      ).bind(del.size_bytes).run();
      await releaseUploadCounters(env, v);
    }
    return err(400, 'verification_failed', message);
  };
  // Verify via GET range (no HEAD): total size from Content-Range,
  // type from Content-Type, magic bytes from first 16 bytes.
  let rangeRes;
  try { rangeRes = await b2GetRange(cfg, v.incomplete_key, 0, 15); }
  catch (e) { if (e && e.status === 404) return fail('Upload was not received. Please try again.'); throw e; }
  const total = Number((/\/(\d+)$/.exec(rangeRes.headers.get('content-range') || '') || [])[1] || 0);
  if (total && total !== v.size_bytes) return fail('Uploaded file size does not match. Please try again.');
  const gotType = (rangeRes.headers.get('content-type') || '').split(';')[0].trim();
  if (gotType && gotType !== v.content_type) return fail(MSG.wrongType);
  const first16 = new Uint8Array(await rangeRes.arrayBuffer());
  if (!magicOk(v.content_type, first16)) return fail(MSG.wrongType);
  const headEtag = (rangeRes.headers.get('etag') || '').replace(/"/g, '');

  const ext = VIDEO_TYPES[v.content_type];
  const pendingKey = `pending/${id}.${ext}`;
  const copied = await b2Copy(cfg, v.incomplete_key, pendingKey);
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'pending', pending_key = ?2, pending_etag = ?3, updated_at = ?4
     WHERE id = ?1 AND status = 'uploading' RETURNING id`,
  ).bind(id, pendingKey, (copied && copied.etag) || headEtag || null, nowSec()).first();
  try { await b2Delete(cfg, v.incomplete_key); } catch { /* lifecycle backstop */ }
  return json({ video_id: id, status: claimed ? 'pending' : 'pending' }, 200, NO_STORE);
}


// Worker-through upload: browser PUTs the file to the Worker (same origin,
// no B2 CORS), Worker streams it to private B2. Caps/type/size were already
// reserved at start; complete still verifies size/type/magic bytes.
async function uploadFile(env, request, id) {
  const token = request.headers.get('x-complete-token') || '';
  const v = await loadUpload(env, id, token);
  if (!v || v.status !== 'uploading') return err(404, 'not_found', 'Upload not found.');
  const length = Number(request.headers.get('content-length') || 0);
  if (length !== v.size_bytes) {
    return err(400, 'size_mismatch', 'Uploaded file size does not match. Please try again.');
  }
  if (!request.body) return err(400, 'empty_upload', 'Upload was not received. Please try again.');
  try {
    // Buffer first: exact byte length for signing, no stream/duplex quirks.
    const bytes = new Uint8Array(await request.arrayBuffer());
    if (bytes.length !== v.size_bytes) {
      return err(400, 'size_mismatch', 'Uploaded file size does not match. Please try again.');
    }
    await b2PutStream(b2Config(env), v.incomplete_key, bytes, v.content_type, v.size_bytes);
  } catch (e) {
    const cfg = b2Config(env);
    const status = (e && e.status) || '';
    const code = (e && e.code) || '';
    const message = String((e && (e.b2Message || e.message)) || 'unknown storage error')
      .replace(/(password|token|secret|key)\s*[:=]\s*\S+/gi, '$1=[redacted]').slice(0, 200);
    const detail = `B2 status=${status || 'none'} code=${code || 'none'} message=${message} endpoint=${cfg.endpoint || 'missing'} bucket=${cfg.bucket || 'missing'} region=${cfg.region || 'missing'}`;
    try { await activity(env, 'upload_storage_failed', 'video', id, null, null, detail); } catch { /* log best effort */ }
    const exact = [status, code].filter(Boolean).join(' ') || message;
    return err(502, 'storage_failed',
      `Upload failed at the storage step (storage error ${exact}). Please try again. Large videos may need Wi-Fi.`);
  }
  return json({ video_id: id, status: 'uploaded' }, 200, NO_STORE);
}


async function uploadFailReport(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, 'not_found', 'Upload not found.');
  const detail = cleanStr(body.error, 120) || 'Failed to fetch';
  try { await activity(env, 'upload_client_failed', 'video', id, null, null, detail); } catch { /* best effort */ }
  if (v.status === 'uploading') {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes",
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
      ).bind(del.size_bytes).run();
      await releaseUploadCounters(env, v);
      try { await b2Delete(b2Config(env), v.incomplete_key); } catch { /* lifecycle backstop */ }
    }
  }
  return json({ ok: true }, 200, NO_STORE);
}

async function uploadCancel(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, 'not_found', 'Upload not found.');
  if (v.status === 'uploading') {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes",
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
      ).bind(del.size_bytes).run();
      try { await b2Delete(b2Config(env), v.incomplete_key); } catch { /* lifecycle backstop */ }
      await releaseUploadCounters(env, v);
    }
  }
  // Already completed/reviewed uploads cannot be cancelled; report real status.
  return json({ video_id: id, status: v.status === 'uploading' ? 'cancelled' : v.status }, 200, NO_STORE);
}

async function uploadRefreshUrl(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v || v.status !== 'uploading') return err(404, 'not_found', 'Upload not found.');
  if (v.refresh_count >= 3) return err(429, 'refresh_limit', 'Upload failed. Please check your connection and try again. Large videos may need Wi-Fi.');
  await env.DB.prepare(
    'UPDATE videos SET refresh_count = refresh_count + 1, upload_expires_at = ?2 WHERE id = ?1',
  ).bind(id, nowSec() + 3600).run();
  const uploadUrl = await presign(b2Config(env), 'PUT', v.incomplete_key, 600, {
    'content-type': v.content_type, 'content-length': String(v.size_bytes),
  });
  return json({ video_id: id, upload_url: uploadUrl, expires_in: 600 }, 200, NO_STORE);
}

// ---------- tickets ----------

// ---------- support alert classification (important / personal / abuse) ----------
// AI still replies normally. This only flags the ticket for Enigma/Umair:
// Admin Activity gets a support_alert row, and if a notify secret is set on
// the Worker the same alert is pushed out (no ticket code, no secrets).
const ALERT_RULES = [
  ['abuse', /\b(fuck|fucking|bitch|bastard|asshole|shit|idiot|stupid|bewaqoof|pagal|gandu|harami|kutta|kamina|lanat|bakwas band|chup kar)\b/i],
  ['personal', /\b(password|passwd|token|api[\s-]?key|secret|credential|phone number|mobile number|whatsapp number|address|ghar ka pata|personal|private baat|salary|income|paisay|paisa|bank|account number|otp|verification code)\b/i],
  ['important', /\b(urgent|emergency|important|zaroori|jaldi|hack|hacked|ban|banned|account lost|account gaya|fraud|scam|dhoka|payment|police|legal|threat|dhamki|complain|complaint|shikayat|serious|bara masla|big problem)\b/i],
];
function classifySupportAlert(text, category = '') {
  const t = String(text || '');
  const reasons = ALERT_RULES.filter(([, re]) => re.test(t)).map(([r]) => r);
  if (category === 'Report a problem' && !reasons.includes('important')) reasons.push('important');
  return reasons;
}
async function maybeSupportAlert(env, { ticketId, source, category, name, text }) {
  const reasons = classifySupportAlert(text, category);
  if (!reasons.length) return reasons;
  const detail = {
    alert: true, reasons, source, category: category || null,
    name: String(name || '').slice(0, 60),
    preview: String(text || '').replace(/\s+/g, ' ').slice(0, 160),
  };
  try { await activity(env, 'support_alert', 'ticket', ticketId, null, reasons.join(','), detail); } catch { /* best effort */ }
  // External push to Enigma, only if the secret is configured on the Worker.
  // SUPPORT_ALERT_NTFY_TOPIC: ntfy topic Enigma watches (secret, never in code).
  // SUPPORT_ALERT_WEBHOOK_URL: optional generic webhook (secret URL).
  const payload = { type: 'jdc-support-alert', ...detail, ticket_id: ticketId };
  try {
    if (env.SUPPORT_ALERT_NTFY_TOPIC) {
      await fetch('https://ntfy.adminforge.de/' + encodeURIComponent(String(env.SUPPORT_ALERT_NTFY_TOPIC).trim()), {
        method: 'POST',
        headers: { 'content-type': 'application/json', Title: 'JDC Support Alert: ' + reasons.join(', '), Priority: 'high', Tags: 'warning' },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(3000),
      });
    }
    if (env.SUPPORT_ALERT_WEBHOOK_URL) {
      await fetch(String(env.SUPPORT_ALERT_WEBHOOK_URL).trim(), {
        method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload), signal: AbortSignal.timeout(3000),
      });
    }
  } catch {
    try { await activity(env, 'support_alert_failed', 'ticket', ticketId, null, reasons.join(','), { alert: true, reasons }); } catch { /* best effort */ }
  }
  return reasons;
}


async function addAiReply(env, ticketId, userText, settings) {
  try {
    const count = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1 AND sender = 'ai'",
    ).bind(ticketId).first();
    const total = await env.DB.prepare(
      'SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1',
    ).bind(ticketId).first();
    if (count.c >= 10 || total.c >= 20) return;
    const { reply, errorCode, model } = await aiReplyDetailed(env, userText, settings);
    if (errorCode) {
      // Safe code only: no key, no visitor message. Lets admin see why AI fell back.
      try { await activity(env, 'ai_reply_failed', 'ticket', ticketId, null, errorCode, { code: errorCode, model }); } catch { /* best effort */ }
    }
    await env.DB.prepare(
      "INSERT INTO ticket_replies (id, ticket_id, sender, body, created_at, updated_at) VALUES (?1, ?2, 'ai', ?3, ?4, ?4)",
    ).bind(uuid(), ticketId, reply, nowSec()).run();
    await env.DB.prepare('UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1').bind(ticketId, nowSec()).run();
  } catch { /* ticket stays; admin reply still possible */ }
}

async function createTicket(env, request, source) {
  const s = await loadSettings(env);
  if (!menuOf(s).support) return err(403, 'support_closed', MSG.supportClosed);
  const body = await bodyJson(request);
  const caps = capsOf(s);
  const name = cleanStr(body.name, 60);
  const question = cleanStr(source === 'portal' ? body.message : body.question, 2000);
  const ludoStarId = source === 'portal' ? null : (cleanStr(body.ludo_star_id, 60) || null);
  let category = null;
  if (source === 'support') {
    category = cleanStr(body.category, 60);
    const allowed = Array.isArray(s['support.categories']) ? s['support.categories'] : [];
    if (!allowed.includes(category)) return err(400, 'invalid_category', 'Please choose a valid category.');
  }
  if (!name) return err(400, 'invalid_name', 'Please enter your name.');
  if (!question) return err(400, 'invalid_question', source === 'portal' ? 'Please enter your message.' : 'Please enter your question.');

  const day = utcDay();
  const scope = await ipScope(env, request);
  if (!(await reserveCounter(env, day, 'tickets_created', 'global', caps['caps.tickets_per_day']))) {
    return err(503, 'ticket_limit', MSG.ticketLimit);
  }
  if (!(await reserveCounter(env, day, 'tickets_created', scope, caps['caps.tickets_per_ip_day']))) {
    await releaseCounter(env, day, 'tickets_created', 'global');
    return err(503, 'ticket_limit', MSG.ticketLimit);
  }
  const code = makeTicketCode();
  const id = uuid();
  try {
    await env.DB.prepare(
      `INSERT INTO support_tickets (id, code_hash, source, name, ludo_star_id, category, question, status, created_at, updated_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 'open', ?8, ?8)`,
    ).bind(id, await hmacHex(env.TICKET_PEPPER || '', code), source, name, ludoStarId, category, question, nowSec()).run();
  } catch (e) {
    await releaseCounter(env, day, 'tickets_created', scope);
    await releaseCounter(env, day, 'tickets_created', 'global');
    throw e;
  }
  await addAiReply(env, id, question, s);
  await maybeSupportAlert(env, { ticketId: id, source, category, name, text: question });
  return json({ ticket_code: code, status: 'open' }, 201, NO_STORE);
}

async function ticketStatus(env, request, url) {
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const hourWindow = `${utcDay()}:${Math.floor(nowSec() / 3600)}`;
  const scope = await ipScope(env, request);
  if (!(await reserveCounter(env, hourWindow, 'ticket_status_checks', scope, caps['caps.ticket_status_per_ip_hour']))) {
    return err(429, 'rate_limited', 'Too many checks. Please try again later.');
  }
  const code = normalizeTicketCode(url.searchParams.get('code') || '');
  if (!code) return err(404, 'not_found', 'Ticket not found.');
  const t = await env.DB.prepare(
    'SELECT id, status, created_at, updated_at FROM support_tickets WHERE code_hash = ?1',
  ).bind(await hmacHex(env.TICKET_PEPPER || '', code)).first();
  if (!t) return err(404, 'not_found', 'Ticket not found.');
  const { results: replies } = await env.DB.prepare(
    'SELECT sender, body, created_at, updated_at FROM ticket_replies WHERE ticket_id = ?1 ORDER BY created_at ASC',
  ).bind(t.id).all();
  return json({ status: t.status, created_at: t.created_at, updated_at: t.updated_at, replies }, 200, NO_STORE);
}

async function ticketFollowUp(env, request) {
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const body = await bodyJson(request);
  const hourWindow = `${utcDay()}:${Math.floor(nowSec() / 3600)}`;
  const scope = await ipScope(env, request);
  if (!(await reserveCounter(env, hourWindow, 'ticket_follow_ups', scope, caps['caps.ticket_status_per_ip_hour']))) {
    return err(429, 'rate_limited', 'Too many messages. Please try again later.');
  }
  const code = normalizeTicketCode(body.code || '');
  const message = cleanStr(body.message, 2000);
  if (!code) return err(404, 'not_found', 'Ticket not found.');
  if (!message) return err(400, 'invalid_message', 'Please write your message.');
  const t = await env.DB.prepare(
    'SELECT id, status, source, category, name FROM support_tickets WHERE code_hash = ?1',
  ).bind(await hmacHex(env.TICKET_PEPPER || '', code)).first();
  if (!t) return err(404, 'not_found', 'Ticket not found.');
  const count = await env.DB.prepare(
    'SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1',
  ).bind(t.id).first();
  if (count.c >= 20) return err(429, 'reply_limit', 'This ticket already has the maximum number of messages.');
  await env.DB.prepare(
    "INSERT INTO ticket_replies (id, ticket_id, sender, body, created_at, updated_at) VALUES (?1, ?2, 'player', ?3, ?4, ?4)",
  ).bind(uuid(), t.id, message, nowSec()).run();
  // A player follow-up reopens a done ticket so admin sees it again.
  await env.DB.prepare(
    "UPDATE support_tickets SET status = 'open', closed_at = NULL, updated_at = ?2 WHERE id = ?1",
  ).bind(t.id, nowSec()).run();
  await addAiReply(env, t.id, message, s);
  await maybeSupportAlert(env, { ticketId: t.id, source: t.source, category: t.category, name: t.name, text: message });
  return json({ ok: true, status: 'open' }, 201, NO_STORE);
}

// ---------- admin auth ----------
async function adminLogin(env, request) {
  const body = await bodyJson(request);
  // No Turnstile on admin login (Umair rule: verification only on video upload).
  // Protection stays: password check + failed-attempt rate limit below.
  const windowKey = `${utcDay()}:${Math.floor(nowSec() / 900)}`;
  const scope = await ipScope(env, request);
  const failures = await counterValue(env, windowKey, 'login_failures', scope);
  const globalFailures = await counterValue(env, windowKey, 'login_failures', 'global');
  if (failures >= 5 || globalFailures >= 50) {
    return err(429, 'rate_limited', 'Too many failed attempts. Please try again later.');
  }
  const ok = typeof body.password === 'string' && (await verifyPassword(env, body.password));
  if (!ok) {
    await reserveCounter(env, windowKey, 'login_failures', scope, 1000000);
    await reserveCounter(env, windowKey, 'login_failures', 'global', 1000000);
    if (failures === 0) await activity(env, 'login_failed');
    return err(401, 'invalid_password', 'Incorrect password.');
  }
  const s = await loadSettings(env);
  const version = Number(s['admin.session_version']) || 1;
  const token = await makeSession(env, version);
  const csrf = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(24))))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  await activity(env, 'login_success');
  const res = json({ ok: true }, 200, NO_STORE);
  res.headers.append('set-cookie', sessionCookie(token));
  res.headers.append('set-cookie', csrfCookie(csrf));
  return res;
}

async function requireAdmin(env, request, mutation) {
  const s = await loadSettings(env);
  const cookies = parseCookies(request);
  const session = await readSession(env, cookies.jdc_session, Number(s['admin.session_version']) || 1);
  if (!session) return { error: err(401, 'unauthorized', 'Please log in.') };
  if (mutation) {
    const origin = request.headers.get('origin');
    if (origin) {
      let originHost = null;
      try { originHost = new URL(origin).host; } catch { /* reject below */ }
      if (originHost !== new URL(request.url).host) return { error: err(403, 'bad_origin', 'Request rejected.') };
    }
    const csrfHeader = request.headers.get('x-csrf-token') || '';
    if (!cookies.jdc_csrf || !timingSafeEqual(csrfHeader, cookies.jdc_csrf)) {
      return { error: err(403, 'csrf_failed', 'Request rejected. Please refresh and try again.') };
    }
  }
  return { settings: s };
}

// ---------- admin: videos ----------
async function adminVideos(env, url) {
  const status = url.searchParams.get('status') || 'pending';
  if (!['pending', 'approved', 'rejected', 'uploading'].includes(status)) {
    return err(400, 'invalid_status', 'Invalid status.');
  }
  if (status === 'pending') { try { await cleanupExpiredUploads(env, 5); } catch { /* best effort */ } }
  const { results } = await env.DB.prepare(
    `SELECT id, status, title, ludo_username, video_date, content_type, size_bytes, reject_reason, created_at, reviewed_at
     FROM videos WHERE status = ?1 ORDER BY created_at DESC LIMIT 20`,
  ).bind(status).all();
  return json({ videos: results }, 200, NO_STORE);
}

async function adminPreview(env, id) {
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  const key = v.status === 'approved' ? v.approved_key : v.pending_key;
  if (!key) return err(404, 'not_found', 'Video file not found.');
  const url = await presign(b2Config(env), 'GET', key, 300);
  return new Response(null, { status: 302, headers: { location: url, ...NO_STORE } });
}

async function adminApprove(env, id) {
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  if (v.status === 'approved') return json({ video_id: id, status: 'approved' }, 200, NO_STORE); // idempotent
  if (v.status !== 'pending') return err(409, 'not_pending', 'This video is not pending.');
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const claimed = await env.DB.prepare(
    "UPDATE videos SET status = 'approving', updated_at = ?2 WHERE id = ?1 AND status = 'pending' RETURNING id",
  ).bind(id, nowSec()).first();
  if (!claimed) return err(409, 'already_reviewed', 'This video was already reviewed.');
  const moved = await env.DB.prepare(
    `UPDATE storage_totals
     SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1), approved_bytes = approved_bytes + ?1
     WHERE id = 1 AND approved_bytes + ?1 <= ?2 RETURNING approved_bytes`,
  ).bind(v.size_bytes, caps['caps.approved_cap_mb'] * MB).first();
  if (!moved) {
    await env.DB.prepare("UPDATE videos SET status = 'pending', updated_at = ?2 WHERE id = ?1 AND status = 'approving'")
      .bind(id, nowSec()).run();
    return err(503, 'approved_storage_full', 'Approved video storage is full. Delete some approved videos first.');
  }
  const cfg = b2Config(env);
  const ext = VIDEO_TYPES[v.content_type];
  const approvedKey = `approved/${id}.${ext}`;
  try {
    await b2Copy(cfg, v.pending_key, approvedKey);
    const head = await b2Head(cfg, approvedKey);
    await env.DB.prepare(
      `UPDATE videos SET status = 'approved', approved_key = ?2, approved_etag = ?3,
         size_bytes = ?4, reviewed_at = ?5, updated_at = ?5 WHERE id = ?1 AND status = 'approving'`,
    ).bind(id, approvedKey, head ? head.etag : v.pending_etag, head ? head.size : v.size_bytes, nowSec()).run();
  } catch (e) {
    await env.DB.prepare(
      `UPDATE storage_totals SET pending_reserved_bytes = pending_reserved_bytes + ?1,
         approved_bytes = MAX(0, approved_bytes - ?1) WHERE id = 1`,
    ).bind(v.size_bytes).run();
    await env.DB.prepare("UPDATE videos SET status = 'pending', updated_at = ?2 WHERE id = ?1 AND status = 'approving'")
      .bind(id, nowSec()).run();
    throw e;
  }
  try { await b2Delete(cfg, v.pending_key); } catch { /* lifecycle backstop */ }
  await activity(env, 'video_approved', 'video', id, 'pending', 'approved');
  return json({ video_id: id, status: 'approved' }, 200, NO_STORE);
}

async function adminReject(env, request, id) {
  const body = await bodyJson(request);
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  if (v.status === 'rejected') return json({ video_id: id, status: 'rejected' }, 200, NO_STORE);
  if (v.status !== 'pending') return err(409, 'not_pending', 'This video is not pending.');
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'rejected', reject_reason = ?2, reviewed_at = ?3, updated_at = ?3
     WHERE id = ?1 AND status = 'pending' RETURNING size_bytes`,
  ).bind(id, cleanStr(body.reason, 300) || null, nowSec()).first();
  if (!claimed) return err(409, 'already_reviewed', 'This video was already reviewed.');
  await env.DB.prepare(
    'UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1',
  ).bind(claimed.size_bytes).run();
  if (v.pending_key) { try { await b2Delete(b2Config(env), v.pending_key); } catch { /* lifecycle backstop */ } }
  await activity(env, 'video_rejected', 'video', id, 'pending', 'rejected');
  return json({ video_id: id, status: 'rejected' }, 200, NO_STORE);
}

async function adminDeleteVideo(env, id) {
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  if (v.status === 'deleted') return json({ video_id: id, status: 'deleted' }, 200, NO_STORE);
  if (v.status !== 'approved') return err(409, 'not_approved', 'Only approved videos can be deleted this way. Reject pending videos instead.');
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'deleted', reviewed_at = ?2, updated_at = ?2
     WHERE id = ?1 AND status = 'approved' RETURNING size_bytes`,
  ).bind(id, nowSec()).first();
  if (!claimed) return err(409, 'already_reviewed', 'This video was already reviewed.');
  await env.DB.prepare(
    'UPDATE storage_totals SET approved_bytes = MAX(0, approved_bytes - ?1) WHERE id = 1',
  ).bind(claimed.size_bytes).run();
  if (v.approved_key) { try { await b2Delete(b2Config(env), v.approved_key); } catch { /* lifecycle backstop */ } }
  await purgeMediaCache(v);
  await activity(env, 'video_deleted', 'video', id, 'approved', 'deleted');
  return json({ video_id: id, status: 'deleted' }, 200, NO_STORE);
}

async function adminEditVideo(env, request, id) {
  const body = await bodyJson(request);
  const v = await env.DB.prepare('SELECT * FROM videos WHERE id = ?1').bind(id).first();
  if (!v) return err(404, 'not_found', 'Video not found.');
  const title = body.title !== undefined ? cleanStr(body.title, 80) : v.title;
  const videoDate = body.video_date !== undefined ? cleanStr(body.video_date, 10) : v.video_date;
  if (!title) return err(400, 'invalid_title', 'Please enter a video title.');
  if (!validVideoDate(videoDate)) return err(400, 'invalid_date', 'Please choose a valid video date.');
  await env.DB.prepare('UPDATE videos SET title = ?2, video_date = ?3, updated_at = ?4 WHERE id = ?1')
    .bind(id, title, videoDate, nowSec()).run();
  await activity(env, 'video_edited', 'video', id, v.video_date, videoDate);
  return json({ video_id: id, title, video_date: videoDate }, 200, NO_STORE);
}

// ---------- admin: tickets / menu / settings / announcements / spotlight ----------
async function adminTickets(env, url) {
  const status = url.searchParams.get('status');
  const source = url.searchParams.get('source');
  const category = url.searchParams.get('category');
  let sql = `SELECT id, source, name, ludo_star_id, category, question, status, created_at, updated_at
             FROM support_tickets WHERE 1 = 1`;
  const binds = [];
  if (status === 'open' || status === 'done') { sql += ' AND status = ?'; binds.push(status); }
  if (source === 'support' || source === 'portal') { sql += ' AND source = ?'; binds.push(source); }
  if (category) { sql += ' AND category = ?'; binds.push(category); }
  sql += ' ORDER BY created_at DESC LIMIT 20';
  const { results } = await env.DB.prepare(sql).bind(...binds).all();
  for (const t of results) {
    const { results: replies } = await env.DB.prepare(
      'SELECT id, sender, body, created_at, updated_at FROM ticket_replies WHERE ticket_id = ?1 ORDER BY created_at ASC',
    ).bind(t.id).all();
    t.replies = replies;
    const alertRow = await env.DB.prepare(
      "SELECT after_status FROM admin_activity WHERE action = 'support_alert' AND target_id = ?1 ORDER BY created_at DESC LIMIT 1",
    ).bind(t.id).first();
    t.alert = !!alertRow;
    t.alert_reasons = alertRow ? String(alertRow.after_status || '').split(',').filter(Boolean) : [];
  }
  return json({ tickets: results }, 200, NO_STORE);
}

async function adminTicketPatch(env, request, id) {
  const body = await bodyJson(request);
  if (!['open', 'done'].includes(body.status)) return err(400, 'invalid_status', 'Invalid status.');
  const t = await env.DB.prepare('SELECT status FROM support_tickets WHERE id = ?1').bind(id).first();
  if (!t) return err(404, 'not_found', 'Ticket not found.');
  await env.DB.prepare(
    'UPDATE support_tickets SET status = ?2, updated_at = ?3, closed_at = ?4 WHERE id = ?1',
  ).bind(id, body.status, nowSec(), body.status === 'done' ? nowSec() : null).run();
  await activity(env, 'ticket_status_changed', 'ticket', id, t.status, body.status);
  return json({ ticket_id: id, status: body.status }, 200, NO_STORE);
}

async function adminTicketDelete(env, id) {
  const t = await env.DB.prepare('SELECT status FROM support_tickets WHERE id = ?1').bind(id).first();
  if (!t) return err(404, 'not_found', 'Ticket not found.');
  await env.DB.prepare('DELETE FROM ticket_replies WHERE ticket_id = ?1').bind(id).run();
  await env.DB.prepare('DELETE FROM support_tickets WHERE id = ?1').bind(id).run();
  await activity(env, 'ticket_deleted', 'ticket', id, t.status, null);
  return json({ ticket_id: id, deleted: true }, 200, NO_STORE);
}


async function adminTicketReply(env, request, ticketId, replyId) {
  const t = await env.DB.prepare('SELECT id, status FROM support_tickets WHERE id = ?1').bind(ticketId).first();
  if (!t) return err(404, 'not_found', 'Ticket not found.');
  if (request.method === 'DELETE') {
    const del = await env.DB.prepare(
      'DELETE FROM ticket_replies WHERE id = ?1 AND ticket_id = ?2 AND sender = \'admin\' RETURNING id',
    ).bind(replyId, ticketId).first();
    if (!del) return err(404, 'not_found', 'Reply not found.');
    await activity(env, 'ticket_reply_deleted', 'ticket', ticketId);
    return json({ ok: true }, 200, NO_STORE);
  }
  const body = await bodyJson(request);
  const text = cleanStr(body.body, 2000);
  if (!text) return err(400, 'invalid_reply', 'Please write a reply.');
  if (request.method === 'POST') {
    const count = await env.DB.prepare(
      'SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1',
    ).bind(ticketId).first();
    if (count.c >= 20) return err(429, 'reply_limit', 'This ticket already has the maximum number of replies.');
    const id = uuid();
    await env.DB.prepare(
      'INSERT INTO ticket_replies (id, ticket_id, body, created_at, updated_at) VALUES (?1, ?2, ?3, ?4, ?4)',
    ).bind(id, ticketId, text, nowSec()).run();
    await env.DB.prepare('UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1').bind(ticketId, nowSec()).run();
    await activity(env, 'ticket_reply_added', 'ticket', ticketId);
    return json({ reply_id: id }, 201, NO_STORE);
  }
  const updated = await env.DB.prepare(
    'UPDATE ticket_replies SET body = ?3, updated_at = ?4 WHERE id = ?1 AND ticket_id = ?2 AND sender = \'admin\' RETURNING id',
  ).bind(replyId, ticketId, text, nowSec()).first();
  if (!updated) return err(404, 'not_found', 'Reply not found.');
  await env.DB.prepare('UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1').bind(ticketId, nowSec()).run();
  await activity(env, 'ticket_reply_edited', 'ticket', ticketId);
  return json({ reply_id: replyId }, 200, NO_STORE);
}

async function adminMenu(env, request, settings) {
  const body = await bodyJson(request);
  const before = menuOf(settings);
  const after = { home: !!body.home, videos: !!body.videos, support: !!body.support };
  await setSetting(env, 'menu.home', after.home, true);
  await setSetting(env, 'menu.videos', after.videos, true);
  await setSetting(env, 'menu.support', after.support, true);
  await bumpSettingsVersion(env, settings);
  await activity(env, 'menu_toggled', 'menu', null, JSON.stringify(before), JSON.stringify(after));
  return json({ menu: after }, 200, NO_STORE);
}

const STRING_SETTINGS = {
  'site.title': 80, 'site.tagline': 120, 'site.club_code': 30,
};
async function adminSettingsGet(env, settings) {
  const caps = capsOf(settings);
  return json({
    settings: {
      'site.title': settings['site.title'] || '',
      'site.tagline': settings['site.tagline'] || '',
      'site.club_code': settings['site.club_code'] || '',
      'social.facebook': settings['social.facebook'] || '',
      'social.instagram': settings['social.instagram'] || '',
      'social.snapchat': settings['social.snapchat'] || '',
      'support.categories': settings['support.categories'] || [],
      menu: menuOf(settings),
      caps,
    },
  }, 200, NO_STORE);
}

async function adminSettingsPut(env, request, settings) {
  const body = await bodyJson(request);
  const updates = body.settings || {};
  // Validate everything before writing anything.
  const caps = capsOf(settings);
  for (const [key, value] of Object.entries(updates)) {
    if (key in STRING_SETTINGS) {
      if (typeof value !== 'string' || value.length > STRING_SETTINGS[key]) return err(400, 'invalid_setting', `Invalid value for ${key}.`);
    } else if (key.startsWith('social.')) {
      const network = key.slice(7);
      if (!['facebook', 'instagram', 'snapchat'].includes(network) || typeof value !== 'string' || !validSocialUrl(network, value.trim())) {
        return err(400, 'invalid_social', `${network} link must be an https ${network}.com URL, or empty to hide the icon.`);
      }
    } else if (key === 'support.categories') {
      if (!Array.isArray(value) || value.length === 0 || value.length > 10
        || value.some((c) => typeof c !== 'string' || !c.trim() || c.length > 60)) {
        return err(400, 'invalid_categories', 'Categories must be a list of short names.');
      }
    } else if (key in CAP_DEFS) {
      caps[key] = Number(value);
    } else {
      return err(400, 'unknown_setting', `Unknown setting: ${key}`);
    }
  }
  const capError = validateCaps(caps);
  if (capError) return err(400, 'invalid_caps', capError);
  const changed = [];
  for (const [key, value] of Object.entries(updates)) {
    const isPublic = !key.startsWith('caps.');
    await setSetting(env, key, key.startsWith('social.') ? value.trim() : value, isPublic);
    changed.push(key);
  }
  if (changed.length) {
    await bumpSettingsVersion(env, settings);
    await activity(env, 'settings_updated', 'settings', null, null, null, { keys: changed });
  }
  return json({ ok: true, changed }, 200, NO_STORE);
}

async function adminAnnouncements(env, request, id) {
  if (request.method === 'GET') {
    const { results } = await env.DB.prepare(
      'SELECT * FROM announcements ORDER BY sort_order ASC, created_at DESC LIMIT 50',
    ).all();
    return json({ announcements: results }, 200, NO_STORE);
  }
  const body = await bodyJson(request);
  if (request.method === 'DELETE') {
    await env.DB.prepare('DELETE FROM announcements WHERE id = ?1').bind(id).run();
    await activity(env, 'announcement_changed', 'announcement', id, null, 'deleted');
    return json({ ok: true }, 200, NO_STORE);
  }
  const title = cleanStr(body.title, 120);
  const text = cleanStr(body.body, 2000);
  if (!title || !text) return err(400, 'invalid_announcement', 'Title and text are required.');
  const isActive = body.is_active === false ? 0 : 1;
  const sortOrder = Number.isInteger(body.sort_order) ? body.sort_order : 0;
  if (request.method === 'POST') {
    const newId = uuid();
    await env.DB.prepare(
      `INSERT INTO announcements (id, title, body, is_active, sort_order, created_at, updated_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?6)`,
    ).bind(newId, title, text, isActive, sortOrder, nowSec()).run();
    await activity(env, 'announcement_changed', 'announcement', newId, null, 'created');
    return json({ id: newId }, 201, NO_STORE);
  }
  await env.DB.prepare(
    'UPDATE announcements SET title = ?2, body = ?3, is_active = ?4, sort_order = ?5, updated_at = ?6 WHERE id = ?1',
  ).bind(id, title, text, isActive, sortOrder, nowSec()).run();
  await activity(env, 'announcement_changed', 'announcement', id, null, 'updated');
  return json({ id }, 200, NO_STORE);
}

async function adminSpotlight(env, request, settings) {
  const body = await bodyJson(request);
  const name = cleanStr(body.name, 80);
  const description = cleanStr(body.description, 500);
  const imageUrl = cleanStr(body.image_url, 500);
  const videoId = cleanStr(body.video_id, 60);
  if (!validHttpsUrl(imageUrl)) return err(400, 'invalid_image', 'Spotlight image must be an https URL, or empty.');
  if (videoId) {
    const v = await env.DB.prepare("SELECT id FROM videos WHERE id = ?1 AND status = 'approved'").bind(videoId).first();
    if (!v) return err(400, 'invalid_spotlight_video', 'Spotlight video must be an approved video.');
  }
  await setSetting(env, 'spotlight.name', name, true);
  await setSetting(env, 'spotlight.description', description, true);
  await setSetting(env, 'spotlight.image_url', imageUrl, true);
  await setSetting(env, 'spotlight.video_id', videoId, true);
  await bumpSettingsVersion(env, settings);
  await activity(env, 'spotlight_changed', 'spotlight', null, null, null, { has_video: !!videoId });
  return json({ ok: true }, 200, NO_STORE);
}

async function adminActivityList(env) {
  const { results } = await env.DB.prepare(
    'SELECT id, action, target_type, target_id, before_status, after_status, detail_json, created_at FROM admin_activity ORDER BY created_at DESC LIMIT 20',
  ).all();
  return json({ activity: results }, 200, NO_STORE);
}

async function adminCleanup(env) {
  const cfg = b2Config(env);
  const expiredRemoved = await cleanupExpiredUploads(env, 100);
  const tombstoneCutoff = nowSec() - 30 * 86400;
  const tomb = await env.DB.prepare(
    "DELETE FROM videos WHERE status IN ('rejected','deleted') AND reviewed_at IS NOT NULL AND reviewed_at < ?1 RETURNING id",
  ).bind(tombstoneCutoff).all();
  // Reconcile storage totals from actual rows.
  const sums = await env.DB.prepare(
    `SELECT
       COALESCE(SUM(CASE WHEN status IN ('uploading','pending','approving') THEN size_bytes ELSE 0 END), 0) AS pending,
       COALESCE(SUM(CASE WHEN status = 'approved' THEN size_bytes ELSE 0 END), 0) AS approved
     FROM videos`,
  ).first();
  const cleanupSettings = await loadSettings(env);
  const spotlightBytes = cleanupSettings['spotlight.file_key']
    ? (Number(cleanupSettings['spotlight.file_size']) || 0) : 0;
  await env.DB.prepare(
    'UPDATE storage_totals SET pending_reserved_bytes = ?1, approved_bytes = ?2, spotlight_bytes = ?3 WHERE id = 1',
  ).bind(sums.pending, sums.approved, spotlightBytes).run();
  const counts = { expired_uploads_removed: expiredRemoved, tombstones_removed: tomb.results.length,
    pending_reserved_bytes: sums.pending, approved_bytes: sums.approved, spotlight_bytes: spotlightBytes };
  await activity(env, 'cleanup_run', 'cleanup', null, null, null, counts);
  return json(counts, 200, NO_STORE);
}

// ---------- media route (chunk cache, design 9.3 + 9.8) ----------
const cacheKeyFor = (video, chunk) =>
  new Request(`https://cache.jdc/media/${video.id}/${chunk}/${encodeURIComponent(video.approved_etag || 'noetag')}`);

async function purgeMediaCache(video) {
  if (typeof caches === 'undefined' || !caches.default) return;
  const chunks = chunksForRange(0, Math.max(0, video.size_bytes - 1));
  await Promise.all(chunks.map((c) => caches.default.delete(cacheKeyFor(video, c)).catch(() => false)));
}

async function getChunk(env, video, chunkIndex, caps) {
  const start = chunkIndex * CHUNK_SIZE;
  const end = Math.min(start + CHUNK_SIZE, video.size_bytes) - 1;
  const cache = (typeof caches !== 'undefined' && caches.default) ? caches.default : null;
  const keyReq = cacheKeyFor(video, chunkIndex);
  if (cache) {
    const hit = await cache.match(keyReq);
    if (hit) return new Uint8Array(await hit.arrayBuffer());
  }
  // Cache miss: daily media budget first (cache hits keep serving after it).
  const day = utcDay();
  const chunkBytes = end - start + 1;
  if (!(await reserveCounter(env, day, 'media_reads', 'global', caps['caps.media_daily_reads']))) return null;
  if (!(await reserveCounter(env, day, 'media_bytes', 'global', caps['caps.media_daily_mb'] * MB, chunkBytes))) {
    await releaseCounter(env, day, 'media_reads', 'global');
    return null;
  }
  const res = await b2GetRange(b2Config(env), video.approved_key, start, end);
  const etag = (res.headers.get('etag') || '').replace(/"/g, '');
  const bytes = new Uint8Array(await res.arrayBuffer());
  if (video.approved_etag && etag && etag !== video.approved_etag) {
    await activity(env, 'media_etag_mismatch', 'video', video.id);
    throw new Error('Media ETag mismatch');
  }
  if (cache) {
    await cache.put(keyReq, new Response(bytes, {
      headers: { 'content-type': video.content_type, 'content-length': String(bytes.length),
        'cache-control': 'public, max-age=604800, immutable' },
    })).catch(() => {});
  }
  return bytes;
}

async function mediaRoute(env, request, id) {
  // D1 approved check before any cache serve: deleted videos 404 immediately.
  const video = await env.DB.prepare(
    "SELECT * FROM videos WHERE id = ?1 AND status = 'approved'",
  ).bind(id).first();
  if (!video || !video.approved_key) return err(404, 'not_found', 'Video not found.');
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const size = video.size_bytes;
  const baseHeaders = {
    'content-type': video.content_type,
    'accept-ranges': 'bytes',
    etag: `"${video.approved_etag || video.id}"`,
    'cache-control': 'public, max-age=31536000, immutable',
  };
  if (request.method === 'HEAD') {
    return new Response(null, { status: 200, headers: { ...baseHeaders, 'content-length': String(size) } });
  }
  let range = parseRange(request.headers.get('range'), size);
  const ifRange = request.headers.get('if-range');
  if (ifRange && ifRange.replace(/"/g, '') !== (video.approved_etag || '')) range = null;
  if (range === 'ignore') range = null;
  if (range === 'invalid') {
    return new Response(null, { status: 416, headers: { 'content-range': `bytes */${size}` } });
  }
  const start = range ? range.start : 0;
  const end = range ? range.end : size - 1;
  const length = end - start + 1;
  const headers = { ...baseHeaders, 'content-length': String(length) };
  if (range) headers['content-range'] = `bytes ${start}-${end}/${size}`;

  const chunkIndexes = chunksForRange(start, end);
  // Pre-flight first chunk so a budget-exhausted miss returns the friendly
  // message instead of a broken stream.
  let firstChunk;
  try {
    firstChunk = await getChunk(env, video, chunkIndexes[0], caps);
  } catch {
    return err(502, 'media_error', 'Video is temporarily unavailable. Please try again later.');
  }
  if (firstChunk === null) return err(503, 'media_budget', MSG.mediaBudget);

  const stream = new ReadableStream({
    async start(controller) {
      try {
        for (let i = 0; i < chunkIndexes.length; i++) {
          const chunk = i === 0 ? firstChunk : await getChunk(env, video, chunkIndexes[i], caps);
          if (chunk === null) { controller.error(new Error('media budget')); return; }
          const chunkStart = chunkIndexes[i] * CHUNK_SIZE;
          const sliceStart = Math.max(0, start - chunkStart);
          const sliceEnd = Math.min(chunk.length, end - chunkStart + 1);
          controller.enqueue(chunk.subarray(sliceStart, sliceEnd));
        }
        controller.close();
      } catch (e) {
        controller.error(e);
      }
    },
  });
  return new Response(stream, { status: range ? 206 : 200, headers });
}


// ---------- spotlight file upload (JPG image or video) ----------
const SPOTLIGHT_TOTAL_CAP = 9728 * MB; // pending + approved + spotlight <= 9.5 GB

async function spotlightUploadStart(env, request, settings) {
  const body = await bodyJson(request);
  const kind = cleanStr(body.kind, 10);
  const contentType = cleanStr(body.content_type, 60);
  const size = Number(body.size_bytes);
  const caps = capsOf(settings);
  if (kind === 'image') {
    if (contentType !== 'image/jpeg') return err(415, 'wrong_type', 'Spotlight image must be a JPG file.');
    if (!Number.isInteger(size) || size <= 0) return err(400, 'invalid_size', 'Invalid image file.');
    if (size > SPOTLIGHT_IMAGE_MAX_MB * MB) {
      return err(413, 'too_large', `This image is too large. Maximum size is ${SPOTLIGHT_IMAGE_MAX_MB} MB.`);
    }
  } else if (kind === 'video') {
    if (!VIDEO_TYPES[contentType]) return err(415, 'wrong_type', MSG.wrongType);
    if (!Number.isInteger(size) || size <= 0) return err(400, 'invalid_size', 'Invalid video file.');
    if (size > caps['caps.max_video_mb'] * MB) {
      return err(413, 'too_large', `This video is too large. Maximum size is ${caps['caps.max_video_mb']} MB.`);
    }
  } else {
    return err(400, 'invalid_kind', 'Spotlight upload must be an image or a video.');
  }
  // Reserve against the combined free-storage cap (atomic).
  const reserved = await env.DB.prepare(
    `UPDATE storage_totals SET spotlight_bytes = spotlight_bytes + ?1
     WHERE id = 1 AND pending_reserved_bytes + approved_bytes + spotlight_bytes + ?1 <= ?2
     RETURNING spotlight_bytes`,
  ).bind(size, SPOTLIGHT_TOTAL_CAP).first();
  if (!reserved) return err(503, 'storage_full', MSG.storageFull);
  const ext = kind === 'image' ? 'jpg' : VIDEO_TYPES[contentType];
  const incomingKey = `spotlight/incoming/${uuid()}.${ext}`;
  const payload = b64url(new TextEncoder().encode(JSON.stringify({
    key: incomingKey, kind, content_type: contentType, size, exp: nowSec() + 3600,
  })));
  const token = `${payload}.${await hmacHex(env.SESSION_SECRET, payload)}`;
  const uploadUrl = await presign(b2Config(env), 'PUT', incomingKey, 600, {
    'content-type': contentType, 'content-length': String(size),
  });
  return json({ upload_url: uploadUrl, upload_token: token, expires_in: 600 }, 201, NO_STORE);
}

async function spotlightUploadComplete(env, request) {
  const body = await bodyJson(request);
  const token = typeof body.upload_token === 'string' ? body.upload_token : '';
  const [payload, sig] = token.split('.');
  if (!payload || !sig || !timingSafeEqual(sig, await hmacHex(env.SESSION_SECRET, payload))) {
    return err(400, 'invalid_token', 'Upload session expired. Please try again.');
  }
  let data;
  try { data = JSON.parse(new TextDecoder().decode(b64urlDecode(payload))); } catch {
    return err(400, 'invalid_token', 'Upload session expired. Please try again.');
  }
  if (data.exp < nowSec()) return err(400, 'invalid_token', 'Upload session expired. Please try again.');
  // One-time token: replaying complete must not release reserved bytes twice.
  const claimed = await env.DB.prepare(
    'INSERT OR IGNORE INTO used_upload_tokens (token_hash, created_at) VALUES (?1, ?2) RETURNING token_hash',
  ).bind(await sha256Hex(token), nowSec()).first();
  if (!claimed) return err(409, 'token_used', 'This upload was already completed.');
  const cfg = b2Config(env);
  const release = () => env.DB.prepare(
    'UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1',
  ).bind(data.size).run();
  const fail = async (message) => {
    try { await b2Delete(cfg, data.key); } catch { /* lifecycle backstop */ }
    await release();
    return err(400, 'verification_failed', message);
  };
  const head = await b2Head(cfg, data.key);
  if (!head) return fail('Upload was not received. Please try again.');
  if (head.size !== data.size) return fail('Uploaded file size does not match. Please try again.');
  if (head.contentType && head.contentType !== data.content_type) {
    return fail(data.kind === 'image' ? 'Spotlight image must be a JPG file.' : MSG.wrongType);
  }
  const rangeRes = await b2GetRange(cfg, data.key, 0, 15);
  const first16 = new Uint8Array(await rangeRes.arrayBuffer());
  const magic = data.kind === 'image' ? jpegMagicOk(first16) : magicOk(data.content_type, first16);
  if (!magic) return fail(data.kind === 'image' ? 'Spotlight image must be a JPG file.' : MSG.wrongType);

  const ext = data.kind === 'image' ? 'jpg' : VIDEO_TYPES[data.content_type];
  const finalKey = `spotlight/current-${uuid()}.${ext}`;
  await b2Copy(cfg, data.key, finalKey);
  const finalHead = await b2Head(cfg, finalKey);
  try { await b2Delete(cfg, data.key); } catch { /* lifecycle backstop */ }

  const settings = await loadSettings(env);
  const oldKey = settings['spotlight.file_key'] || '';
  const oldSize = oldKey ? (Number(settings['spotlight.file_size']) || 0) : 0;
  await setSetting(env, 'spotlight.file_key', finalKey, false);
  await setSetting(env, 'spotlight.file_kind', data.kind, true);
  await setSetting(env, 'spotlight.file_size', data.size, false);
  await setSetting(env, 'spotlight.file_etag', finalHead ? finalHead.etag : head.etag, false);
  await setSetting(env, 'spotlight.file_content_type', data.content_type, false);
  await bumpSettingsVersion(env, settings);
  // Replace: old file deleted and its reserved bytes released, no storage waste.
  if (oldKey && oldKey !== finalKey) {
    try { await b2Delete(cfg, oldKey); } catch { /* lifecycle backstop */ }
    if (oldSize) {
      await env.DB.prepare(
        'UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1',
      ).bind(oldSize).run();
    }
  }
  await activity(env, 'spotlight_changed', 'spotlight', null, oldKey ? 'replaced' : 'none', data.kind,
    { size_bytes: data.size });
  return json({ ok: true, kind: data.kind, url: '/spotlight-media' }, 200, NO_STORE);
}

async function spotlightFileDelete(env) {
  const settings = await loadSettings(env);
  const oldKey = settings['spotlight.file_key'] || '';
  const oldSize = oldKey ? (Number(settings['spotlight.file_size']) || 0) : 0;
  if (oldKey) {
    try { await b2Delete(b2Config(env), oldKey); } catch { /* lifecycle backstop */ }
    await purgeMediaCache({
      id: 'spotlight', approved_etag: settings['spotlight.file_etag'] || '',
      size_bytes: oldSize,
    });
  }
  await setSetting(env, 'spotlight.file_key', '', false);
  await setSetting(env, 'spotlight.file_kind', '', true);
  await setSetting(env, 'spotlight.file_size', 0, false);
  await setSetting(env, 'spotlight.file_etag', '', false);
  await setSetting(env, 'spotlight.file_content_type', '', false);
  if (oldSize) {
    await env.DB.prepare(
      'UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1',
    ).bind(oldSize).run();
  }
  await bumpSettingsVersion(env, settings);
  await activity(env, 'spotlight_changed', 'spotlight', null, 'file', 'removed');
  return json({ ok: true }, 200, NO_STORE);
}

async function spotlightMedia(env, request) {
  const settings = await loadSettings(env);
  // Spotlight is part of Home: Home off hides it completely.
  if (!menuOf(settings).home) return err(404, 'not_found', 'Not found.');
  const key = settings['spotlight.file_key'] || '';
  if (!key) return err(404, 'not_found', 'Not found.');
  const file = {
    id: 'spotlight',
    approved_key: key,
    approved_etag: settings['spotlight.file_etag'] || '',
    size_bytes: Number(settings['spotlight.file_size']) || 0,
    content_type: settings['spotlight.file_content_type'] || 'application/octet-stream',
  };
  const caps = capsOf(settings);
  const size = file.size_bytes;
  const baseHeaders = {
    'content-type': file.content_type,
    'accept-ranges': 'bytes',
    etag: `"${file.approved_etag || 'spotlight'}"`,
    'cache-control': 'public, max-age=300',
  };
  if (request.method === 'HEAD') {
    return new Response(null, { status: 200, headers: { ...baseHeaders, 'content-length': String(size) } });
  }
  let range = parseRange(request.headers.get('range'), size);
  if (range === 'ignore') range = null;
  if (range === 'invalid') {
    return new Response(null, { status: 416, headers: { 'content-range': `bytes */${size}` } });
  }
  const start = range ? range.start : 0;
  const end = range ? range.end : size - 1;
  const headers = { ...baseHeaders, 'content-length': String(end - start + 1) };
  if (range) headers['content-range'] = `bytes ${start}-${end}/${size}`;
  const chunkIndexes = chunksForRange(start, end);
  let firstChunk;
  try {
    firstChunk = await getChunk(env, file, chunkIndexes[0], caps);
  } catch {
    return err(502, 'media_error', 'Spotlight is temporarily unavailable. Please try again later.');
  }
  if (firstChunk === null) return err(503, 'media_budget', MSG.mediaBudget);
  const stream = new ReadableStream({
    async start(controller) {
      try {
        for (let i = 0; i < chunkIndexes.length; i++) {
          const chunk = i === 0 ? firstChunk : await getChunk(env, file, chunkIndexes[i], caps);
          if (chunk === null) { controller.error(new Error('media budget')); return; }
          const chunkStart = chunkIndexes[i] * CHUNK_SIZE;
          controller.enqueue(chunk.subarray(
            Math.max(0, start - chunkStart), Math.min(chunk.length, end - chunkStart + 1)));
        }
        controller.close();
      } catch (e) { controller.error(e); }
    },
  });
  return new Response(stream, { status: range ? 206 : 200, headers });
}

// ---------- router ----------
const __worker = {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    const method = request.method;
    try {
      if (path === '/api/public/bootstrap' && method === 'GET') return await publicBootstrap(env, request);
      if (path === '/api/public/menu' && method === 'GET') return await publicMenu(env);
      if (path === '/api/public/videos' && method === 'GET') return await publicVideos(env, url);
      let m = /^\/api\/public\/videos\/([\w-]+)$/.exec(path);
      if (m && method === 'GET') return await publicVideo(env, m[1]);
      if (path === '/api/uploads/start' && method === 'POST') return await uploadStart(env, request);
      m = /^\/api\/uploads\/([\w-]+)\/file$/.exec(path);
      if (m && method === 'PUT') return await uploadFile(env, request, m[1]);
      m = /^\/api\/uploads\/([\w-]+)\/fail-report$/.exec(path);
      if (m && method === 'POST') return await uploadFailReport(env, request, m[1]);
      m = /^\/api\/uploads\/([\w-]+)\/(complete|cancel|refresh-url)$/.exec(path);
      if (m && method === 'POST') {
        if (m[2] === 'complete') return await uploadComplete(env, request, m[1]);
        if (m[2] === 'cancel') return await uploadCancel(env, request, m[1]);
        return await uploadRefreshUrl(env, request, m[1]);
      }
      if (path === '/api/tickets' && method === 'POST') return await createTicket(env, request, 'support');
      if (path === '/api/support-us/tickets' && method === 'POST') return await createTicket(env, request, 'portal');
      if (path === '/api/tickets/status' && method === 'GET') return await ticketStatus(env, request, url);
      if (path === '/api/tickets/follow-up' && method === 'POST') return await ticketFollowUp(env, request);
      if (path === '/spotlight-media' && (method === 'GET' || method === 'HEAD')) return await spotlightMedia(env, request);
      m = /^\/media\/([\w-]+)$/.exec(path);
      if (m && (method === 'GET' || method === 'HEAD')) return await mediaRoute(env, request, m[1]);

      if (path.startsWith('/api/admin/')) {
        if (path === '/api/admin/login' && method === 'POST') return await adminLogin(env, request);
        const mutation = method !== 'GET' && method !== 'HEAD';
        const auth = await requireAdmin(env, request, mutation);
        if (auth.error) return auth.error;
        const s = auth.settings;
        if (path === '/api/admin/logout' && method === 'POST') {
          const res = json({ ok: true }, 200, NO_STORE);
          for (const c of clearCookies) res.headers.append('set-cookie', c);
          return res;
        }
        if (path === '/api/admin/me' && method === 'GET') return json({ ok: true }, 200, NO_STORE);
        if (path === '/api/admin/videos' && method === 'GET') return await adminVideos(env, url);
        m = /^\/api\/admin\/videos\/([\w-]+)\/(preview|approve|reject|delete)$/.exec(path);
        if (m) {
          if (m[2] === 'preview' && method === 'GET') return await adminPreview(env, m[1]);
          if (m[2] === 'approve' && method === 'POST') return await adminApprove(env, m[1]);
          if (m[2] === 'reject' && method === 'POST') return await adminReject(env, request, m[1]);
          if (m[2] === 'delete' && method === 'POST') return await adminDeleteVideo(env, m[1]);
        }
        m = /^\/api\/admin\/videos\/([\w-]+)$/.exec(path);
        if (m && method === 'PATCH') return await adminEditVideo(env, request, m[1]);
        if (path === '/api/admin/tickets' && method === 'GET') return await adminTickets(env, url);
        m = /^\/api\/admin\/tickets\/([\w-]+)\/replies(?:\/([\w-]+))?$/.exec(path);
        if (m && ((method === 'POST' && !m[2]) || ((method === 'PATCH' || method === 'DELETE') && m[2]))) {
          return await adminTicketReply(env, request, m[1], m[2]);
        }
        m = /^\/api\/admin\/tickets\/([\w-]+)$/.exec(path);
        if (m && method === 'PATCH') return await adminTicketPatch(env, request, m[1]);
        if (m && method === 'DELETE') return await adminTicketDelete(env, m[1]);
        if (path === '/api/admin/menu' && method === 'PUT') return await adminMenu(env, request, s);
        if (path === '/api/admin/settings' && method === 'GET') return await adminSettingsGet(env, s);
        if (path === '/api/admin/settings' && method === 'PUT') return await adminSettingsPut(env, request, s);
        if (path === '/api/admin/announcements' && (method === 'GET' || method === 'POST')) return await adminAnnouncements(env, request, null);
        m = /^\/api\/admin\/announcements\/([\w-]+)$/.exec(path);
        if (m && (method === 'PATCH' || method === 'DELETE')) return await adminAnnouncements(env, request, m[1]);
        if (path === '/api/admin/spotlight' && method === 'PUT') return await adminSpotlight(env, request, s);
        if (path === '/api/admin/spotlight/upload/start' && method === 'POST') return await spotlightUploadStart(env, request, s);
        if (path === '/api/admin/spotlight/upload/complete' && method === 'POST') return await spotlightUploadComplete(env, request);
        if (path === '/api/admin/spotlight/file' && method === 'DELETE') return await spotlightFileDelete(env);
        if (path === '/api/admin/activity' && method === 'GET') return await adminActivityList(env);
        if (path === '/api/admin/cleanup' && method === 'POST') return await adminCleanup(env);
        return err(404, 'not_found', 'Not found.');
      }
      return err(404, 'not_found', 'Not found.');
    } catch (e) {
      const detail = String((e && e.message) || 'unknown error')
        .replace(/(password|token|secret|key)\s*[:=]\s*\S+/gi, '$1=[redacted]').slice(0, 300);
      console.error('worker error', detail);
      try { await activity(env, 'server_error', 'route', path, null, null, detail); } catch { /* best effort */ }
      return err(500, 'server_error', 'Something went wrong. Please try again later.');
    }
  },
};

export default __worker;
