// worker/src/util.js
var enc = new TextEncoder();
var nowSec = () => Math.floor(Date.now() / 1e3);
var utcDay = (d = /* @__PURE__ */ new Date()) => d.toISOString().slice(0, 10);
var uuid = () => crypto.randomUUID();
function json(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", ...extraHeaders }
  });
}
function err(status, code, message) {
  return json({ error: { code, message } }, status, { "cache-control": "no-store" });
}

// v85 security headers (ZAP/Nuclei findings fix, local only until Umair
// approves deploy). CSP starts Report-Only: violations only log to the
// browser console, nothing is blocked, so Turnstile / Google / Facebook
// sign-in, owner welcome-card custom CSS, admin-entered https images and
// direct-to-storage video upload keep working while the policy is proven.
// Enforce later by renaming the header to Content-Security-Policy.
// 'unsafe-inline' script/style is required today: inline theme script,
// inline welcome popup script/style, inline style attributes and the
// owner-editable welcome card CSS. img/media https: covers admin-entered
// Spotlight/schedule image links and Google/Facebook profile photos;
// connect *.backblazeb2.com covers the browser's direct presigned
// video-upload PUT. microphone=(self) (not ()) keeps the AI Manager
// voice button (browser speech recognition) working; camera and
// geolocation are fully off, the site never uses them.
var CSP_REPORT_ONLY = "default-src 'self'; script-src 'self' 'unsafe-inline' https://challenges.cloudflare.com https://accounts.google.com https://apis.google.com https://connect.facebook.net; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self' data:; media-src 'self' blob: https:; connect-src 'self' https://challenges.cloudflare.com https://accounts.google.com https://apis.google.com https://connect.facebook.net https://graph.facebook.com https://*.backblazeb2.com; frame-src 'self' https://challenges.cloudflare.com https://accounts.google.com https://www.facebook.com https://connect.facebook.net; worker-src 'self' blob:; manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'";
var SECURITY_HEADERS = {
  "content-security-policy-report-only": CSP_REPORT_ONLY,
  "x-frame-options": "DENY",
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "permissions-policy": "camera=(), microphone=(self), geolocation=(), payment=(), usb=(), interest-cohort=()",
  "cross-origin-opener-policy": "same-origin-allow-popups",
  "x-permitted-cross-domain-policies": "none"
};
var ALLOWED_CORS_ORIGINS = new Set(["https://www.410jdc.com", "https://410jdc.com"]);
function withSecurityHeaders(response, request) {
  const headers = new Headers(response.headers);
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) headers.set(name, value);
  const url = new URL(request.url);
  if (url.protocol === "https:") {
    headers.set("strict-transport-security", "max-age=31536000; includeSubDomains");
  }
  // CORS: never "*". The site is same-origin (Pages proxies /api/), so
  // only the two own origins are echoed back; any other Origin (or an
  // upstream "*") gets no Access-Control-Allow-Origin at all.
  headers.delete("access-control-allow-origin");
  headers.delete("access-control-allow-credentials");
  const origin = request.headers.get("origin");
  if (origin && ALLOWED_CORS_ORIGINS.has(origin)) {
    headers.set("access-control-allow-origin", origin);
    headers.set("access-control-allow-credentials", "true");
  }
  const vary = headers.get("vary");
  if (!vary) headers.set("vary", "Origin");
  else if (!/(^|,)\s*origin\s*(,|$)/i.test(vary)) headers.set("vary", vary + ", Origin");
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers
  });
}
function corsPreflight(request) {
  const origin = request.headers.get("origin");
  const headers = new Headers({ "cache-control": "no-store", vary: "Origin, Access-Control-Request-Method, Access-Control-Request-Headers" });
  if (origin && ALLOWED_CORS_ORIGINS.has(origin)) {
    headers.set("access-control-allow-origin", origin);
    headers.set("access-control-allow-credentials", "true");
    headers.set("access-control-allow-methods", "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS");
    headers.set("access-control-allow-headers", "content-type, x-complete-token, x-csrf-token");
    headers.set("access-control-max-age", "86400");
  }
  return withSecurityHeaders(new Response(null, { status: 204, headers }), request);
}
function isCorsPreflight(request) {
  return request.method === "OPTIONS"
    && !!request.headers.get("origin")
    && !!request.headers.get("access-control-request-method");
}
var b64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
function b64urlDecode(s) {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}
var hex = (bytes) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");
async function sha256Hex(text) {
  return hex(await crypto.subtle.digest("SHA-256", enc.encode(text)));
}
async function hmacHex(secret, text) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", key, enc.encode(text)));
}
async function hmacBytes(secretBytes, text) {
  const key = await crypto.subtle.importKey("raw", secretBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(text)));
}
function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
var CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
function makeTicketCode() {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  let bits = 0n;
  for (const b of bytes) bits = bits << 8n | BigInt(b);
  bits &= (1n << 60n) - 1n;
  let chars = "";
  for (let i = 0; i < 12; i++) {
    chars = CROCKFORD[Number(bits & 31n)] + chars;
    bits >>= 5n;
  }
  return `JDC-${chars.slice(0, 4)}-${chars.slice(4, 8)}-${chars.slice(8, 12)}`;
}
function normalizeTicketCode(input) {
  if (typeof input !== "string") return null;
  const cleaned = input.toUpperCase().replace(/[^0-9A-Z]/g, "").replace(/^JDC/, "");
  if (!/^[0-9ABCDEFGHJKMNPQRSTVWXYZ]{12}$/.test(cleaned)) return null;
  return `JDC-${cleaned.slice(0, 4)}-${cleaned.slice(4, 8)}-${cleaned.slice(8, 12)}`;
}
var VIDEO_TYPES = {
  "video/mp4": "mp4",
  "video/webm": "webm",
  "video/quicktime": "mov"
};
function magicOk(contentType, first16) {
  if (!first16 || first16.length < 8) return false;
  if (contentType === "video/webm") {
    return first16[0] === 26 && first16[1] === 69 && first16[2] === 223 && first16[3] === 163;
  }
  return String.fromCharCode(first16[4], first16[5], first16[6], first16[7]) === "ftyp";
}
var SOCIAL_HOSTS = {
  facebook: "facebook.com",
  instagram: "instagram.com",
  snapchat: "snapchat.com",
  whatsapp: "wa.me"
};
function validSocialUrl(network, value) {
  if (value === "") return true;
  let u;
  try {
    u = new URL(value);
  } catch {
    return false;
  }
  if (u.protocol !== "https:") return false;
  const host = SOCIAL_HOSTS[network];
  return u.hostname === host || u.hostname.endsWith("." + host);
}
function validHttpsUrl(value) {
  if (value === "") return true;
  try {
    return new URL(value).protocol === "https:";
  } catch {
    return false;
  }
}
var CAP_DEFS = {
  "caps.max_video_mb": { def: 50, max: 100 },
  "caps.uploads_per_day": { def: 20, max: 200 },
  "caps.uploads_per_ip_day": { def: 2, max: 10 },
  "caps.pending_cap_mb": { def: 2048, max: 2560 },
  "caps.approved_cap_mb": { def: 7168, max: 7168 },
  "caps.tickets_per_ip_day": { def: 3, max: 10 },
  "caps.tickets_per_day": { def: 100, max: 300 },
  "caps.ticket_status_per_ip_hour": { def: 10, max: 30 },
  "caps.media_daily_mb": { def: 800, max: 1e3 },
  "caps.media_daily_reads": { def: 2e3, max: 2400 }
};
var MB = 1024 * 1024;
function validateCaps(caps) {
  for (const [key, def] of Object.entries(CAP_DEFS)) {
    const v = caps[key];
    if (!Number.isFinite(v) || v <= 0 || v > def.max) return `${key} must be between 1 and ${def.max}.`;
  }
  if (caps["caps.pending_cap_mb"] + caps["caps.approved_cap_mb"] > 9728) {
    return "Pending + approved storage cannot exceed 9.5 GB.";
  }
  return null;
}
var NORMAL_PRESET = Object.fromEntries(Object.entries(CAP_DEFS).map(([k, d]) => [k, d.def]));
function parseRange(header, size) {
  if (!header) return null;
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m) return "ignore";
  const [, a, b] = m;
  if (a === "" && b === "") return "ignore";
  if (a === "") {
    const suffix = Number(b);
    if (suffix <= 0) return "invalid";
    return { start: Math.max(0, size - suffix), end: size - 1 };
  }
  const start = Number(a);
  if (start >= size) return "invalid";
  const end = b === "" ? size - 1 : Math.min(Number(b), size - 1);
  if (end < start) return "invalid";
  return { start, end };
}
var CHUNK_SIZE = 4 * 1024 * 1024;
function chunksForRange(start, end) {
  const first = Math.floor(start / CHUNK_SIZE);
  const last = Math.floor(end / CHUNK_SIZE);
  const out = [];
  for (let i = first; i <= last; i++) out.push(i);
  return out;
}
function validVideoDate(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s || "")) return false;
  const d = /* @__PURE__ */ new Date(s + "T00:00:00Z");
  if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== s) return false;
  const riyadhToday = new Date(Date.now() + 3 * 3600 * 1e3).toISOString().slice(0, 10);
  const limit = new Date((/* @__PURE__ */ new Date(riyadhToday + "T00:00:00Z")).getTime() + 864e5).toISOString().slice(0, 10);
  return s <= limit;
}
var cleanStr = (v, max) => typeof v === "string" ? v.trim().slice(0, max) : "";
var SPOTLIGHT_IMAGE_MAX_MB = 5;
var SCHEDULE_IMAGE_MAX_MB = 10;
var IMAGE_TYPES = { "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp" };
function jpegMagicOk(first16) {
  return !!first16 && first16.length >= 3 && first16[0] === 255 && first16[1] === 216 && first16[2] === 255;
}
function imageMagicOk(contentType, first16) {
  if (!first16 || first16.length < 12) return false;
  if (contentType === "image/jpeg") return jpegMagicOk(first16);
  if (contentType === "image/png") return first16[0] === 137 && first16[1] === 80 && first16[2] === 78 && first16[3] === 71;
  if (contentType === "image/webp") return String.fromCharCode(...first16.slice(0, 4)) === "RIFF" && String.fromCharCode(...first16.slice(8, 12)) === "WEBP";
  return false;
}

// worker/src/ai.js
// v95: Support AI controls the whole reply. No generic admin-wait fallback.
// Language of the visitor decides the reply language (Roman Urdu / Urdu / English).
function supportLang(text, history = []) {
  const raw = String(text || "");
  if (/[\u0600-\u06FF]/.test(raw)) return "ur";
  const t = " " + raw.toLowerCase() + " ";
  const roman = /\b(mujhe|muja|muje|smjao|samjhao|samjha|smj|samajh|nhi|nahi|nai|kese|kaise|kaisay|kahan|karun|karoon|batao|btayo|hai|hain|kya|mera|meri|karna|chahiye|chahiya|kab|kyun|kyo|wala|wali|dikh|dikha|lagana|dalna|bhej|shamil|inaam|karo|bhai|yar|acha|theek|thik|matlab|phir|abhi|wala|gaya|gayi|aya|aaya|hoga|sakta|sakti|chahye|btao|btana|samjao|smjhao)\b/;
  if (roman.test(t)) return "ru";
  // Very short follow-ups ("ok", "?", "yes") keep the language of the chat.
  if (raw.trim().length <= 12 && Array.isArray(history)) {
    for (let i = history.length - 1; i >= 0; i--) {
      const h = history[i];
      if (h && (h.sender === "player" || h.role === "user")) {
        const hl = supportLang(h.body || h.content || "", []);
        if (hl !== "en") return hl;
        break;
      }
    }
  }
  return "en";
}
function supportFallback(text, history = []) {
  const lang = supportLang(text, history);
  if (lang === "ru") return "Main yahi tumhein jawab dunga, admin ka wait nahi karna.\nBatao kis cheez mein masla hai: club join, Tournament Registration, video upload, ya Sign In?\nJo cheez chahiye us ka naam likh do, main asaan steps mein samjha dunga.";
  if (lang === "ur") return "میں یہیں آپ کو جواب دوں گا، ایڈمن کا انتظار نہیں کرنا۔\nبتائیں کس چیز میں مسئلہ ہے: کلب جوائن، Tournament Registration، ویڈیو اپلوڈ، یا Sign In؟\nجو چیز چاہیے اس کا نام لکھ دیں، میں آسان مراحل میں سمجھا دوں گا۔";
  return "I will answer you right here, you do not need to wait for anyone.\nTell me what you need help with: joining the club, Tournament Registration, uploading a video, or Sign In.\nWrite the topic name and I will explain it in easy steps.";
}
function supportRefusal(text, history = []) {
  const lang = supportLang(text, history);
  if (lang === "ru") return "Main sirf 410 JUTTDONTCARE club aur is website ki help kar sakta hoon: club join, Tournament, Registration, Registered Teams, Prize, Schedule, Ranking, Rules, Videos, Sign In/Create Account, Admin approval aur Support.\nIn mein se jo cheez chahiye, us ka naam likh do, main yahi samjha dunga.";
  if (lang === "ur") return "میں صرف 410 JUTTDONTCARE کلب اور اس ویب سائٹ کی مدد کر سکتا ہوں: کلب جوائن، Tournament، Registration، Registered Teams، Prize، Schedule، Ranking، Rules، Videos، Sign In/Create Account اور Support۔\nان میں سے جو چیز چاہیے اس کا نام لکھ دیں، میں یہیں سمجھا دوں گا۔";
  return "I can only help with the 410 JUTTDONTCARE club and this website: club joining, Tournament, Registration, Registered Teams, Prize, Schedule, Ranking, Rules, Videos, Sign In/Create Account, Admin approval and Support.\nTell me which of these you need and I will explain it right here.";
}
// Support knowledge / FAQs (internal only — not a public FAQ section).
// Written as question -> answer so Support can match visitor questions.
var WEBSITE_FACTS = [
  "Q: What is this website / club? A: Official website of 410 JUTT DON'T CARE (410 JUTTDONTCARE), Official Ludo Star Club, at https://www.410jdc.com. Club ID/code is 1644607.",
  "Q: How do I join the club? A: First visit shows a welcome popup with 410 LUDO STAR CLUB, ID 1644607 and a JOIN CLUB button that opens Ludo Star. Or use club ID 1644607 in Ludo Star to find/join the club. Close the popup with the small X in the top corner; it shows once per browser.",
  "Q: What is 410 NON UNDO VIP / JOIN VIP? A: The welcome popup also shows 410 NON UNDO VIP, Exclusive VIP Community. Its JOIN VIP button is hidden until the owner adds the VIP link, so if no button is visible the link is not added yet.",
  "Q: What menus/pages are on the website? A: Home, Videos, Support, Tournament, Info. Info has guides only: Club Guide, Tournament Guide, Registration Guide, Sign In Guide, Videos Guide, Support Guide, Profile Guide and Theme Guide. Only the owner can switch a menu off; a closed menu means that section is temporarily unavailable.",
  "Q: What is the tournament name / details / is it for Club or VIP / 2P or 4P? A: Always answer from CURRENT SITE DATA fetched fresh from admin settings: tournament name, tournament details, tournament for (Club, VIP, or Club and VIP), and Registration open/closed 4P and 2P. If name/details are not set yet, say admin has not added them yet. Never invent.",
  "Q: What is on Home? A: Announcements, Spotlight and Follow Us social links. New club updates appear in Announcements/Spotlight when admin posts them.",
  "Q: How do I change dark/white theme? A: Tap the sun/moon switch at the top. Dark is default, light/white is the other option, and the choice is saved on that browser.",
  "Q: Do I need login to use the website? A: No. Home, Videos, Support, Tournament Registration, Schedule, Ranking and Rules are open without login. Login is needed only to view Registered Teams and Prize.",
  "Q: How do I Sign In / Create Account? A: Tap Sign In at the top corner. One card only: Sign In, or switch with Create Account. Create Account needs username, email and password, then enter the email code on the separate code screen. After email verify it shows Welcome to 410 JDC; normal login shows Welcome Back.",
  "Q: Can I sign in with Google/Facebook? A: If the Google button shows on the Sign In/Create Account card, tap it and choose the Google account; first time creates the account automatically, no email code. Facebook works the same only if Continue with Facebook button is visible; if it is not visible, Facebook sign-in is not available yet.",
  "Q: I forgot my password / code did not come? A: On Sign In tap Forgot Password, enter your email and follow the email code steps. For Create Account, check the same email inbox/spam for the code and enter it on the code screen. Never share your password or code with anyone, Support will never ask for it.",
  "Q: What is in my Profile after login? A: Tap your avatar at the top: username, masked email, Change Photo, Remove Photo, Switch Account and Logout. Photo JPG/PNG/WebP, any size is auto-shrunk. Admins and Super Admins also see Admin Panel there; the Owner and Super Admins also see Manage Admins. Super Admin has a yellow ⭐ Super Admin badge. Everyone sees a Staff option in Profile (guests see Staff in the Sign In card) to view the Owner, Super Admins and Admins with photo, name and role badge only; no login is needed to view Staff and no email is shown.",
  "Q: What are the Tournament tabs? A: Registration, Registered Teams, Schedule, Ranking, Rules and Prize. Prize is only on the Prize tab, never in other tabs.",
  "Q: How do I register a team / join tournament? A: Tournament > Registration, no login needed (guest allowed). Choose 4 Players (4P) or 2 Players (2P), whichever is open, fill the form and tap Register Team. On success the team gets a serial number.",
  "Q: What are 4P registration fields? A: 4P: Club Name (required), Club Code (required), Country with flag (optional), Club Level, and Player 1-4 each with ID Name and Player ID (all required).",
  "Q: What are 2P registration fields? A: 2P: Team Name (required), VIP Group Name (optional), Country with flag, and Player 1-2 each with ID Name and Player ID (all required). 2P has no Club Code or Club Level.",
  "Q: 2P or 4P registration is closed / button not showing? A: Admin controls 2P and 4P with separate on/off switches. If a type is off, that registration is closed and its button does not show; use the open type or wait for admin to open it. Use CURRENT SITE DATA registration open/closed state.",
  "Q: Duplicate Player ID / Already registered error? A: The same Player ID cannot be used twice in one team and cannot be in another 2P or 4P team. Same ID Name is allowed, only Player ID must be different. For 4P, a Club Code already used by another team is also blocked. Check every Player ID and Club Code, then register again.",
  "Q: Can one account register more than one team? Can I edit my team? A: A logged-in account can register one team and edit it one time only from Registration. Guest registration has no account, so guest cannot edit later; contact Support/admin for a change. After the one edit is used, contact admin through Support.",
  "Q: How do I see Registered Teams / my team / player IDs? A: Sign in first, then Tournament > Registered Teams. It shows total teams, 4P/2P count, All / 4 Players / 2 Players filter and search by team, code, player or country. Tap a team name to open its players' ID Name and Player ID. Support must never list teams or player IDs to a guest.",
  "Q: What is the Prize / prize pool? A: Prize is only in Tournament > Prize and needs sign-in to view. Support never discloses the prize value. If CURRENT SITE DATA says prize not set, prize is not announced yet and will appear in the Prize tab when admin adds it. Never guess prize, gems, money or date.",
  "Q: When is the match / Schedule? A: Tournament > Schedule, open without login. It shows schedule picture if admin added one and match Date, Time and Match rows. If CURRENT SITE DATA schedule is empty, no matches are scheduled yet; admin will update Schedule and Announcements.",
  "Q: What is Ranking / Win Loss? A: Tournament > Ranking, open without login. Ranking shows Result (Win/Loss), Team Number and Team Name, with Win teams above Loss teams. If CURRENT SITE DATA ranking is empty, no ranking yet.",
  "Q: What are the Rules? A: Tournament > Rules, open without login, numbered rules added by admin. If CURRENT SITE DATA rules are empty, no rules are added yet. Always follow the Rules tab and admin decision.",
  "Q: Tournament name? A: Use CURRENT SITE DATA tournament name. If not set, tournament name will be added by admin; do not invent a name.",
  "Q: How do I upload a video? A: Videos menu, add title and date, Ludo username/ID optional, select video, complete verification, tap Upload. Verification is only on Videos upload, never on Support or Sign In.",
  "Q: Why is my video not showing / pending / approved? A: Uploaded video stays private for admin review. Approved video is Hidden by default and becomes public only when admin taps Show. A hidden approved video can still be selected by admin as Spotlight. Support cannot approve or show a video; explain that it stays private until admin Shows it.",
  "Q: What is Spotlight / Announcements? A: Admin posts Announcements and Spotlight (image or approved video) on Home. If empty, Spotlight/announcements are coming soon or no announcements right now; check Home for new updates.",
  "Q: How do I contact Support / ticket vs live chat? A: Support page ticket: send ticket, save the ticket code, use that code to check status and send follow-up; Support AI answers in the ticket itself. Support Us live chat: floating chat button, no ticket code, chat stays after refresh. Give clear details: team name, serial, Player ID or club code if the issue is about registration, but never password/code.",
  "Q: How do I become Admin / where is Admin Panel? A: There is no admin link and no admin password. First create/sign in to your website account. Roles: Owner at the top, then Super Admin (yellow ⭐ badge), then Admin. The Owner or a Super Admin approves accounts from Profile > Manage Admins (Make Admin / Make Super Admin / Remove Admin / Remove Super Admin). After approval, Admin Panel button appears in your Profile. Normal users do not see it. A normal Admin cannot manage admins, menu on/off or welcome card; Owner and Super Admin can. Super Admin has Owner level access but can never remove the Owner. Role change applies immediately.",
  "Q: I am admin but Admin Panel not showing? A: Sign in with the same approved account and tap your avatar/Profile. If still not showing, your account is not approved yet or approval was removed; ask the owner/admin through Support. Do not use any old admin link or password, they do not work.",
  "Q: Social links? A: Home > Follow Us shows only the social links admin has switched on. Use CURRENT SITE DATA socials; empty means that link is not shown. Never give personal accounts.",
  "Q: Privacy / Terms? A: Privacy Policy is at /privacy and Terms of Service at /terms, links in the footer. One logged-in account one team, duplicate Player ID rejected, videos reviewed before showing, admin decision final.",
  "Q: Website/page not opening or old design showing? A: Refresh the page once and check you are on https://www.410jdc.com. If a menu is missing, admin may have switched it off. If it still fails, send Support ticket with page name and what error shows.",
  "Never invent facts, dates, prize, schedule, rules, ranking, links or team details. If answer is not in these FAQs or CURRENT SITE DATA, ask one clear question in the visitor language and explain what you can help with. Never tell the visitor to wait for an admin reply. Never internal/backend/code/hosting/password/token/personal/admin private data. Never claim admin approved/resolved/done something."
].join("\n");
var BLOCKED = /\b(password|passwd|token|api[\s-]?key|secret|credential|backend|source code|codebase|server|hosting|host|storage|bucket|payload|database|admin panel login|personal|phone number|address|salary|income)\b/i;
function isBlockedTopic(text) {
  const t = String(text || "");
  // Own-account help and admin-approval questions are normal Support topics.
  if (/\b(forgot|reset|change|recover|bhool|bhul)\b[^.]{0,40}\bpassword\b/i.test(t)) return false;
  if (/\b(admin|approval|approve)\b/i.test(t) && !/\b(password|token|secret|credential)\b/i.test(t)) return false;
  return BLOCKED.test(t);
}
function smartLocalReply(text, settings = {}, history = []) {
  const raw = String(text || "");
  const t = raw.toLowerCase();
  const lang = supportLang(raw, history);
  const urduScript = lang === "ur";
  const urdu = lang !== "en";
  const td = settings["tournament.data"] || {};
  const reg4 = settings["reg_4p_enabled"] !== false;
  const reg2 = settings["reg_2p_enabled"] !== false;
  const pick = (en, ru, ur) => urduScript ? (ur || ru) : urdu ? ru : en;
  // v95: "smj nhi ai / muja smjao / explain" -> re-explain the previous
  // topic in easy words, using conversation history. Never generic.
  if (/(smj|samajh|samjha|smjao|samjhao|samjao|smjhao|explain|understand|matlab|clear nahi|clear nhi)/.test(t) || /(سمجھ|وضاحت)/.test(raw)) {
    const prevUser = [...(history || [])].reverse().find((h) => h && (h.sender === "player" || h.role === "user") && !/(smj|samajh|samjha|smjao|samjhao|explain|understand)/i.test(String(h.body || h.content || "")));
    const prevAi = [...(history || [])].reverse().find((h) => h && (h.sender === "ai" || h.role === "assistant"));
    const topicText = prevUser ? String(prevUser.body || prevUser.content || "") : "";
    const again = topicText ? smartLocalReply(topicText, settings, []) : null;
    if (again) return pick(
      "No problem, I will explain it in easy steps:\n" + again,
      "Koi baat nahi, main asaan lafzon mein phir samjhata hoon:\n" + again,
      "کوئی بات نہیں، میں آسان الفاظ میں پھر سمجھاتا ہوں:\n" + again);
    if (prevAi && String(prevAi.body || prevAi.content || "").trim()) return pick(
      "No problem. In short: " + String(prevAi.body || prevAi.content).split("\n")[0] + "\nTell me which part is not clear: club join, Registration, video upload, or Sign In. I will explain only that part, step by step.",
      "Koi baat nahi. Short mein ye hai: " + String(prevAi.body || prevAi.content).split("\n")[0] + "\nBatao konsa hissa samajh nahi aya: club join, Registration, video upload, ya Sign In. Main sirf wahi hissa step by step samjha dunga.",
      "کوئی بات نہیں۔ مختصر یہ ہے: " + String(prevAi.body || prevAi.content).split("\n")[0] + "\nبتائیں کون سا حصہ سمجھ نہیں آیا، میں صرف وہی حصہ مرحلہ وار سمجھا دوں گا۔");
    return pick(
      "No problem, I will explain it here. This website is for the 410 JUTT DON'T CARE Ludo Star club, Club ID 1644607.\nMenus are Home, Club, VIP, Tournament, Videos, Support and Info.\nBatao kis cheez ko samjhaun: club join, Tournament Registration, video upload, ya Sign In?",
      "Koi baat nahi, main yahi samjha deta hoon. Ye website 410 JUTT DON'T CARE Ludo Star club ki hai, Club ID 1644607 hai.\nMenu ye hain: Home, Club, VIP, Tournament, Videos, Support aur Info.\nBatao kis cheez ko samjhaun: club join, Tournament Registration, video upload, ya Sign In?",
      "کوئی بات نہیں، میں یہیں سمجھا دیتا ہوں۔ یہ ویب سائٹ 410 JUTT DON'T CARE Ludo Star کلب کی ہے، Club ID 1644607 ہے۔\nمینو یہ ہیں: Home، Videos، Support، Tournament اور Info۔\nبتائیں کس چیز کو سمجھاؤں؟");
  }
  // Admin approval first (before generic login/support)
  if (/(admin|approval|approve|manage admins)/.test(t) || /(ایڈمن|منظوری)/.test(raw)) {
    return pick(
      "Admin Panel is by account approval only. There is no admin link or admin password.\nFirst Sign In with your account. Roles: Owner, then Super Admin (yellow badge), then Admin. The Owner or a Super Admin approves it from Profile > Manage Admins.\nAfter approval, Admin Panel appears in your Profile. Normal users do not see it.",
      "Admin Panel sirf account approval se milta hai. Admin link ya admin password nahi hai.\nPehle apne account se Sign In karo. Owner ya Super Admin Profile > Manage Admins se approve karega.\nApproval ke baad Admin Panel tumhare Profile mein ayega. Aam user ko nahi dikhta.",
      "ایڈمن پینل صرف اکاؤنٹ منظوری سے ملتا ہے۔ ایڈمن لنک یا پاس ورڈ نہیں ہے۔\nپہلے اپنے اکاؤنٹ سے Sign In کریں۔ مالک Profile > Manage Admins سے منظور کرے گا۔\nمنظوری کے بعد Admin Panel آپ کے پروفائل میں آئے گا۔");
  }
  if (/(forgot|reset|recover|bhool|bhul).{0,40}password|password.{0,30}(forgot|reset|bhool|nahi|nhi|wrong|galat)|code.{0,30}(nahi|nhi|not|didn|spam|inbox)/.test(t) || /(پاس ورڈ|کوڈ)/.test(raw)) {
    return pick(
      "Tap Sign In at the top, then Forgot Password.\nEnter your email and follow the email code steps to set a new password.\nFor Create Account code, check the same email inbox and spam. Never share your password or code.",
      "Upar Sign In dabao, phir Forgot Password kholo.\nApni email likho aur email code se naya password banao.\nCreate Account code ke liye wahi email inbox aur spam check karo. Password/code kisi ko mat do.",
      "اوپر Sign In دبائیں، پھر Forgot Password کھولیں۔\nاپنی ای میل لکھیں اور ای میل کوڈ سے نیا پاس ورڈ بنائیں۔\nکوڈ کے لیے وہی ای میل ان باکس اور اسپام چیک کریں۔ پاس ورڈ/کوڈ کسی کو نہ دیں۔");
  }
  if (/(google|facebook).{0,40}(login|sign|account)|sign in with|continue with/.test(t)) {
    return pick(
      "Tap Sign In at the top. If the Google button shows, tap it and choose your Google account.\nFirst time creates your account automatically, no email code.\nFacebook works only if Continue with Facebook button is visible.",
      "Upar Sign In dabao. Google button dikhe to tap karke apna Google account choose karo.\nPehli bar account khud ban jayega, email code nahi ayega.\nFacebook sirf tab hoga jab Continue with Facebook button dikhe.",
      "اوپر Sign In دبائیں۔ Google بٹن دکھے تو اپنا گوگل اکاؤنٹ منتخب کریں۔\nپہلی بار اکاؤنٹ خود بن جائے گا، ای میل کوڈ نہیں آئے گا۔\nFacebook صرف تب ہوگا جب اس کا بٹن دکھے۔");
  }
  if (/(sign in|login|log in|create account|register account|account banana|profile|photo|avatar|logout|switch account)/.test(t) || /(لاگ ان|اکاؤنٹ|پروفائل)/.test(raw)) {
    return pick(
      "Tap Sign In at the top corner. Use Sign In, or switch to Create Account on the same card.\nCreate Account: username, email, password, then email code on the next screen.\nLogin is needed only for Registered Teams and Prize. After login, tap your avatar for Profile, Change Photo, Switch Account and Logout.",
      "Upar corner mein Sign In dabao. Wahi card par Sign In ya Create Account choose karo.\nCreate Account mein username, email, password, phir alag screen par email code ayega.\nLogin sirf Registered Teams aur Prize ke liye chahiye. Login ke baad avatar par Profile, Change Photo, Switch Account aur Logout milega.",
      "اوپر کونے میں Sign In دبائیں۔ اسی کارڈ پر Sign In یا Create Account منتخب کریں۔\nCreate Account میں صارف نام، ای میل، پاس ورڈ، پھر الگ اسکرین پر ای میل کوڈ آئے گا۔\nلاگ ان صرف Registered Teams اور Prize کے لیے چاہیے۔");
  }
  if (/(duplicate|already registered|player id.{0,30}(block|same|error|masla|issue)|club code.{0,30}(block|same|error))/.test(t)) {
    return pick(
      "Duplicate Player ID is blocked in the same team and across 2P and 4P teams. Same ID Name is allowed.\nFor 4P, a Club Code already used by another team is also blocked.\nCheck every Player ID and Club Code, fix the duplicate, then Register again.",
      "Duplicate Player ID ek team mein bhi block hai aur 2P/4P dono teams mein bhi. Same ID Name chalega.\n4P mein jo Club Code pehle use ho chuka ho, wo bhi block hai.\nHar Player ID aur Club Code check karke duplicate theek karo, phir Register karo.",
      "Duplicate Player ID ایک ٹیم میں بھی بلاک ہے اور 2P/4P دونوں میں بھی۔ ایک جیسا ID Name چلے گا۔\n4P میں استعمال شدہ Club Code بھی بلاک ہے۔\nہر Player ID اور Club Code چیک کر کے درست کریں، پھر Register کریں۔");
  }
  if (/(edit|change|galat|wrong).{0,40}(team|player|registration)|team.{0,30}(edit|change)/.test(t)) {
    return pick(
      "A logged-in account can edit its own team one time only from Tournament > Registration.\nGuest team has no account, so guest cannot edit it.\nIf your one edit is used or you registered as guest, send a Support ticket with team name and serial.",
      "Login wala account apni team Tournament > Registration se sirf ek bar edit kar sakta hai.\nGuest team ka account nahi hota, is liye guest edit nahi kar sakta.\nEk edit use ho gaya ho ya guest register kiya ho to team name aur serial ke saath Support ticket bhejo.",
      "لاگ ان والا اکاؤنٹ اپنی ٹیم صرف ایک بار ایڈٹ کر سکتا ہے۔\nمہمان ٹیم کا اکاؤنٹ نہیں ہوتا، اس لیے وہ ایڈٹ نہیں کر سکتا۔\nایڈٹ استعمال ہو جائے تو ٹیم نام اور سیریل کے ساتھ Support ٹکٹ بھیجیں۔");
  }
  if (/(2p|2 players|two players|vip group)/.test(t) && /(register|registration|team|field|form|closed|band|open|kese|kaise|kaisay|how)/.test(t)) {
    if (!reg2) return pick("2P registration is currently closed by admin.\nUse 4P if it is open, or wait for admin to open 2P.", "2P registration abhi admin ne band ki hai.\n4P open ho to wo use karo, ya admin ke 2P open karne ka wait karo.", "2P رجسٹریشن ابھی بند ہے۔\n4P کھلی ہو تو وہ استعمال کریں، یا ایڈمن کے کھولنے کا انتظار کریں۔");
    return pick(
      "Open Tournament > Registration. No login is needed. Choose 2 Players (2P).\nTeam Name, VIP Group Name (optional), Country, Player 1-2 ID Name + Player ID.\nThen tap Register Team. Duplicate Player ID is blocked, same name is allowed.",
      "Tournament > Registration kholo, login ki zaroorat nahi. 2 Players (2P) choose karo.\nTeam Name, VIP Group Name (optional), Country, Player 1-2 ID Name + Player ID likho.\nPhir Register Team dabao. Duplicate Player ID block hai, same name chalega.",
      "Tournament > Registration کھولیں، لاگ ان کی ضرورت نہیں۔ 2 Players (2P) منتخب کریں۔\nTeam Name، VIP Group Name (اختیاری)، Country، Player 1-2 ID Name + Player ID لکھیں۔\nپھر Register Team دبائیں۔ Duplicate Player ID بلاک ہے۔");
  }
  if (/(4p|4 players|four players|club level)/.test(t) && /(register|registration|team|field|form|closed|band|open|kese|kaise|kaisay|how)/.test(t)) {
    if (!reg4) return pick("4P registration is currently closed by admin.\nUse 2P if it is open, or wait for admin to open 4P.", "4P registration abhi admin ne band ki hai.\n2P open ho to wo use karo, ya admin ke 4P open karne ka wait karo.", "4P رجسٹریشن ابھی بند ہے۔\n2P کھلی ہو تو وہ استعمال کریں، یا ایڈمن کے کھولنے کا انتظار کریں۔");
    return pick(
      "Open Tournament > Registration. No login is needed. Choose 4 Players (4P).\nClub Name, Club Code, Country (optional), Club Level, Player 1-4 ID Name + Player ID.\nThen tap Register Team. Duplicate Player ID and duplicate Club Code are blocked.",
      "Tournament > Registration kholo, login ki zaroorat nahi. 4 Players (4P) choose karo.\nClub Name, Club Code, Country (optional), Club Level, Player 1-4 ID Name + Player ID likho.\nPhir Register Team dabao. Duplicate Player ID aur duplicate Club Code block hai.",
      "Tournament > Registration کھولیں، لاگ ان کی ضرورت نہیں۔ 4 Players (4P) منتخب کریں۔\nClub Name، Club Code، Country (اختیاری)، Club Level، Player 1-4 ID Name + Player ID لکھیں۔\nپھر Register Team دبائیں۔");
  }
  if (/(registration|\bregister\b|team.*(add|register|banana|join)|tournament.*(join|register)|hissa|entry)/.test(t) && !/(registered teams|teams list)/.test(t) || /(رجسٹریشن|ٹیم)/.test(raw)) {
    const openTxt = reg4 && reg2 ? "4P and 2P both open" : reg4 ? "only 4P open, 2P closed" : reg2 ? "only 2P open, 4P closed" : "both 2P and 4P closed";
    return pick(
      `Open Tournament > Registration. No login is needed, guest can register. Right now ${openTxt}.\n4P: Club Name, Club Code, Country (optional), Club Level, Player 1-4 ID Name + Player ID.\n2P: Team Name, VIP Group Name (optional), Country, Player 1-2 ID Name + Player ID. Then Register Team.`,
      `Tournament > Registration kholo, login ki zaroorat nahi, guest bhi register kar sakta hai. Abhi ${reg4 && reg2 ? "4P aur 2P dono open hain" : reg4 ? "sirf 4P open hai, 2P band hai" : reg2 ? "sirf 2P open hai, 4P band hai" : "2P aur 4P dono band hain"}.\n4P: Club Name, Club Code, Country (optional), Club Level, Player 1-4 ID Name + Player ID.\n2P: Team Name, VIP Group Name (optional), Country, Player 1-2 ID Name + Player ID. Phir Register Team dabao.`,
      "Tournament > Registration کھولیں، لاگ ان کی ضرورت نہیں، مہمان بھی رجسٹر کر سکتا ہے۔\n4P: Club Name، Club Code، Country (اختیاری)، Club Level، Player 1-4 ID Name + Player ID۔\n2P: Team Name، VIP Group Name (اختیاری)، Country، Player 1-2 ID Name + Player ID۔ پھر Register Team دبائیں۔");
  }
  if (/(registered teams|teams list|my team|meri team|team list|serial|search team)/.test(t)) {
    return pick(
      "Sign in first, then open Tournament > Registered Teams.\nThere you can see total teams, All / 4 Players / 2 Players filter and search.\nTap a team name to open players' ID Name and Player ID.",
      "Pehle Sign In karo, phir Tournament > Registered Teams kholo.\nWahan total teams, All / 4 Players / 2 Players filter aur search milega.\nTeam name par tap karne se players ke ID Name aur Player ID khulenge.",
      "پہلے Sign In کریں، پھر Tournament > Registered Teams کھولیں۔\nوہاں کل ٹیمیں، فلٹر اور سرچ ملے گی۔\nٹیم نام پر ٹیپ کرنے سے کھلاڑیوں کے ID Name اور Player ID کھلیں گے۔");
  }
  if (/(prize|inaam|gems|prize pool)/.test(t) || /(انعام)/.test(raw)) {
    if (td.prize) return pick("Prize is in Tournament > Prize.\nSign in first, then open the Prize tab to view it.\nPrize value is not shared in Support chat.", "Prize Tournament > Prize tab mein hai.\nPehle Sign In karo, phir Prize tab khol kar dekho.\nPrize ki value Support chat mein nahi batayi jati.", "انعام Tournament > Prize ٹیب میں ہے۔\nپہلے Sign In کریں، پھر Prize ٹیب کھول کر دیکھیں۔");
    return pick("Prize is not announced yet.\nWhen admin adds it, it will appear in Tournament > Prize.\nSign in will be needed to view the Prize tab.", "Prize abhi announce nahi hua.\nJab admin add karega, Tournament > Prize tab mein ayega.\nPrize dekhne ke liye Sign In chahiye hoga.", "انعام ابھی اعلان نہیں ہوا۔\nجب ایڈمن شامل کرے گا تو Tournament > Prize ٹیب میں آئے گا۔");
  }
  if (/(schedule|match.*kab|date|time|kab hai|kab hoga)/.test(t) || /(شیڈول|میچ)/.test(raw)) {
    const sch = Array.isArray(td.schedule) ? td.schedule : [];
    if (sch.length) return pick("Schedule is in Tournament > Schedule, no login needed.\nMatch date, time and match rows are shown there.\nCheck Schedule again before your match for any admin update.", "Schedule Tournament > Schedule tab mein hai, login ki zaroorat nahi.\nMatch date, time aur match wahan dikhte hain.\nMatch se pehle Schedule dobara check kar lena.", "شیڈول Tournament > Schedule ٹیب میں ہے، لاگ ان کی ضرورت نہیں۔\nمیچ کی تاریخ، وقت اور میچ وہاں دکھتے ہیں۔");
    return pick("No matches are scheduled yet.\nWhen admin adds them, date and time will appear in Tournament > Schedule.\nCheck Home Announcements for updates.", "Abhi koi match schedule nahi hua.\nJab admin add karega, date aur time Tournament > Schedule mein ayega.\nUpdate ke liye Home Announcements check karo.", "ابھی کوئی میچ شیڈول نہیں ہوا۔\nجب ایڈمن شامل کرے گا تو تاریخ اور وقت Tournament > Schedule میں آئے گا۔");
  }
  if (/(ranking|rank|win|loss|result)/.test(t)) {
    const rk = Array.isArray(td.ranking) ? td.ranking : [];
    if (rk.length) return pick("Ranking is in Tournament > Ranking, no login needed.\nIt shows Result, Team Number and Team Name.\nWin teams are above Loss teams.", "Ranking Tournament > Ranking tab mein hai, login ki zaroorat nahi.\nWahan Result, Team Number aur Team Name dikhta hai.\nWin wali teams upar aur Loss wali neeche hoti hain.", "درجہ بندی Tournament > Ranking ٹیب میں ہے، لاگ ان کی ضرورت نہیں۔\nWin ٹیمیں اوپر اور Loss ٹیمیں نیچے ہوتی ہیں۔");
    return pick("No ranking yet.\nWhen admin adds results, Win/Loss ranking will appear in Tournament > Ranking.", "Abhi ranking nahi ayi.\nJab admin result add karega, Win/Loss ranking Tournament > Ranking mein ayegi.", "ابھی درجہ بندی نہیں آئی۔\nجب ایڈمن نتیجہ شامل کرے گا تو Tournament > Ranking میں آئے گی۔");
  }
  if (/(rules|rule|qanoon|shart)/.test(t) || /(قوانین|اصول)/.test(raw)) {
    const rules = Array.isArray(td.rules) ? td.rules : [];
    if (rules.length) return pick("Rules are in Tournament > Rules, no login needed.\nRead all numbered rules there before your match.\nAdmin decision is final.", "Rules Tournament > Rules tab mein hain, login ki zaroorat nahi.\nMatch se pehle wahan saare numbered rules parh lo.\nAdmin ka faisla final hoga.", "قوانین Tournament > Rules ٹیب میں ہیں، لاگ ان کی ضرورت نہیں۔\nمیچ سے پہلے تمام قوانین پڑھ لیں۔ ایڈمن کا فیصلہ حتمی ہوگا۔");
    return pick("No rules are added yet.\nWhen admin adds them, they will appear in Tournament > Rules.", "Abhi rules add nahi hue.\nJab admin add karega, Tournament > Rules tab mein ayenge.", "ابھی قوانین شامل نہیں ہوئے۔\nجب ایڈمن شامل کرے گا تو Tournament > Rules ٹیب میں آئیں گے۔");
  }
  if (/(info menu|info page|guide|guides)/.test(t)) {
    return pick("Open the Info menu for guides: Club, Tournament, Registration, Sign In, Videos, Support, Profile and Theme guides.", "Info menu kholo, wahan Club, Tournament, Registration, Sign In, Videos, Support, Profile aur Theme guides hain.", "Info مینو کھولیں، وہاں تمام گائیڈز موجود ہیں۔");
  }
  if (/(tournament details|tournament detail|club ka hai|vip ka hai|club or vip|club ya vip|kis ke liye|for club|for vip)/.test(t)) {
    const aud = td.audience || "Club";
    return pick(
      `${td.name ? "Tournament name is " + td.name + ". " : "Tournament name will be added by admin. "}It is for ${aud}.\n${td.details ? td.details : "Tournament details will be added by admin."}\nRegistration: 4P is ${reg4 ? "open" : "closed"}, 2P is ${reg2 ? "open" : "closed"}.`,
      `${td.name ? "Tournament ka naam " + td.name + " hai. " : "Tournament ka naam admin add karega. "}Ya ${aud} ke liye hai.\n${td.details ? td.details : "Tournament details admin add karega."}\nRegistration: 4P ${reg4 ? "open" : "closed"} hai, 2P ${reg2 ? "open" : "closed"} hai.`,
      `${td.name ? "ٹورنامنٹ کا نام " + td.name + " ہے۔ " : ""}یہ ${aud} کے لیے ہے۔\n${td.details || "تفصیلات ایڈمن شامل کرے گا۔"}`);
  }
  if (/(tournament name|tournament ka naam|tournament)/.test(t)) {
    return pick(
      `${td.name ? "Tournament name is " + td.name + " (for " + (td.audience||"Club") + ")." : "Tournament name will be added by admin."}${td.details ? "\n" + td.details : ""}\nRegistration: 4P is ${reg4?"open":"closed"}, 2P is ${reg2?"open":"closed"}.\nOpen Tournament for Registration, Registered Teams, Schedule, Ranking, Rules and Prize.\nRegistration, Schedule, Ranking and Rules need no login; Registered Teams and Prize need Sign In.`,
      `${td.name ? "Tournament ka naam " + td.name + " hai." : "Tournament ka naam admin add karega."}\nTournament menu mein Registration, Registered Teams, Schedule, Ranking, Rules aur Prize hain.\nRegistration, Schedule, Ranking aur Rules bina login hain; Registered Teams aur Prize ke liye Sign In chahiye.`,
      "Tournament مینو میں Registration، Registered Teams، Schedule، Ranking، Rules اور Prize ہیں۔\nRegistered Teams اور Prize کے لیے Sign In چاہیے، باقی بغیر لاگ ان ہیں۔");
  }
  if (/(upload|video)/.test(t) || /(ویڈیو|اپلوڈ)/.test(raw)) {
    return pick(
      "Open Videos, add title and date. Ludo username/ID is optional.\nSelect the video, complete verification and tap Upload.\nIt stays private for admin review. Approved stays Hidden; public only after admin Show.",
      "Videos menu kholo, title aur date likho. Ludo username/ID optional hai.\nVideo select karo, verification complete karke Upload dabao.\nVideo private admin review mein jayegi. Approve ho kar bhi Hidden rahegi, admin Show kare to public hogi.",
      "Videos مینو کھولیں، عنوان اور تاریخ لکھیں۔ Ludo صارف نام/ID اختیاری ہے۔\nویڈیو منتخب کریں، تصدیق مکمل کر کے Upload دبائیں۔\nویڈیو ایڈمن جائزے میں رہے گی، منظور ہو کر بھی Hidden رہے گی، ایڈمن Show کرے تو عوامی ہوگی۔");
  }
  if (/(club code|club id|join club|club.*join|shamil|member|vip|non undo|welcome popup)/.test(t) || /(کلب)/.test(raw)) {
    return pick(
      "Club ID is 1644607 for 410 LUDO STAR CLUB.\nFirst visit welcome popup has JOIN CLUB button that opens Ludo Star, or use ID 1644607 in Ludo Star to join.\n410 NON UNDO VIP button shows only when admin adds the VIP link.",
      "410 LUDO STAR CLUB ki Club ID 1644607 hai.\nPehli bar welcome popup mein JOIN CLUB button Ludo Star kholta hai, ya Ludo Star mein ID 1644607 use karke join karo.\n410 NON UNDO VIP button tab dikhega jab admin VIP link add karega.",
      "410 LUDO STAR CLUB کی Club ID 1644607 ہے۔\nپہلی بار ویلکم پاپ اپ میں JOIN CLUB بٹن Ludo Star کھولتا ہے، یا Ludo Star میں ID 1644607 استعمال کریں۔");
  }
  if (/(announcement|spotlight|news|update)/.test(t)) {
    return pick("Announcements and Spotlight are on the Home page, posted by admin.\nCheck Home for the latest club update.", "Announcements aur Spotlight Home page par admin lagata hai.\nLatest club update ke liye Home check karo.", "اعلانات اور Spotlight ہوم پیج پر ایڈمن لگاتا ہے۔\nتازہ اپڈیٹ کے لیے Home چیک کریں۔");
  }
  if (/(snapchat|facebook|instagram|whatsapp|social|follow)/.test(t)) {
    return pick("Social links are on Home under Follow Us.\nOnly links switched on by admin are shown there.", "Social links Home page par Follow Us ke neeche hain.\nSirf wahi links dikhte hain jo admin ne on kiye hon.", "سوشل لنکس Home پر Follow Us کے نیچے ہیں۔\nصرف وہی لنکس دکھتے ہیں جو ایڈمن نے آن کیے ہوں۔");
  }
  if (/(theme|dark|light|white|black|sun|moon)/.test(t)) {
    return pick("Tap the sun/moon switch at the top to change dark and light theme.\nYour choice is saved on that browser.", "Upar sun/moon switch dabao, dark aur light theme change ho jayega.\nTumhari choice usi browser mein save rahegi.", "اوپر سورج/چاند سوئچ دبائیں، ڈارک اور لائٹ تھیم بدل جائے گی۔");
  }
  if (/(ticket|support|reply|jawab|status|live chat)/.test(t)) {
    return pick(
      "Ask right here in Support Us live chat and I will answer you myself.\nSupport ticket is on the Support page; I answer in the ticket too.\nWrite team name/serial or Player ID if your issue is about registration. Never share password or code.",
      "Yahi Support Us live chat mein poochho, main khud yahi jawab dunga, admin ka wait nahi karna.\nSupport ticket Support page par hai, wahan bhi main hi jawab dunga.\nRegistration masla ho to team name/serial ya Player ID likho. Password/code kabhi mat do.",
      "یہیں Support Us لائیو چیٹ میں پوچھیں، میں خود یہیں جواب دوں گا۔\nSupport ٹکٹ میں بھی میں ہی جواب دوں گا۔ پاس ورڈ/کوڈ کبھی نہ دیں۔");
  }
  if (/(website|web site|link|domain|menu|page.*(nahi|nhi|not|missing)|not opening|error)/.test(t)) {
    return pick(
      "Official website is https://www.410jdc.com with Home, Videos, Support and Tournament menus.\nRefresh once if old design shows. Missing menu means admin switched it off.\nStill failing? Send Support ticket with page name and exact error.",
      "Official website https://www.410jdc.com hai, menu Home, Videos, Support aur Tournament hain.\nPurana design dikhe to ek bar refresh karo. Menu missing ho to admin ne off kiya hoga.\nPhir bhi masla ho to page name aur exact error ke saath Support ticket bhejo.",
      "سرکاری ویب سائٹ https://www.410jdc.com ہے۔\nپرانا ڈیزائن دکھے تو ایک بار ریفریش کریں۔ پھر بھی مسئلہ ہو تو Support ٹکٹ بھیجیں۔");
  }
  return null;
}
async function supportContext(env, settings = {}) {
  let ctx = "";
  try {
    const td = settings["tournament.data"] || {};
    ctx += " CURRENT SITE DATA (fresh from admin settings, use only this, never invent): Tournament name=" + JSON.stringify(td.name || "not set yet") + " tournament details=" + JSON.stringify(td.details || "not set yet").slice(0,1200) + " tournament for (Club or VIP)=" + JSON.stringify(td.audience || "Club") + " prize=login-required-to-view (never disclose prize value in Support)" + " rules=" + JSON.stringify(td.rules || []).slice(0,1200) + " schedule=" + JSON.stringify(td.schedule || []).slice(0,1200) + " ranking=" + JSON.stringify(td.ranking || []).slice(0,1200) + ".";
    ctx += " Menus=" + JSON.stringify(typeof menuOf==="function"?menuOf(settings):{}) + " Club code=1644607 Registration open/closed: 4P=" + (settings["reg_4p_enabled"]!==false?"open":"closed") + " 2P=" + (settings["reg_2p_enabled"]!==false?"open":"closed") + ".";
    ctx += " Spotlight name=" + JSON.stringify(settings["spotlight.name"]||"") + " description=" + JSON.stringify(settings["spotlight.description"]||"") + ".";
    const socials={facebook:settings["social.facebook_on"]===false?"":settings["social.facebook"]||"",instagram:settings["social.instagram_on"]===false?"":settings["social.instagram"]||"",snapchat:settings["social.snapchat_on"]===false?"":settings["social.snapchat"]||"https://www.snapchat.com/add/jdc410official",whatsapp:settings["social.whatsapp_on"]===true?settings["social.whatsapp"]||"":""};
    ctx += " Socials shown on Home Follow Us=" + JSON.stringify(socials) + " (empty means not shown).";
    if (env.DB) {
      // Registered Teams are login-only: never put the teams list in Support context.
      try { const ann=(await env.DB.prepare("SELECT title,body FROM announcements WHERE is_active=1 ORDER BY sort_order ASC, created_at DESC LIMIT 5").all()).results||[]; ctx += " Announcements=" + JSON.stringify(ann).slice(0,800) + "."; } catch(e){}
    }
  } catch(e) {}
  return ctx;
}
function supportReplyOk(text, reply, settings = {}, history = []) {
  const t=String(text||"").toLowerCase(), r=String(reply||"");
  if (!r || r.split(/\n+/).filter(Boolean).length>4) return false;
  if (/[\u0900-\u097F]/.test(r)) return false;
  if (/thank you for your message|our team will (read|reply)|wait for the admin|admin will (check|reply)|save your ticket code/i.test(r)) return false;
  const roman=supportLang(text, history)==="ru";
  if (roman && /[\u0600-\u06FF]/.test(r)) return false;
  if (/[\u0600-\u06FF]/.test(text) && !/[\u0600-\u06FF]/.test(r)) return false;
  if (/(prize|inaam|gems)/.test(t)) {
    if (/\b\d+\s*(gems|rupees|rs|pkr|dollars?|sar|riyal)\b/i.test(r)) return false;
    if (!(settings["tournament.data"]||{}).prize) return /Prize/.test(r);
    return /Prize/.test(r);
  }
  return true;
}
function supportFactsFor(text) {
  // v94 speed: send only the FAQs that match the question (was: all ~10.5KB
  // every reply). Keyword overlap, top 6, always keep club/login basics.
  const words = new Set(String(text || "").toLowerCase().split(/[^a-z0-9]+/).filter((w) => w.length > 2));
  const allFacts = String(WEBSITE_FACTS).split("\n");
  const scored = allFacts.map((f, i) => {
    const low = f.toLowerCase(); let s = 0;
    for (const w of words) if (low.includes(w)) s++;
    return { f, i, s };
  }).sort((a, b) => b.s - a.s || a.i - b.i);
  const picked = scored.filter((x) => x.s > 0).slice(0, 6);
  const base = allFacts.slice(0, 2);
  const out = [...new Set([...base, ...picked.map((x) => x.f)])];
  return out.join("\n");
}
async function aiReply(env, userText, settings = {}, history = []) {
  // Fresh fetch on every Support reply: admin edits to tournament name/details,
  // Club/VIP type and 2P/4P switches are picked up immediately, never cached.
  if (env && env.DB && !settings["tournament.data"] && !settings["support.categories"]) { try { settings = await loadSettings(env); } catch(e) {} }
  const text = String(userText || "").slice(0, 2e3);
  if (isBlockedTopic(text)) return supportRefusal(text, history);
  const local = smartLocalReply(text, settings, history);
  const ctx = await supportContext(env, settings);
  const sys = "You are Support for 410 JUTT DON'T CARE (410 JUTTDONTCARE) Ludo Star club website https://www.410jdc.com. Answer ONLY from the Support FAQs/knowledge and CURRENT SITE DATA below. If the question is not about this website or its club, reply only that Support helps with website information. For club or VIP joining questions, never invent a link. Do not add any word, step, date, prize, schedule, rule, ranking, link or detail that is not there. You control Support yourself: always give the full answer yourself right here. Never tell the visitor to wait for an admin, never mention ticket code in live chat, never say our team will reply. If the exact answer is not in the data, ask one clear question in the visitor language and explain the closest helpful step. If visitor says samajh nahi ai / muja smjao / explain, re-explain your previous answer in easier words, step by step, using the conversation history. Maximum 6 short lines, one step per line, clear and direct. Keep menu/field names exact English: Home, Club, VIP, Tournament, Videos, Support, Info, Registration, Registered Teams, Schedule, Ranking, Rules, Prize, Sign In, Create Account, Forgot Password, Admin Panel, Manage Admins, Club Name, Club Code, Club Level, Team Name, VIP Group Name, Country, Player 1-4 / Player 1-2, ID Name, Player ID, Register Team, Upload, Follow Us, Announcements, Spotlight.\nLANGUAGE: Reply in visitor language and script only. Roman Urdu question = simple easy Roman Urdu (kholo, pehle, likho, choose karo, dabao, hai, nahi, abhi, optional hai), no fancy/rare words, no Urdu script, no Hindi/Devanagari. Urdu script question = Urdu script reply. English question = English. Other language = same language if possible.\nKEY RULES: Tournament name, details, Club/VIP type and 2P/4P open state come only from CURRENT SITE DATA (fresh admin settings) — if admin edited them, the new values are the truth. Club ID 1644607, welcome popup JOIN CLUB, VIP button hidden until link added. Login only for Registered Teams + Prize; registration guest allowed. 4P/2P fields and open/closed from FAQs + CURRENT SITE DATA. Duplicate Player ID blocked across 2P/4P, same name allowed, duplicate 4P Club Code blocked. Prize value never disclose in Support; not set = not announced yet. Schedule/Ranking/Rules empty = not added/scheduled yet, never invent. Video private review, approved Hidden, admin Show = public. Admin by account approval only, no admin link/password. Roles Owner > Super Admin (yellow badge, Owner level access, can never remove Owner) > Admin (Admin Panel only, no Manage Admins/menu/welcome). Owner or Super Admin approves in Manage Admins, Admin Panel in Profile after approval. Never internal/backend/code/hosting/password/token/personal/admin private data, never ask password/code, never list teams/player IDs to guest, never claim admin approved/resolved/done.\nSupport FAQs/knowledge (internal, do not say FAQ):\n" + supportFactsFor(text) + ctx;
  const histMsgs = (Array.isArray(history) ? history : []).slice(-8).map((h) => ({
    role: (h.sender === "ai" || h.role === "assistant") ? "assistant" : "user",
    content: String(h.body || h.content || "").slice(0, 600)
  })).filter((m) => m.content.trim());
  // 1) OpenAI first (Umair: web Support OpenAI par)
  if (env.OPENAI_API_KEY && String(env.OPENAI_API_KEY).trim()) {
    try {
      const res = await fetch("https://api.openai.com/v1/chat/completions", {
        method: "POST",
        headers: { "content-type": "application/json", authorization: `Bearer ${String(env.OPENAI_API_KEY).trim()}` },
        body: JSON.stringify({ model: env.OPENAI_MODEL || "gpt-5.4-mini", max_tokens: 700, reasoning_effort: "low", messages: [{role:"system",content:sys}, ...histMsgs, {role:"user",content:text}] }),
        signal: AbortSignal.timeout(12e3)
      });
      if (res.ok) {
        const data = await res.json();
        const reply = data?.choices?.[0]?.message?.content?.trim();
        const clean=reply?reply.split(/\n+/).filter(Boolean).slice(0,6).join("\n").slice(0,1200):""; if (clean && supportReplyOk(text,clean,settings,history)) return clean;
      }
    } catch(e) {}
  }
  // 2) Cloudflare fallback
  if (env.AI) {
    try {
      const r = await Promise.race([env.AI.run("@cf/zai-org/glm-4.7-flash", { messages:[{role:"system",content:sys}, ...histMsgs, {role:"user",content:text}], max_tokens:700 }), new Promise((_, rej) => setTimeout(() => rej(new Error("cf_timeout")), 8e3))]);
      const reply = String((r&&r.response)||(r&&r.result&&r.result.response)||(r&&r.choices&&r.choices[0]&&r.choices[0].message&&(r.choices[0].message.content||r.choices[0].message.reasoning_content||r.choices[0].text||""))||(r&&r.output_text)||"").trim();
      const clean=reply?reply.split(/\n+/).filter(Boolean).slice(0,6).join("\n").slice(0,1200):""; if (clean && supportReplyOk(text,clean,settings,history)) return clean;
    } catch(e) {}
  }
  // 3) Local specific
  return local || supportFallback(text, history);
}

// worker/src/b2.js
var enc2 = new TextEncoder();
var cachedKey = null;
async function signingKey(secret, date, region) {
  if (cachedKey && cachedKey.date === date && cachedKey.secret === secret && cachedKey.region === region) {
    return cachedKey.keyBytes;
  }
  let k = await hmacBytes(enc2.encode("AWS4" + secret), date);
  k = await hmacBytes(k, region);
  k = await hmacBytes(k, "s3");
  k = await hmacBytes(k, "aws4_request");
  cachedKey = { date, secret, region, keyBytes: k };
  return k;
}
var amzDate = (d = /* @__PURE__ */ new Date()) => d.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
var uriEncode = (s, encodeSlash = true) => encodeURIComponent(s).replace(/[!*'()]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase()).replace(/%2F/g, encodeSlash ? "%2F" : "/");
function b2Config(env) {
  const endpoint = String(env.B2_ENDPOINT || "").trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "");
  let region = String(env.B2_REGION || "").trim();
  const m = /^s3\.([a-z0-9-]+)\.backblazeb2\.com$/.exec(endpoint);
  if (m) region = m[1];
  return {
    endpoint,
    region,
    bucket: String(env.B2_BUCKET || "").trim(),
    keyId: String(env.B2_KEY_ID || "").trim(),
    secret: String(env.B2_APPLICATION_KEY || "").trim()
  };
}
var B2Error = class extends Error {
  constructor(status, code, message) {
    super(`B2 error ${status}${code ? " " + code : ""}`);
    this.status = status;
    this.code = code || "";
    this.b2Message = message || "";
  }
};
async function b2ErrorFrom(res) {
  let code = "";
  let message = "";
  try {
    const text = await res.text();
    code = (/<Code>([^<]+)<\/Code>/.exec(text) || [])[1] || "";
    message = (/<Message>([^<]+)<\/Message>/.exec(text) || [])[1] || "";
  } catch {
  }
  return new B2Error(res.status, code, message.slice(0, 200));
}
var b2Host = (cfg) => `${cfg.bucket}.${cfg.endpoint}`;
var b2Url = (cfg, key) => `https://${b2Host(cfg)}/${uriEncode(key, false)}`;
async function presign(cfg, method, key, expiresSec, signedHeaders = {}) {
  const now = /* @__PURE__ */ new Date();
  const date = amzDate(now).slice(0, 8);
  const stamp = amzDate(now);
  const scope = `${date}/${cfg.region}/s3/aws4_request`;
  const headers = { host: b2Host(cfg), ...signedHeaders };
  const signedNames = Object.keys(headers).map((h) => h.toLowerCase()).sort();
  const canonicalHeaders = signedNames.map((h) => `${h}:${String(headers[h] ?? headers[Object.keys(headers).find((k) => k.toLowerCase() === h)]).trim()}
`).join("");
  const query = new URLSearchParams({
    "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
    "X-Amz-Credential": `${cfg.keyId}/${scope}`,
    "X-Amz-Date": stamp,
    "X-Amz-Expires": String(expiresSec),
    "X-Amz-SignedHeaders": signedNames.join(";")
  });
  const canonicalQuery = [...query.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => `${uriEncode(k)}=${uriEncode(v)}`).join("&");
  const canonicalRequest = [method, "/" + uriEncode(key, false), canonicalQuery, canonicalHeaders, signedNames.join(";"), "UNSIGNED-PAYLOAD"].join("\n");
  const stringToSign = ["AWS4-HMAC-SHA256", stamp, scope, await sha256Hex(canonicalRequest)].join("\n");
  const keyBytes = await signingKey(cfg.secret, date, cfg.region);
  const signature = hex(await hmacBytes(keyBytes, stringToSign));
  return `${b2Url(cfg, key)}?${canonicalQuery}&X-Amz-Signature=${signature}`;
}
async function b2Request(cfg, method, key, { headers = {}, query = "", body = void 0, payloadHash = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" } = {}) {
  const now = /* @__PURE__ */ new Date();
  const date = amzDate(now).slice(0, 8);
  const stamp = amzDate(now);
  const scope = `${date}/${cfg.region}/s3/aws4_request`;
  const allHeaders = { host: b2Host(cfg), "x-amz-content-sha256": payloadHash, "x-amz-date": stamp, ...headers };
  const signedNames = [
    "host",
    "x-amz-content-sha256",
    "x-amz-date",
    ...headers["x-amz-copy-source"] ? ["x-amz-copy-source"] : []
  ].sort();
  const lower = Object.fromEntries(Object.entries(allHeaders).map(([k, v]) => [k.toLowerCase(), v]));
  const canonicalHeaders = signedNames.map((h) => `${h}:${String(lower[h]).trim()}
`).join("");
  const canonicalRequest = [method, "/" + uriEncode(key, false), query, canonicalHeaders, signedNames.join(";"), payloadHash].join("\n");
  const stringToSign = ["AWS4-HMAC-SHA256", stamp, scope, await sha256Hex(canonicalRequest)].join("\n");
  const keyBytes = await signingKey(cfg.secret, date, cfg.region);
  const signature = hex(await hmacBytes(keyBytes, stringToSign));
  const authorization = `AWS4-HMAC-SHA256 Credential=${cfg.keyId}/${scope}, SignedHeaders=${signedNames.join(";")}, Signature=${signature}`;
  const url = b2Url(cfg, key) + (query ? "?" + query : "");
  const init = { method, headers: { ...allHeaders, authorization }, body };
  if (body instanceof ReadableStream) init.duplex = "half";
  return fetch(url, init);
}
async function b2Head(cfg, key) {
  const res = await b2Request(cfg, "HEAD", key);
  if (res.status === 404) return null;
  if (!res.ok) throw new B2Error(res.status, "", `HEAD ${key} failed`);
  return {
    size: Number(res.headers.get("content-length")),
    contentType: res.headers.get("content-type"),
    etag: (res.headers.get("etag") || "").replace(/"/g, "")
  };
}
async function b2GetRange(cfg, key, start, end) {
  const res = await b2Request(cfg, "GET", key, { headers: { range: `bytes=${start}-${end}` } });
  if (!res.ok && res.status !== 206) throw await b2ErrorFrom(res);
  return res;
}
async function b2Copy(cfg, fromKey, toKey) {
  const res = await b2Request(cfg, "PUT", toKey, {
    headers: { "x-amz-copy-source": `/${cfg.bucket}/${uriEncode(fromKey, false)}` }
  });
  const text = await res.text();
  if (!res.ok || text.includes("<Error>")) {
    const code = (/<Code>([^<]+)<\/Code>/.exec(text) || [])[1] || "";
    const msg = (/<Message>([^<]+)<\/Message>/.exec(text) || [])[1] || "";
    throw new B2Error(res.status, code, msg || `copy ${fromKey} failed`);
  }
  const etagMatch = /<ETag>"?([^"<]+)"?<\/ETag>/.exec(text);
  return { etag: etagMatch ? etagMatch[1] : null };
}
async function b2Delete(cfg, key) {
  const res = await b2Request(cfg, "DELETE", key);
  if (!res.ok && res.status !== 404) throw await b2ErrorFrom(res);
}
async function b2PutStream(cfg, key, body, contentType, contentLength) {
  const bytes = body instanceof Uint8Array ? body : new Uint8Array(body);
  const payloadHash = hex(await crypto.subtle.digest("SHA-256", bytes));
  const res = await b2Request(cfg, "PUT", key, {
    headers: { "content-type": contentType },
    body: bytes,
    payloadHash
  });
  if (!res.ok) throw await b2ErrorFrom(res);
  return res;
}

// worker/src/auth.js
var enc3 = new TextEncoder();
function parseCookies(request) {
  const out = {};
  for (const part of (request.headers.get("cookie") || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0) out[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return out;
}
// v80: no separate admin-password session. Admin access is tied to the
// signed-in user account (owner super admin + owner-approved admins).
var clearCookies = [
  "jdc_session=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0",
  "jdc_csrf=; Secure; SameSite=Lax; Path=/; Max-Age=0"
];
// v98: fail closed when SESSION_SECRET is missing/short. Never sign
// sessions or email codes with an "undefined"/weak key. Public/guest
// paths treat the visitor as signed out (readUserSession -> null);
// auth endpoints return a generic 503 instead.
var sessionSecretOk = (env) => typeof (env && env.SESSION_SECRET) === "string" && env.SESSION_SECRET.length >= 32;
var authUnavailable = () => err(503, "auth_unavailable", "Sign-in is temporarily unavailable. Please try again later.");
var PASSWORD_MAX = 128;
var passwordTooLong = (pw) => typeof pw === "string" && pw.length > PASSWORD_MAX;
var passwordTooLongErr = () => err(400, "password_too_long", "Password must be at most 128 characters.");
async function hashUserPassword(password) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const key = await crypto.subtle.importKey("raw", enc3.encode(password), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: 4e4 }, key, 256);
  return `pbkdf2-sha256$40000$${b64url(salt)}$${b64url(bits)}`;
}
// v98: fixed dummy hash so unknown usernames run the same PBKDF2 work
// as a wrong password (closes the login timing side-channel).
var DUMMY_PASSWORD_HASH = "pbkdf2-sha256$40000$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
async function verifyUserPassword(password, stored) {
  const parts = String(stored || "").split("$");
  if (parts.length !== 4 || parts[0] !== "pbkdf2-sha256") return false;
  const iterations = Number(parts[1]);
  if (!iterations || iterations > 1e5) return false;
  const salt = b64urlDecode(parts[2]);
  const key = await crypto.subtle.importKey("raw", enc3.encode(password), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations }, key, 256);
  return timingSafeEqual(b64url(bits), parts[3]);
}
async function makeUserSession(env, user) {
  if (!sessionSecretOk(env)) throw new Error("auth_unavailable");
  const payload = b64url(enc3.encode(JSON.stringify({
    sub: "user",
    uid: user.id,
    username: user.username,
    iat: nowSec(),
    exp: nowSec() + 7 * 86400,
    ver: user.session_version
  })));
  const sig = await hmacHex(env.SESSION_SECRET, "user:" + payload);
  return `${payload}.${sig}`;
}
async function readUserSession(env, token) {
  if (!sessionSecretOk(env)) return null;
  if (!token || !token.includes(".")) return null;
  const [payload, sig] = token.split(".");
  const expected = await hmacHex(env.SESSION_SECRET, "user:" + payload);
  if (!timingSafeEqual(sig, expected)) return null;
  let data;
  try {
    data = JSON.parse(new TextDecoder().decode(b64urlDecode(payload)));
  } catch {
    return null;
  }
  if (data.sub !== "user" || data.exp < nowSec()) return null;
  return data;
}
var userCookie = (token) => `jdc_user=${token}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=${7 * 86400}`;
var clearUserCookie = "jdc_user=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0";

// worker/src/index.js
var NO_STORE = { "cache-control": "no-store" };
var MSG = {
  dailyUpload: "Today's upload limit has been reached. Please try again tomorrow.",
  ipUpload: "You have reached today's upload limit. Please try again tomorrow.",
  storageFull: "Video storage is currently full. Please try again later.",
  wrongType: "Only MP4, WebM or MOV videos are allowed.",
  uploadsClosed: "Video uploads are currently closed.",
  ticketLimit: "Today's support limit has been reached. Please try again tomorrow.",
  supportClosed: "Support is currently closed.",
  mediaBudget: "Videos are temporarily unavailable. Please try again tomorrow."
};
async function loadSettings(env) {
  const { results } = await env.DB.prepare("SELECT key, value_json, is_public FROM site_settings").all();
  const map = {};
  for (const r of results) {
    try {
      map[r.key] = JSON.parse(r.value_json);
    } catch {
      map[r.key] = null;
    }
  }
  return map;
}
var menuOf = (s) => ({
  home: s["menu.home"] !== false,
  videos: s["menu.videos"] !== false,
  support: s["menu.support"] !== false,
  tournament: s["menu.tournament"] !== false,
  club: s["menu.club"] !== false,
  vip: s["menu.vip"] !== false,
  info: s["menu.info"] !== false
});
// v100: Club and VIP pages are completely separate. Club settings use
// club.* keys only, VIP settings use vip.* keys only; neither page reads
// the other page's text.
var pageText = (v, d) => typeof v === "string" && v.trim() ? v : d;
var clubPageOf = (s) => ({
  title: pageText(s["club.title"], "Club"),
  description: pageText(s["club.description"], "410 JUTT DON'T CARE is our official Ludo Star club. Clubs in Ludo Star let players join a community to chat, send voice notes, play together and make new friends. To join, open Ludo Star, go to the Club lobby, tap Join and enter Club ID 1644607 — or tap the Join Club button below."),
  name: pageText(s["club.name"], "410 JUTT DONT CARE"),
  code: pageText(s["club.code"], pageText(s["site.club_code"], "1644607")),
  join_instructions: pageText(s["club.join_instructions"], "Use the club code in Ludo Star to find and join the club."),
  join_link: (typeof s["club.join_link"] === "string" && s["club.join_link"].trim()) ? s["club.join_link"].trim() : "https://ludostar.sng.link/Ee5jt/01ir/r_6007a361c4"
});
var vipPageOf = (s) => ({
  title: pageText(s["vip.title"], "VIP"),
  description: pageText(s["vip.description"], "410 NON UNDO VIP is our exclusive Messenger group where non-undo games are played. In non-undo play, once a move is made it cannot be taken back — every move counts. Play happens inside the Messenger group, so join the group to take part."),
  benefits: typeof s["vip.benefits"] === "string" ? s["vip.benefits"] : "",
  join_instructions: typeof s["vip.join_instructions"] === "string" ? s["vip.join_instructions"] : "",
  join_link: typeof s["vip.join_link"] === "string" ? s["vip.join_link"].trim() : ""
});
// v83 owner controls (v90: Owner + Super Admin): Menu On/Off + Welcome Card.
// Card HTML/CSS live in site_settings (DB), so they edit them in
// Admin and visitors get the new card immediately — no redeploy needed.
// Empty html/css = built-in default card in index.html.
var welcomeOf = (s) => ({
  enabled: s["welcome.enabled"] !== false,
  html: typeof s["welcome.html"] === "string" ? s["welcome.html"] : "",
  css: typeof s["welcome.css"] === "string" ? s["welcome.css"] : "",
  revision: Number(s["welcome.revision"]) || 0
});
function decodeHtmlEntities(text) {
  let out = String(text || "");
  for (let i = 0; i < 3; i++) {
    const next = out
      .replace(/&#x([0-9a-f]+);?/gi, (m, h) => { const n = parseInt(h, 16); return n > 0 && n < 0x110000 ? String.fromCodePoint(n) : ""; })
      .replace(/&#(\d+);?/g, (m, d) => { const n = Number(d); return n > 0 && n < 0x110000 ? String.fromCodePoint(n) : ""; })
      .replace(/&Tab;/gi, "\t").replace(/&NewLine;/gi, "\n").replace(/&colon;/gi, ":")
      .replace(/&sol;/gi, "/").replace(/&bsol;/gi, "\\").replace(/&quot;/gi, '"')
      .replace(/&apos;/gi, "'").replace(/&lt;/gi, "<").replace(/&gt;/gi, ">").replace(/&amp;/gi, "&");
    if (next === out) break;
    out = next;
  }
  return out;
}
function validateWelcomeCode(html, css) {
  if (typeof html !== "string" || typeof css !== "string") return "Welcome card code must be text.";
  if (html.length > 30000 || css.length > 30000) return "Welcome card code is too long (max 30000 characters each).";
  // Owner/Super-Admin editor, but pasted code must never run script on
  // visitors. Decode entities first so &#106;avascript:, java&Tab;script:
  // and data:text/html cannot slip past a plain text check.
  const decodedHtml = decodeHtmlEntities(html);
  const compactHtml = decodedHtml.replace(/[\u0000-\u0020\u007f]/g, "");
  if (/<\s*(script|iframe|object|embed|base|meta|link|form|svg|math|animate|set|use)\b/i.test(decodedHtml)) return "Script/iframe/form tags are not allowed in the welcome card. HTML and CSS only.";
  if (/\son\w+\s*=/i.test(decodedHtml) || /javascript:/i.test(compactHtml) || /vbscript:/i.test(compactHtml) || /data:text\/html/i.test(compactHtml)) return "Event handlers and javascript: links are not allowed in the welcome card.";
  // URL attributes are allowlist-only: https://, a same-page #anchor, or a
  // same-site /path (never protocol-relative //host).
  const urlAttr = /\b(?:href|src|xlink:href|action|formaction|poster|background|cite|data)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi;
  for (const m of decodedHtml.matchAll(urlAttr)) {
    const value = String(m[1] ?? m[2] ?? m[3] ?? "").replace(/[\u0000-\u0020\u007f]/g, "");
    if (!value) continue;
    if (!(/^https:\/\//i.test(value) || value.startsWith("#") || (value.startsWith("/") && !value.startsWith("//")))) {
      return "Only https links are allowed in the welcome card.";
    }
  }
  if (/\bsrcset\s*=/i.test(decodedHtml)) return "srcset is not allowed in the welcome card.";
  const decodedCss = decodeHtmlEntities(css);
  const compactCss = decodedCss.replace(/[\u0000-\u0020\u007f]/g, "");
  if (/<\/style|expression\(|javascript:|vbscript:|data:text\/html|@import|behavior:|-moz-binding/i.test(compactCss)) return "That CSS is not allowed in the welcome card.";
  for (const m of decodedCss.matchAll(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\)/gi)) {
    const value = String(m[1] ?? m[2] ?? m[3] ?? "").replace(/[\u0000-\u0020\u007f]/g, "");
    if (value && !(/^https:\/\//i.test(value) || (value.startsWith("/") && !value.startsWith("//")))) return "Only https URLs are allowed in welcome card CSS.";
  }
  return null;
}
async function publicWelcome(env) {
  const s = await loadSettings(env);
  return json({ welcome: welcomeOf(s) }, 200, NO_STORE);
}
async function adminWelcomeGet(env, settings, auth) {
  const denied = requireSuperAdmin(auth);
  if (denied) return denied;
  return json({ welcome: welcomeOf(settings) }, 200, NO_STORE);
}
async function adminWelcomePut(env, request, settings, auth) {
  const denied = requireSuperAdmin(auth);
  if (denied) return denied;
  const body = await bodyJson(request);
  const reset = body.reset === true;
  const html = reset ? "" : String(body.html ?? "");
  const css = reset ? "" : String(body.css ?? "");
  const bad = validateWelcomeCode(html, css);
  if (bad) return err(400, "invalid_welcome_code", bad);
  const enabled = body.enabled !== false;
  const revision = (Number(settings["welcome.revision"]) || 0) + 1;
  await setSetting(env, "welcome.enabled", enabled, true);
  await setSetting(env, "welcome.html", html, true);
  await setSetting(env, "welcome.css", css, true);
  await setSetting(env, "welcome.revision", revision, true);
  await bumpSettingsVersion(env, settings);
  await activity(env, "welcome_card_updated", "welcome", null, null, null, { revision, enabled, custom: !!(html || css), reset });
  return json({ welcome: { enabled, html, css, revision } }, 200, NO_STORE);
}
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
     ON CONFLICT(key) DO UPDATE SET value_json = ?2, updated_at = ?4`
  ).bind(key, JSON.stringify(value), isPublic ? 1 : 0, nowSec()).run();
}
async function bumpSettingsVersion(env, s) {
  await setSetting(env, "settings_version", (Number(s["settings_version"]) || 1) + 1, true);
}
async function reserveCounter(env, day, kind, scope, cap, amount = 1) {
  if (amount > cap) return false;
  const row = await env.DB.prepare(
    `INSERT INTO usage_counters (day, kind, scope, count) VALUES (?1, ?2, ?3, ?4)
     ON CONFLICT(day, kind, scope) DO UPDATE SET count = count + ?4 WHERE count + ?4 <= ?5
     RETURNING count`
  ).bind(day, kind, scope, amount, cap).first();
  return !!row;
}
async function releaseCounter(env, day, kind, scope, amount = 1) {
  await env.DB.prepare(
    "UPDATE usage_counters SET count = MAX(0, count - ?4) WHERE day = ?1 AND kind = ?2 AND scope = ?3"
  ).bind(day, kind, scope, amount).run();
}
async function counterValue(env, day, kind, scope) {
  const row = await env.DB.prepare(
    "SELECT count FROM usage_counters WHERE day = ?1 AND kind = ?2 AND scope = ?3"
  ).bind(day, kind, scope).first();
  return row ? row.count : 0;
}
async function activity(env, action, targetType = null, targetId = null, before = null, after = null, detail = null) {
  await env.DB.prepare(
    `INSERT INTO admin_activity (id, action, target_type, target_id, before_status, after_status, detail_json, created_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)`
  ).bind(uuid(), action, targetType, targetId, before, after, detail ? JSON.stringify(detail) : null, nowSec()).run();
}
// v99: login logs, readable only by Owner/Super Admin via
// /api/admin/activity. City/country come silently from Cloudflare's
// request.cf; no exact location, no GPS and no raw IP is stored.
// Logging must never break sign-in, so failures are swallowed.
async function ensureLoginLogs(env) {
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS login_logs (id TEXT PRIMARY KEY, username TEXT, result TEXT, method TEXT, city TEXT, country TEXT, created_at INTEGER)").run();
}
async function recordLoginLog(env, request, username, result, method) {
  try {
    await ensureLoginLogs(env);
    const cf = (request && request.cf) || {};
    const now = nowSec();
    await env.DB.prepare(
      "INSERT INTO login_logs (id, username, result, method, city, country, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)"
    ).bind(uuid(), cleanStr(username, 80) || "Unknown",
      result === "success" ? "success" : "failed",
      ["password", "google", "facebook", "password_lock", "password_code"].includes(method) ? method : "password",
      cleanStr(cf.city, 80) || "Unknown",
      cleanStr(cf.country, 80) || "Unknown", now).run();
    // Retention: drop logs older than 90 days and keep at most the
    // newest 1000 rows, so failed/rate-limited attempts cannot grow
    // the table without bound.
    await env.DB.prepare("DELETE FROM login_logs WHERE created_at < ?1").bind(now - 90 * 86400).run();
    await env.DB.prepare(
      "DELETE FROM login_logs WHERE rowid NOT IN (SELECT rowid FROM login_logs ORDER BY created_at DESC, rowid DESC LIMIT 1000)"
    ).run();
  } catch {
  }
}
async function bodyJson(request) {
  try {
    return await request.json();
  } catch {
    return {};
  }
}
function clientIp(request) {
  return request.headers.get("cf-connecting-ip") || (request.headers.get("x-forwarded-for") || "").split(",")[0].trim() || "unknown";
}
var ipScope = (env, request) => hmacHex(env.IP_HASH_SALT || "", clientIp(request));
// Local-only bypass: TURNSTILE_DISABLED=1 with no secret (never set in
// production; with a secret present the captcha always runs).
var turnstileBypassed = (env) => env.TURNSTILE_DISABLED === "1" && !env.TURNSTILE_SECRET;
async function verifyTurnstile(env, request, token, action) {
  if (turnstileBypassed(env)) return { ok: true };
  if (!env.TURNSTILE_SECRET) return { ok: false, reason: "Verification is not set up on this site yet. Please contact the admin." };
  if (!token) return { ok: false, reason: action === "upload" ? "Please complete the verification first, then upload again." : "Please complete the verification first, then try again." };
  const form = new FormData();
  form.append("secret", String(env.TURNSTILE_SECRET).trim());
  form.append("response", token);
  form.append("remoteip", clientIp(request));
  let data = {};
  try {
    const res = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body: form });
    data = await res.json().catch(() => ({}));
  } catch {
    return { ok: false, reason: "Verification service could not be reached. Please try again." };
  }
  if (data.success) return { ok: true };
  const codes = (data["error-codes"] || []).join(",");
  try {
    await activity(env, "turnstile_failed", "route", action || "", null, null, `codes=${codes || "none"} hostname=${data.hostname || ""}`);
  } catch {
  }
  if (codes.includes("timeout-or-duplicate")) return { ok: false, reason: action === "upload" ? "Verification expired. Please complete it again and upload." : "Verification expired. Please complete it again and try again." };
  if (codes.includes("invalid-input-secret") || codes.includes("missing-input-secret")) return { ok: false, reason: "Verification is not set up correctly on this site. Please contact the admin." };
  if (codes.includes("invalid-input-response") || codes.includes("missing-input-response")) return { ok: false, reason: action === "upload" ? "Verification was not accepted. Please refresh the page, complete verification, and upload again." : "Verification was not accepted. Please complete the verification again and try again." };
  return { ok: false, reason: `Verification failed (${codes || "unknown"}). Please refresh the page and try again.` };
}
var uploadSessionKey = (env) => sessionSecretOk(env) ? env.SESSION_SECRET : (typeof env.TICKET_PEPPER === "string" && env.TICKET_PEPPER.length >= 32 ? env.TICKET_PEPPER : null);
async function makeUploadSession(env, request) {
  const exp = nowSec() + 2 * 3600;
  const payload = `${exp}.${await ipScope(env, request)}`;
  const key = uploadSessionKey(env); if (!key) throw new Error("auth_unavailable");
  const sig = await hmacHex(key, "upload-session:" + payload);
  return `${payload}.${sig}`;
}
async function validUploadSession(env, request, token) {
  const parts = String(token || "").split(".");
  if (parts.length !== 3) return false;
  const [exp, scope, sig] = parts;
  if (Number(exp) < nowSec()) return false;
  if (scope !== await ipScope(env, request)) return false;
  const key = uploadSessionKey(env); if (!key) return false;
  const expected = await hmacHex(key, `upload-session:${exp}.${scope}`);
  return timingSafeEqual(sig, expected);
}
async function cleanupExpiredUploads(env, limit = 5) {
  const cfg = b2Config(env);
  const { results } = await env.DB.prepare(
    "SELECT * FROM videos WHERE status = 'uploading' AND upload_expires_at < ?1 LIMIT ?2"
  ).bind(nowSec(), limit).all();
  let removed = 0;
  for (const v of results) {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes"
    ).bind(v.id).first();
    if (!del) continue;
    await env.DB.prepare(
      "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
    ).bind(del.size_bytes).run();
    if (v.incomplete_key) {
      try {
        await b2Delete(cfg, v.incomplete_key);
      } catch {
      }
    }
    await releaseUploadCounters(env, v);
    removed++;
  }
  return removed;
}
async function ensureTeamsTable(env) {
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS tournament_teams (id TEXT PRIMARY KEY, serial INTEGER NOT NULL UNIQUE, club_name TEXT NOT NULL, club_code TEXT NOT NULL, club_level TEXT, country TEXT, players_json TEXT NOT NULL, edit_code_hash TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)`).run();
  for (const col of ["owner_user_id TEXT", "edit_count INTEGER NOT NULL DEFAULT 0", "vip_group TEXT", "player_count INTEGER NOT NULL DEFAULT 4"]) {
    try {
      await env.DB.prepare(`ALTER TABLE tournament_teams ADD COLUMN ${col}`).run();
    } catch {
    }
  }
  await env.DB.prepare("CREATE UNIQUE INDEX IF NOT EXISTS tournament_teams_owner ON tournament_teams (owner_user_id) WHERE owner_user_id IS NOT NULL").run();
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS tournament_team_history (id TEXT PRIMARY KEY, team_id TEXT NOT NULL, snapshot_json TEXT NOT NULL, edited_by TEXT NOT NULL, created_at INTEGER NOT NULL)").run();
}
function safePlayers(text) {
  try {
    const p = JSON.parse(text || "[]");
    return Array.isArray(p) ? p : [];
  } catch {
    return [];
  }
}
var teamView = (r) => { const players = safePlayers(r.players_json); const count = Number(r.player_count) === 2 || Number(r.player_count) === 4 ? Number(r.player_count) : (players.length === 2 ? 2 : 4); return { serial: r.serial, name: r.club_name, code: r.club_code, level: r.club_level, country: r.country, vip_group: r.vip_group || "", player_count: count, mode: count + "P", players, created_at: r.created_at }; };
async function listTeams(env) {
  await ensureTeamsTable(env);
  const { results } = await env.DB.prepare("SELECT * FROM tournament_teams ORDER BY serial ASC").all();
  return results.map(teamView);
}
var idKey = (v) => String(v ?? "").toLowerCase().replace(/\s+/g, "");
function teamSizeOf(b) {
  const raw = b && (b.player_count ?? b.size ?? b.mode);
  if (raw === undefined || raw === null || raw === "") {
    const n = Array.isArray(b && b.players) ? b.players.length : 4;
    return n === 2 ? 2 : 4;
  }
  const s = String(raw).trim().toUpperCase().replace(/\s+/g, "");
  if (s === "2" || s === "2P" || s === "2PLAYERS") return 2;
  if (s === "4" || s === "4P" || s === "4PLAYERS") return 4;
  return 0;
}
function readTeam(b) {
  b = b || {};
  const text = (v, max) => cleanStr(v, max);
  const size = teamSizeOf(b);
  if (!size) return { error: err(400, "invalid_team_size", "Please choose 2 Players (2P) or 4 Players (4P).") };
  const players = (Array.isArray(b.players) ? b.players.slice(0, size) : []).map((p) => ({ name: text(p && p.name, 60), code: text(p && (p.code ?? p.player_id), 30) }));
  const team = { club: text(b.club ?? b.team_name ?? b.name, 80), code: size === 4 ? text(b.code, 30) : "", level: size === 4 ? text(b.level, 30) : "", country: text(b.country, 60), vip_group: size === 2 ? text(b.vip_group, 80) : text(b.vip_group, 80), player_count: size, mode: size + "P", players };
  if (!idKey(team.club)) return { error: err(400, "invalid_team", size === 2 ? "Team Name is required." : "Club name is required.") };
  if (size === 4 && !idKey(team.code)) return { error: err(400, "invalid_team", "Club code is required for 4P registration.") };
  if (players.length !== size || players.some((p) => !p.name || !idKey(p.code))) return { error: err(400, "invalid_players", `Please enter the ID Name and Player ID for all ${size} players.`) };
  // Duplicate Player ID blocked within the team; same ID Name is allowed.
  if (new Set(players.map((p) => idKey(p.code))).size !== size) return { error: err(400, "duplicate_player", "The same Player ID cannot be used twice in one team.") };
  return { team };
}
var regEnabled = (s, size) => size === 2 ? s["reg_2p_enabled"] !== false : s["reg_4p_enabled"] !== false;
var SQL_KEY = (x) => `replace(lower(${x}), ' ', '')`;
// True when another team (2P or 4P) already uses this club code (?1, 4P only;
// empty code never conflicts, so 2P teams do not block each other) or any of
// the Player IDs (?2..?5, padded with '' for 2P). ?6 = id of the team being saved.
// Player IDs are checked against every player of every other team, any size.
var TEAM_CONFLICT = `EXISTS (SELECT 1 FROM tournament_teams t WHERE t.id <> ?6 AND ((?1 <> '' AND ${SQL_KEY("t.club_code")} = ?1) OR EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(t.players_json) THEN t.players_json ELSE '[]' END) p WHERE ${SQL_KEY("json_extract(p.value, '$.code')")} <> '' AND ${SQL_KEY("json_extract(p.value, '$.code')")} IN (?2, ?3, ?4, ?5))))`;
var teamKeys = (team, id) => [idKey(team.code), ...[...team.players.map((p) => idKey(p.code)), "", "", "", ""].slice(0, 4), id];
var alreadyRegistered = () => err(409, "already_registered", "Already registered: this club code or Player ID belongs to another team.");
// v90 role hierarchy: Owner (imzoami@gmail.com, top, can never be
// removed/demoted by anyone) > Super Admin (is_super_admin column, owner
// level access except removing the Owner) > Admin (is_admin column,
// Admin Panel only) > User. Role is re-read from DB on every request
// (currentUser), so a role change applies immediately.
var OWNER_EMAIL = "imzoami@gmail.com";
var isOwnerUser = (user) => !!user && String(user.email || "").trim().toLowerCase() === OWNER_EMAIL;
var isSuperAdminUser = (user) => !!user && !isOwnerUser(user) && Number(user.is_super_admin) === 1;
var canManageAdmins = (user) => isOwnerUser(user) || isSuperAdminUser(user);
var isAdminUser = (user) => canManageAdmins(user) || Number(user && user.is_admin) === 1;
var roleOf = (user) => isOwnerUser(user) ? "owner" : isSuperAdminUser(user) ? "super_admin"
  : Number(user && user.is_admin) === 1 ? "admin" : "user";
// v105 Discord-like staff display name style: allowlists only, never raw CSS.
var STAFF_NAME_COLORS = ["gold", "white", "red", "blue", "green", "purple", "pink", "cyan"];
var STAFF_NAME_FONTS = ["normal", "royal", "bold", "round", "mono", "script"];
function staffNameStyleOf(user) {
  let raw = {};
  try { raw = JSON.parse((user && user.name_style_json) || "{}") || {}; } catch { raw = {}; }
  const size = Math.round(Number(raw.size));
  return {
    color: STAFF_NAME_COLORS.includes(raw.color) ? raw.color : "gold",
    font: STAFF_NAME_FONTS.includes(raw.font) ? raw.font : "normal",
    size: Number.isFinite(size) ? Math.min(36, Math.max(16, size)) : 20,
    bold: raw.bold !== false, italic: raw.italic === true,
    glow: raw.glow === true, gradient: raw.gradient === true
  };
}
var staffDisplayNameOf = (user) => String((user && user.display_name) || (user && user.username) || "Player").slice(0, 30);
function publicUser(user) {
  if (!user) return null;
  return { username: user.username, display_name: staffDisplayNameOf(user), name_style: staffNameStyleOf(user),
    email: user.email || null, photo: user.photo_data || user.photo || null,
    is_admin: isAdminUser(user), is_owner: isOwnerUser(user), is_super_admin: isSuperAdminUser(user),
    role: roleOf(user) };
}
async function userStaffName(env, request) {
  const user = await currentUser(env, request);
  if (!user) return loginNeeded();
  if (!isAdminUser(user)) return err(403, "staff_only", "Only staff can edit a staff display name.");
  const body = await bodyJson(request);
  const displayName = cleanStr(body.display_name, 30);
  if (!displayName || displayName.length > 30) return err(400, "invalid_display_name", "Display name must be 1-30 characters.");
  const style = staffNameStyleOf({ name_style_json: JSON.stringify(body.name_style || {}) });
  // Reject (not silently coerce) values outside the allowlists/ranges.
  const raw = body.name_style || {};
  if (raw.color !== undefined && !STAFF_NAME_COLORS.includes(raw.color)) return err(400, "invalid_name_style", "Choose a name colour from the list.");
  if (raw.font !== undefined && !STAFF_NAME_FONTS.includes(raw.font)) return err(400, "invalid_name_style", "Choose a font style from the list.");
  if (raw.size !== undefined && (!Number.isInteger(raw.size) || raw.size < 16 || raw.size > 36)) return err(400, "invalid_name_style", "Name size must be between 16 and 36.");
  for (const k of ["bold", "italic", "glow", "gradient"]) if (raw[k] !== undefined && typeof raw[k] !== "boolean") return err(400, "invalid_name_style", "Name style options must be on or off.");
  await env.DB.prepare("UPDATE users SET display_name = ?2, name_style_json = ?3, updated_at = ?4 WHERE id = ?1")
    .bind(user.id, displayName, JSON.stringify(style), nowSec()).run();
  await activity(env, "staff_name_updated", "user", user.id, null, null, { username: user.username });
  return json({ ok: true, display_name: displayName, name_style: style }, 200, NO_STORE);
}
async function currentUser(env, request) {
  await ensureUsersTable(env);
  const data = await readUserSession(env, parseCookies(request).jdc_user);
  if (!data) return null;
  const user = await env.DB.prepare("SELECT id, username, email, display_name, name_style_json, is_admin, is_super_admin, session_version FROM users WHERE id = ?1").bind(data.uid).first();
  return user && user.session_version === data.ver ? user : null;
}
var loginNeeded = () => err(401, "not_logged_in", "Please log in first.");
async function myTeam(env, request) {
  const user = await currentUser(env, request);
  if (!user) return loginNeeded();
  await ensureTeamsTable(env);
  const row = await env.DB.prepare("SELECT * FROM tournament_teams WHERE owner_user_id = ?1").bind(user.id).first();
  return json({ team: row ? { ...teamView(row), can_edit: row.edit_count < 1 } : null }, 200, NO_STORE);
}
async function canViewGated(env, request, settings) {
  // Registered Teams + Prize are login-only. Any signed-in account
  // (user, approved admin or owner) can view them; guests cannot.
  return !!(await currentUser(env, request));
}
async function gatedTeams(env, request) {
  const st = await loadSettings(env);
  if (!menuOf(st).tournament) return err(403, "tournament_closed", "Tournament is closed.");
  if (!await canViewGated(env, request, st)) return err(401, "login_required", "Please sign in to view Registered Teams.");
  return json({ teams_list: await listTeams(env) }, 200, NO_STORE);
}
async function gatedPrize(env, request) {
  const st = await loadSettings(env);
  if (!menuOf(st).tournament) return err(403, "tournament_closed", "Tournament is closed.");
  if (!await canViewGated(env, request, st)) return err(401, "login_required", "Please sign in to view Prize.");
  const td = st["tournament.data"] || {};
  return json({ name: td.name || "", prize: td.prize || "" }, 200, NO_STORE);
}
async function registerTeam(env, request) {
  const st = await loadSettings(env);
  if (!menuOf(st).tournament) return err(403, "tournament_closed", "Tournament is closed.");
  // Guest registration is allowed (2P and 4P): no login required.
  // A logged-in user keeps the one-account-one-team rule; guests have no
  // owner account, so that rule does not apply to them.
  const user = await currentUser(env, request);
  const { team, error } = readTeam(await bodyJson(request));
  if (error) return error;
  if (!regEnabled(st, team.player_count)) return err(403, "registration_closed", team.player_count === 2 ? "2P registration is currently closed." : "4P registration is currently closed.");
  await ensureTeamsTable(env);
  if (user) {
    const mine = await env.DB.prepare("SELECT serial FROM tournament_teams WHERE owner_user_id = ?1").bind(user.id).first();
    if (mine) return err(409, "already_registered", "You have already registered a team.");
  }
  // v98: guest/logged-in team registration rate limit per IP
  // (5/hour, 20/day), atomic counters. Released if the insert is
  // rejected as a duplicate so honest retries are not punished.
  const teamScope = await ipScope(env, request);
  const teamHour = utcDay() + ":" + Math.floor(nowSec() / 3600);
  if (!await reserveCounter(env, teamHour, "team_register", teamScope, 5)) {
    return err(429, "rate_limited", "Too many team registrations. Please try again later.");
  }
  if (!await reserveCounter(env, utcDay(), "team_register_day", teamScope, 20)) {
    await releaseCounter(env, teamHour, "team_register", teamScope);
    return err(429, "rate_limited", "Too many team registrations today. Please try again tomorrow.");
  }
  const now = nowSec();
  let row = null;
  // Serial is MAX(serial)+1 under a UNIQUE constraint: two registrations
  // in the same instant can collide on serial. Retry with a fresh serial
  // a few times instead of surfacing a 500; a duplicate team still
  // returns no row via TEAM_CONFLICT and is reported as 409 below.
  for (let attempt = 0; attempt < 4 && !row; attempt++) {
    const id = uuid();
    try {
      row = await env.DB.prepare(
        `INSERT INTO tournament_teams (id, serial, club_name, club_code, club_level, country, players_json, edit_code_hash, owner_user_id, edit_count, created_at, updated_at, vip_group, player_count)
         SELECT ?6, (SELECT COALESCE(MAX(serial), 0) + 1 FROM tournament_teams), ?7, ?8, ?9, ?10, ?11, '', ?12, 0, ?13, ?13, ?14, ?15
         WHERE NOT ${TEAM_CONFLICT}
         RETURNING serial`
      ).bind(...teamKeys(team, id), team.club, team.code, team.level, team.country, JSON.stringify(team.players), user ? user.id : null, now, team.vip_group, team.player_count).first();
    } catch (e) {
      const msg = String(e && e.message || "");
      if (/owner_user_id|tournament_teams_owner/i.test(msg)) break; // one-team race -> 409 below
      if (!/serial|UNIQUE constraint/i.test(msg) || attempt === 3) {
        await releaseCounter(env, teamHour, "team_register", teamScope);
        await releaseCounter(env, utcDay(), "team_register_day", teamScope);
        if (/serial|UNIQUE constraint/i.test(msg)) return err(409, "registration_conflict", "Another team registered at the same moment. Please try again.");
        throw e;
      }
    }
  }
  if (!row) {
    await releaseCounter(env, teamHour, "team_register", teamScope);
    await releaseCounter(env, utcDay(), "team_register_day", teamScope);
    return alreadyRegistered();
  }
  return json({ ok: true, serial: row.serial }, 201, NO_STORE);
}
async function editTeam(env, request, serial, admin = false) {
  let user = null;
  if (!admin) {
    const st = await loadSettings(env);
    if (!menuOf(st).tournament) return err(403, "tournament_closed", "Tournament is closed.");
    user = await currentUser(env, request);
    if (!user) return loginNeeded();
  }
  await ensureTeamsTable(env);
  const row = await env.DB.prepare("SELECT * FROM tournament_teams WHERE serial = ?1").bind(Number(serial)).first();
  if (!row) return err(404, "not_found", "Team not found.");
  if (!admin && row.owner_user_id !== user.id) return err(403, "not_your_team", "You can edit only your own team.");
  if (!admin && row.edit_count >= 1) return err(403, "edit_used", "You have already used your one edit. Please contact the admin.");
  const editBody = await bodyJson(request);
  const existingSize = Number(row.player_count) === 2 || safePlayers(row.players_json).length === 2 ? 2 : 4;
  // A player edit keeps the team's own size (2P stays 2P, 4P stays 4P);
  // admin may send an explicit size, otherwise the existing size is kept.
  if (!admin || editBody.player_count === undefined && editBody.size === undefined && editBody.mode === undefined) editBody.player_count = existingSize;
  const { team, error } = readTeam(editBody);
  if (error) return error;
  const now = nowSec();
  const by = admin ? "admin" : user.username;
  const allowed = `id = ?6 AND (${admin ? "1" : "edit_count < 1"}) AND NOT ${TEAM_CONFLICT}`;
  const keys = teamKeys(team, row.id);
  const [, updated] = await env.DB.batch([
    env.DB.prepare(
      `INSERT INTO tournament_team_history (id, team_id, snapshot_json, edited_by, created_at)
       SELECT ?7, ?6, ?8, ?9, ?10 FROM tournament_teams WHERE ${allowed}`
    ).bind(...keys, uuid(), JSON.stringify(teamView(row)), by, now),
    env.DB.prepare(
      `UPDATE tournament_teams SET club_name = ?7, club_code = ?8, club_level = ?9, country = ?10, players_json = ?11, updated_at = ?12, edit_count = edit_count + ?13, vip_group = ?14, player_count = ?15 WHERE ${allowed}`
    ).bind(...keys, team.club, team.code, team.level, team.country, JSON.stringify(team.players), now, admin ? 0 : 1, team.vip_group, team.player_count)
  ]);
  if (!updated.meta.changes) return alreadyRegistered();
  return json({ ok: true }, 200, NO_STORE);
}
async function teamHistory(env, serial) {
  await ensureTeamsTable(env);
  const row = await env.DB.prepare("SELECT id FROM tournament_teams WHERE serial = ?1").bind(Number(serial)).first();
  if (!row) return err(404, "not_found", "Team not found.");
  const { results } = await env.DB.prepare("SELECT snapshot_json, edited_by, created_at FROM tournament_team_history WHERE team_id = ?1 ORDER BY created_at DESC, rowid DESC").bind(row.id).all();
  return json({ history: results.map((h) => ({ team: JSON.parse(h.snapshot_json), edited_by: h.edited_by, at: h.created_at })) }, 200, NO_STORE);
}
async function deleteTeam(env, serial) {
  await ensureTeamsTable(env);
  const row = await env.DB.prepare("SELECT id FROM tournament_teams WHERE serial = ?1").bind(Number(serial)).first();
  if (!row) return err(404, "not_found", "Team not found.");
  await env.DB.prepare("DELETE FROM tournament_team_history WHERE team_id = ?1").bind(row.id).run();
  await env.DB.prepare("DELETE FROM tournament_teams WHERE id = ?1").bind(row.id).run();
  return json({ ok: true }, 200, NO_STORE);
}
async function publicMenu(env) {
  const s = await loadSettings(env);
  return json({ menu: menuOf(s), settings_version: Number(s["settings_version"]) || 1 }, 200, NO_STORE);
}
async function publicBootstrap(env, request) {
  const s = await loadSettings(env);
  const menu = menuOf(s);
  const now = nowSec();
  const { results: anns } = await env.DB.prepare(
    `SELECT id, title, body FROM announcements
     WHERE is_active = 1 AND (starts_at IS NULL OR starts_at <= ?1) AND (ends_at IS NULL OR ends_at >= ?1)
     ORDER BY sort_order ASC, created_at DESC LIMIT 20`
  ).bind(now).all();
  let spotlightVideo = null;
  if (menu.videos && s["spotlight.video_id"]) {
    const v = await env.DB.prepare(
      "SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE id = ?1 AND status = 'approved'"
    ).bind(s["spotlight.video_id"]).first();
    if (v) spotlightVideo = { ...v, url: `/media/${v.id}` };
  }
  const canViewGatedData = await canViewGated(env, request, s);
  const tourData = { ...(s["tournament.data"] || {}) };
  if (!canViewGatedData) delete tourData.prize;
  const payload = {
    site: {
      title: s["site.title"] || "410 JUTTDONTCARE",
      tagline: s["site.tagline"] || "Official Ludo Star Club",
      club_code: s["site.club_code"] || ""
    },
    social: {
      facebook: s["social.facebook_on"] === false ? "" : s["social.facebook"] || "",
      instagram: s["social.instagram_on"] === false ? "" : s["social.instagram"] || "",
      snapchat: s["social.snapchat_on"] === false ? "" : s["social.snapchat"] || "https://www.snapchat.com/add/jdc410official",
      whatsapp: s["social.whatsapp_on"] === true ? s["social.whatsapp"] || "" : ""
    },
    club_page: menu.club ? clubPageOf(s) : null,
    vip_page: menu.vip ? vipPageOf(s) : null,
    announcements: anns,
    spotlight: menu.home ? {
      name: s["spotlight.name"] || "",
      description: s["spotlight.description"] || "",
      image_url: s["spotlight.file_key"] ? "" : s["spotlight.image_url"] || "",
      media: s["spotlight.file_key"] ? { kind: s["spotlight.file_kind"] || "image", url: "/spotlight-media" } : null,
      video: s["spotlight.file_key"] ? null : spotlightVideo
    } : { name: "", description: "", image_url: "", media: null, video: null },
    support_categories: Array.isArray(s["support.categories"]) && s["support.categories"].length ? s["support.categories"] : ["General", "Tournament", "Club", "Account", "Other"],
    registration: { reg_4p_enabled: s["reg_4p_enabled"] !== false, reg_2p_enabled: s["reg_2p_enabled"] !== false },
    tournament: menu.tournament ? { ...tourData, prize: canViewGatedData ? (tourData.prize || "") : "", reg_4p_enabled: s["reg_4p_enabled"] !== false, reg_2p_enabled: s["reg_2p_enabled"] !== false, teams_locked: !canViewGatedData, prize_locked: !canViewGatedData, teams_list: canViewGatedData ? await listTeams(env) : [] } : null,
    turnstile_site_key: env.TURNSTILE_SITE_KEY || "",
    google_client_id: googleClientId(env),
    facebook_app_id: env.FACEBOOK_APP_ID || "",
    app_version: "2027-01-02-layout-v110",
    upload_limits: { max_video_mb: capsOf(s)["caps.max_video_mb"] }
  };
  const etag = '"' + (await sha256Hex(JSON.stringify(payload))).slice(0, 32) + '"';
  if (request.headers.get("if-none-match") === etag) {
    return new Response(null, { status: 304, headers: { etag, "cache-control": "no-cache" } });
  }
  const bootRes = json(payload, 200, { "cache-control": "no-cache", etag });
  return deviceIdOf(request) ? bootRes : withDeviceCookie(bootRes, newDeviceId());
}
async function publicVideos(env, url) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, "videos_closed", MSG.uploadsClosed);
  const date = url.searchParams.get("date");
  let cursor = null;
  try {
    cursor = url.searchParams.get("cursor") ? JSON.parse(atob(url.searchParams.get("cursor"))) : null;
  } catch {
  }
  await ensureVideoVisibility(env);
  let sql = `SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE status = 'approved' AND is_public = 1`;
  const binds = [];
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) {
    sql += " AND video_date = ?";
    binds.push(date);
  }
  if (cursor) {
    sql += " AND (video_date < ? OR (video_date = ? AND created_at < ?) OR (video_date = ? AND created_at = ? AND id < ?))";
    binds.push(cursor.d, cursor.d, cursor.c, cursor.d, cursor.c, cursor.i);
  }
  sql += " ORDER BY video_date DESC, created_at DESC, id DESC LIMIT 21";
  const { results } = await env.DB.prepare(sql).bind(...binds).all();
  const page = results.slice(0, 20).map((v) => ({ ...v, url: `/media/${v.id}` }));
  const last = results[19];
  const nextCursor = results.length > 20 && last ? btoa(JSON.stringify({ d: last.video_date, c: last.created_at, i: last.id })) : null;
  return json({ videos: page, next_cursor: nextCursor }, 200, { "cache-control": "public, max-age=60" });
}
async function publicVideo(env, id) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, "videos_closed", MSG.uploadsClosed);
  await ensureVideoVisibility(env);
  const v = await env.DB.prepare(
    "SELECT id, title, ludo_username, video_date, created_at FROM videos WHERE id = ?1 AND status = 'approved' AND is_public = 1"
  ).bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  return json({ video: { ...v, url: `/media/${v.id}` } }, 200, { "cache-control": "public, max-age=60" });
}
var completeTokenHash = (env, token) => hmacHex(env.COMPLETE_TOKEN_PEPPER || env.TICKET_PEPPER || "", token);
async function uploadStart(env, request) {
  const s = await loadSettings(env);
  if (!menuOf(s).videos) return err(403, "videos_closed", MSG.uploadsClosed);
  const body = await bodyJson(request);
  const sessionOk = await validUploadSession(env, request, body.upload_session_token);
  if (!sessionOk) {
    const vfy = await verifyTurnstile(env, request, body.turnstile_token, "upload");
    if (!vfy.ok) return err(403, "turnstile_failed", vfy.reason);
  }
  const caps = capsOf(s);
  const title = cleanStr(body.title, 80);
  const ludoUsername = cleanStr(body.ludo_username, 32) || null;
  const videoDate = cleanStr(body.video_date, 10);
  const contentType = cleanStr(body.content_type, 60);
  const size = Number(body.size_bytes);
  if (!title) return err(400, "invalid_title", "Please enter a video title.");
  if (!validVideoDate(videoDate)) return err(400, "invalid_date", "Please choose a valid video date.");
  if (!VIDEO_TYPES[contentType]) return err(415, "wrong_type", MSG.wrongType);
  if (!Number.isInteger(size) || size <= 0) return err(400, "invalid_size", "Invalid video file.");
  if (size > caps["caps.max_video_mb"] * MB) {
    return err(413, "too_large", `This video is too large. Maximum size is ${caps["caps.max_video_mb"]} MB.`);
  }
  try {
    await cleanupExpiredUploads(env, 5);
  } catch {
  }
  const day = utcDay();
  const scope = await ipScope(env, request);
  const reserved = await env.DB.prepare(
    `UPDATE storage_totals SET pending_reserved_bytes = pending_reserved_bytes + ?1
     WHERE id = 1 AND pending_reserved_bytes + ?1 <= ?2 RETURNING pending_reserved_bytes`
  ).bind(size, caps["caps.pending_cap_mb"] * MB).first();
  if (!reserved) return err(503, "storage_full", MSG.storageFull);
  const rollbackStorage = () => env.DB.prepare(
    "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
  ).bind(size).run();
  if (!await reserveCounter(env, day, "uploads_started", "global", caps["caps.uploads_per_day"])) {
    await rollbackStorage();
    return err(503, "daily_limit", MSG.dailyUpload);
  }
  if (!await reserveCounter(env, day, "uploads_started", scope, caps["caps.uploads_per_ip_day"])) {
    await releaseCounter(env, day, "uploads_started", "global");
    await rollbackStorage();
    return err(503, "ip_limit", MSG.ipUpload);
  }
  const id = uuid();
  const ext = VIDEO_TYPES[contentType];
  const incompleteKey = `incomplete/${id}.${ext}`;
  const completeToken = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(24)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  try {
    const tokenHash = await completeTokenHash(env, completeToken);
    try {
      await env.DB.prepare(
        `INSERT INTO videos (id, status, title, ludo_username, video_date, content_type, size_bytes,
           incomplete_key, complete_token_hash, upload_expires_at, created_at, updated_at, upload_day, upload_scope)
         VALUES (?1, 'uploading', ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?10, ?11, ?12)`
      ).bind(
        id,
        title,
        ludoUsername,
        videoDate,
        contentType,
        size,
        incompleteKey,
        tokenHash,
        nowSec() + 3600,
        nowSec(),
        day,
        scope
      ).run();
    } catch (e) {
      if (!/upload_day|upload_scope|no such column/i.test(String(e && e.message))) throw e;
      await env.DB.prepare(
        `INSERT INTO videos (id, status, title, ludo_username, video_date, content_type, size_bytes,
           incomplete_key, complete_token_hash, upload_expires_at, created_at, updated_at)
         VALUES (?1, 'uploading', ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?10)`
      ).bind(
        id,
        title,
        ludoUsername,
        videoDate,
        contentType,
        size,
        incompleteKey,
        tokenHash,
        nowSec() + 3600,
        nowSec()
      ).run();
    }
  } catch (e) {
    await releaseCounter(env, day, "uploads_started", scope);
    await releaseCounter(env, day, "uploads_started", "global");
    await rollbackStorage();
    throw e;
  }
  let uploadUrl, uploadSessionToken;
  try {
    uploadUrl = await presign(b2Config(env), "PUT", incompleteKey, 600, {
      "content-type": contentType,
      "content-length": String(size)
    });
    uploadSessionToken = await makeUploadSession(env, request);
  } catch (e) {
    // Roll the reservation back so a presign/session failure does not
    // hold storage quota and daily counters for an hour.
    try { await env.DB.prepare("DELETE FROM videos WHERE id = ?1 AND status = 'uploading'").bind(id).run(); } catch {}
    await releaseCounter(env, day, "uploads_started", scope);
    await releaseCounter(env, day, "uploads_started", "global");
    await rollbackStorage();
    throw e;
  }
  try {
    await activity(env, "upload_started", "video", id);
  } catch {
  }
  return json({ video_id: id, upload_url: uploadUrl, complete_token: completeToken, upload_session_token: uploadSessionToken, expires_in: 600 }, 201, NO_STORE);
}
async function loadUpload(env, id, token) {
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return null;
  if (!token || !timingSafeEqual(await completeTokenHash(env, token), v.complete_token_hash || "")) return null;
  return v;
}
async function releaseUploadCounters(env, v) {
  if (!v) return;
  const day = v.upload_day || (v.created_at ? new Date(v.created_at * 1e3).toISOString().slice(0, 10) : null);
  if (!day) return;
  await releaseCounter(env, day, "uploads_started", "global");
  if (v.upload_scope) await releaseCounter(env, day, "uploads_started", v.upload_scope);
}
async function uploadComplete(env, request, id) {
  try {
    return await uploadCompleteInner(env, request, id);
  } catch (e) {
    if (e && (e.status || e.code)) {
      const cfg = b2Config(env);
      const detail = `B2 status=${e.status || "none"} code=${e.code || "none"} message=${String(e.b2Message || e.message || "").slice(0, 200)} endpoint=${cfg.endpoint || "missing"} bucket=${cfg.bucket || "missing"} region=${cfg.region || "missing"}`;
      try {
        await activity(env, "upload_storage_failed", "video", id, null, null, detail);
      } catch {
      }
      return err(502, "storage_failed", `Upload failed at the storage step (storage error ${[e.status, e.code].filter(Boolean).join(" ") || e.message}). Please try again.`);
    }
    throw e;
  }
}
async function uploadCompleteInner(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, "not_found", "Upload not found.");
  if (v.status !== "uploading") return json({ video_id: id, status: v.status }, 200, NO_STORE);
  const cfg = b2Config(env);
  const fail = async (message) => {
    try {
      await b2Delete(cfg, v.incomplete_key);
    } catch {
    }
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes"
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
      ).bind(del.size_bytes).run();
      await releaseUploadCounters(env, v);
    }
    return err(400, "verification_failed", message);
  };
  let rangeRes;
  try {
    rangeRes = await b2GetRange(cfg, v.incomplete_key, 0, 15);
  } catch (e) {
    if (e && e.status === 404) return fail("Upload was not received. Please try again.");
    throw e;
  }
  const total = Number((/\/(\d+)$/.exec(rangeRes.headers.get("content-range") || "") || [])[1] || 0);
  if (total && total !== v.size_bytes) return fail("Uploaded file size does not match. Please try again.");
  const gotType = (rangeRes.headers.get("content-type") || "").split(";")[0].trim();
  if (gotType && gotType !== v.content_type) return fail(MSG.wrongType);
  const first16 = new Uint8Array(await rangeRes.arrayBuffer());
  if (!magicOk(v.content_type, first16)) return fail(MSG.wrongType);
  const headEtag = (rangeRes.headers.get("etag") || "").replace(/"/g, "");
  const ext = VIDEO_TYPES[v.content_type];
  const pendingKey = `pending/${id}.${ext}`;
  const copied = await b2Copy(cfg, v.incomplete_key, pendingKey);
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'pending', pending_key = ?2, pending_etag = ?3, updated_at = ?4
     WHERE id = ?1 AND status = 'uploading' RETURNING id`
  ).bind(id, pendingKey, copied && copied.etag || headEtag || null, nowSec()).first();
  try {
    await b2Delete(cfg, v.incomplete_key);
  } catch {
  }
  return json({ video_id: id, status: claimed ? "pending" : "pending" }, 200, NO_STORE);
}
async function uploadFile(env, request, id) {
  const token = request.headers.get("x-complete-token") || "";
  const v = await loadUpload(env, id, token);
  if (!v || v.status !== "uploading") return err(404, "not_found", "Upload not found.");
  const length = Number(request.headers.get("content-length") || 0);
  if (length !== v.size_bytes) {
    return err(400, "size_mismatch", "Uploaded file size does not match. Please try again.");
  }
  if (!request.body) return err(400, "empty_upload", "Upload was not received. Please try again.");
  try {
    const bytes = new Uint8Array(await request.arrayBuffer());
    if (bytes.length !== v.size_bytes) {
      return err(400, "size_mismatch", "Uploaded file size does not match. Please try again.");
    }
    await b2PutStream(b2Config(env), v.incomplete_key, bytes, v.content_type, v.size_bytes);
  } catch (e) {
    const cfg = b2Config(env);
    const status = e && e.status || "";
    const code = e && e.code || "";
    const message = String(e && (e.b2Message || e.message) || "unknown storage error").replace(/(password|token|secret|key)\s*[:=]\s*\S+/gi, "$1=[redacted]").slice(0, 200);
    const detail = `B2 status=${status || "none"} code=${code || "none"} message=${message} endpoint=${cfg.endpoint || "missing"} bucket=${cfg.bucket || "missing"} region=${cfg.region || "missing"}`;
    try {
      await activity(env, "upload_storage_failed", "video", id, null, null, detail);
    } catch {
    }
    const exact = [status, code].filter(Boolean).join(" ") || message;
    return err(
      502,
      "storage_failed",
      `Upload failed at the storage step (storage error ${exact}). Please try again. Large videos may need Wi-Fi.`
    );
  }
  return json({ video_id: id, status: "uploaded" }, 200, NO_STORE);
}
async function uploadFailReport(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, "not_found", "Upload not found.");
  const detail = cleanStr(body.error, 120) || "Failed to fetch";
  try {
    await activity(env, "upload_client_failed", "video", id, null, null, detail);
  } catch {
  }
  if (v.status === "uploading") {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes"
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
      ).bind(del.size_bytes).run();
      await releaseUploadCounters(env, v);
      try {
        await b2Delete(b2Config(env), v.incomplete_key);
      } catch {
      }
    }
  }
  return json({ ok: true }, 200, NO_STORE);
}
async function uploadCancel(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v) return err(404, "not_found", "Upload not found.");
  if (v.status === "uploading") {
    const del = await env.DB.prepare(
      "DELETE FROM videos WHERE id = ?1 AND status = 'uploading' RETURNING size_bytes"
    ).bind(id).first();
    if (del) {
      await env.DB.prepare(
        "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
      ).bind(del.size_bytes).run();
      try {
        await b2Delete(b2Config(env), v.incomplete_key);
      } catch {
      }
      await releaseUploadCounters(env, v);
    }
  }
  return json({ video_id: id, status: v.status === "uploading" ? "cancelled" : v.status }, 200, NO_STORE);
}
async function uploadRefreshUrl(env, request, id) {
  const body = await bodyJson(request);
  const v = await loadUpload(env, id, body.complete_token);
  if (!v || v.status !== "uploading") return err(404, "not_found", "Upload not found.");
  if (v.refresh_count >= 3) return err(429, "refresh_limit", "Upload failed. Please check your connection and try again. Large videos may need Wi-Fi.");
  await env.DB.prepare(
    "UPDATE videos SET refresh_count = refresh_count + 1, upload_expires_at = ?2 WHERE id = ?1"
  ).bind(id, nowSec() + 3600).run();
  const uploadUrl = await presign(b2Config(env), "PUT", v.incomplete_key, 600, {
    "content-type": v.content_type,
    "content-length": String(v.size_bytes)
  });
  return json({ video_id: id, upload_url: uploadUrl, expires_in: 600 }, 200, NO_STORE);
}
async function addAiReply(env, ticketId, userText, settings) {
  try {
    const count = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1 AND sender = 'ai'"
    ).bind(ticketId).first();
    const total = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1"
    ).bind(ticketId).first();
    // v95: conversation history so "muja smjao" re-explains the previous topic.
    let history = [];
    try {
      const trow = await env.DB.prepare("SELECT question FROM support_tickets WHERE id = ?1").bind(ticketId).first();
      const { results } = await env.DB.prepare(
        "SELECT sender, body FROM ticket_replies WHERE ticket_id = ?1 ORDER BY created_at ASC"
      ).bind(ticketId).all();
      history = [...(trow && trow.question && trow.question !== userText ? [{ sender: "player", body: trow.question }] : []), ...(results || [])];
      // Drop the just-inserted current message from history (it is the prompt).
      for (let i = history.length - 1; i >= 0; i--) {
        if (history[i].sender === "player" && history[i].body === userText) { history.splice(i, 1); break; }
      }
      history = history.slice(-8);
    } catch(e) {}
    if (count.c >= 10 || total.c >= 20) return supportFallback(userText, history);
    const reply = await aiReply(env, userText, settings, history);
    await env.DB.prepare(
      "INSERT INTO ticket_replies (id, ticket_id, sender, body, created_at, updated_at) VALUES (?1, ?2, 'ai', ?3, ?4, ?4)"
    ).bind(uuid(), ticketId, reply, nowSec()).run();
    await env.DB.prepare("UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1").bind(ticketId, nowSec()).run();
    return reply;
  } catch {
  }
}
function ticketAlertReason(text) {
  const t = String(text || "");
  if (/\b(abuse|abusing|gaali|gali|harass|threat|dhamki|scam|fraud|cheat|hacked|hack|stolen|chori)\b/i.test(t)) return "abuse_or_fraud";
  if (/\b(password|token|api[\s-]?key|secret|personal|phone number|address|salary|income|backend|database)\b/i.test(t)) return "personal_or_internal";
  if (/\b(urgent|important|emergency|payment|paisa|money|refund|legal|police)\b/i.test(t)) return "important_issue";
  return null;
}
async function createTicket(env, request, source) {
  const s = await loadSettings(env);
  if (!menuOf(s).support) return err(403, "support_closed", MSG.supportClosed);
  const body = await bodyJson(request);
  const caps = capsOf(s);
  const name = cleanStr(body.name, 60);
  const question = cleanStr(source === "portal" ? body.message : body.question, 2e3);
  const ludoStarId = source === "portal" ? null : cleanStr(body.ludo_star_id, 60) || null;
  let category = null;
  if (source === "support") {
    category = cleanStr(body.category, 60);
    const allowed = Array.isArray(s["support.categories"]) && s["support.categories"].length ? s["support.categories"] : ["General", "Tournament", "Club", "Account", "Other"];
    if (!allowed.includes(category)) return err(400, "invalid_category", "Please choose a valid category.");
  }
  if (!name) return err(400, "invalid_name", "Please enter your name.");
  if (!question) return err(400, "invalid_question", source === "portal" ? "Please enter your message." : "Please enter your question.");
  const day = utcDay();
  const scope = await ipScope(env, request);
  if (!await reserveCounter(env, day, "tickets_created", "global", caps["caps.tickets_per_day"])) {
    return err(503, "ticket_limit", MSG.ticketLimit);
  }
  if (!await reserveCounter(env, day, "tickets_created", scope, caps["caps.tickets_per_ip_day"])) {
    await releaseCounter(env, day, "tickets_created", "global");
    return err(503, "ticket_limit", MSG.ticketLimit);
  }
  const code = makeTicketCode();
  const id = uuid();
  try {
    await env.DB.prepare(
      `INSERT INTO support_tickets (id, code_hash, source, name, ludo_star_id, category, question, status, created_at, updated_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 'open', ?8, ?8)`
    ).bind(id, await hmacHex(env.TICKET_PEPPER || "", code), source, name, ludoStarId, category, question, nowSec()).run();
  } catch (e) {
    await releaseCounter(env, day, "tickets_created", scope);
    await releaseCounter(env, day, "tickets_created", "global");
    throw e;
  }
  const ai = await addAiReply(env, id, question, s);
  const alertReason = ticketAlertReason(question);
  if (alertReason) {
    try {
      await activity(env, "ticket_alert", "ticket", id, null, source, `reason=${alertReason} category=${category || "live_chat"} name=${name}`);
    } catch {
    }
  }
  if (source === "portal") return json({ status: "open", chat_token: code, ai_reply: ai || supportFallback(question) }, 201, NO_STORE);
  // v82: Support ticket gets the same immediate AI reply as Support Us live chat.
  return json({ ticket_code: code, status: "open", ai_reply: ai || supportFallback(question) }, 201, NO_STORE);
}
async function ticketStatus(env, request, url) {
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const hourWindow = `${utcDay()}:${Math.floor(nowSec() / 3600)}`;
  const scope = await ipScope(env, request);
  if (!await reserveCounter(env, hourWindow, url.searchParams.get("chat") ? "ticket_chat_checks" : "ticket_status_checks", scope, url.searchParams.get("chat") ? 600 : caps["caps.ticket_status_per_ip_hour"])) {
    return err(429, "rate_limited", "Too many checks. Please try again later.");
  }
  const code = normalizeTicketCode(url.searchParams.get("code") || "");
  if (!code) return err(404, "not_found", "Ticket not found.");
  const t = await env.DB.prepare(
    "SELECT id, status, created_at, updated_at FROM support_tickets WHERE code_hash = ?1"
  ).bind(await hmacHex(env.TICKET_PEPPER || "", code)).first();
  if (!t) return err(404, "not_found", "Ticket not found.");
  const { results: replies } = await env.DB.prepare(
    "SELECT sender, body, created_at, updated_at FROM ticket_replies WHERE ticket_id = ?1 ORDER BY created_at ASC"
  ).bind(t.id).all();
  return json({ status: t.status, created_at: t.created_at, updated_at: t.updated_at, replies }, 200, NO_STORE);
}
async function ticketFollowUp(env, request) {
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const body = await bodyJson(request);
  const hourWindow = `${utcDay()}:${Math.floor(nowSec() / 3600)}`;
  const scope = await ipScope(env, request);
  if (!await reserveCounter(env, hourWindow, "ticket_follow_ups", scope, caps["caps.ticket_status_per_ip_hour"])) {
    return err(429, "rate_limited", "Too many messages. Please try again later.");
  }
  const code = normalizeTicketCode(body.code || "");
  const message = cleanStr(body.message, 2e3);
  if (!code) return err(404, "not_found", "Ticket not found.");
  if (!message) return err(400, "invalid_message", "Please write your message.");
  const t = await env.DB.prepare(
    "SELECT id, status FROM support_tickets WHERE code_hash = ?1"
  ).bind(await hmacHex(env.TICKET_PEPPER || "", code)).first();
  if (!t) return err(404, "not_found", "Ticket not found.");
  const count = await env.DB.prepare(
    "SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1"
  ).bind(t.id).first();
  if (count.c >= 20) return err(429, "reply_limit", "This ticket already has the maximum number of messages.");
  await env.DB.prepare(
    "INSERT INTO ticket_replies (id, ticket_id, sender, body, created_at, updated_at) VALUES (?1, ?2, 'player', ?3, ?4, ?4)"
  ).bind(uuid(), t.id, message, nowSec()).run();
  await env.DB.prepare(
    "UPDATE support_tickets SET status = 'open', closed_at = NULL, seen_at = NULL, updated_at = ?2 WHERE id = ?1"
  ).bind(t.id, nowSec()).run();
  const ai = await addAiReply(env, t.id, message, s);
  return json({ ok: true, status: "open", ai_reply: ai || supportFallback(message) }, 201, NO_STORE);
}

async function ensureAiQueue(env){await env.DB.prepare("CREATE TABLE IF NOT EXISTS ai_manager_queue (id TEXT PRIMARY KEY, source TEXT, instruction TEXT, provider TEXT, summary TEXT, action_json TEXT, status TEXT, created_at INTEGER, updated_at INTEGER)").run();}
async function duplicateReport(env){try{await ensureTeamsTable(env);const {results}=await env.DB.prepare("SELECT * FROM tournament_teams ORDER BY serial").all();const seen=new Map(),out=[];for(const r of results){const keys=[["club code",r.club_code],...safePlayers(r.players_json).map(p=>["player ID",p.code])];for(const [kind,v] of keys){const k=kind+":"+idKey(v);if(!idKey(v))continue;if(seen.has(k))out.push(`Duplicate ${kind} ${v}: team #${seen.get(k)} and #${r.serial}`);else seen.set(k,r.serial);}if(![2,4].includes(safePlayers(r.players_json).length))out.push(`Team #${r.serial} does not have 2 or 4 players.`);}return out;}catch{return[];}}
function parseAiAction(text){try{const m=String(text).match(/\{[\s\S]*\}/);const j=JSON.parse(m?m[0]:text);const allowed=["tournament_update","announcement","support_reply","report_only","none"];if(!allowed.includes(j.action?.type))j.action={type:"report_only",data:{text:String(j.summary||text).slice(0,1000)}};return {summary:String(j.summary||"AI preview ready.").slice(0,1000),action:j.action};}catch{return {summary:String(text).slice(0,1000),action:{type:"report_only",data:{text:String(text).slice(0,1000)}}};}}
async function aiManagerCall(env,instruction){let ctx="";try{const rows=(await env.DB.prepare("SELECT * FROM tournament_teams ORDER BY serial").all()).results||[];const st=await loadSettings(env);ctx=" FULL CURRENT DATA. Tournament: "+JSON.stringify(st["tournament.data"]||{}).slice(0,1500)+" Registered teams total "+rows.length+": "+JSON.stringify(rows).slice(0,6000);const vids=(await env.DB.prepare("SELECT id,title,ludo_username,video_date,status,is_public,created_at FROM videos ORDER BY created_at DESC LIMIT 50").all()).results||[];ctx+=" Videos: "+JSON.stringify(vids).slice(0,4000);const ann=(await env.DB.prepare("SELECT title,body FROM announcements WHERE is_active=1 LIMIT 20").all()).results||[];ctx+=" Announcements: "+JSON.stringify(ann).slice(0,1500);ctx+=" Spotlight video_id: "+(st["spotlight.video_id"]||"none");const sup=(await env.DB.prepare("SELECT category,status,COUNT(*) c FROM support_tickets GROUP BY category,status").all()).results||[];ctx+=" Support summary: "+JSON.stringify(sup);}catch(e){}
 const system="You are AI Manager for a Ludo Star club website. Reply ONLY JSON: {\"summary\":\"...\",\"action\":{\"type\":\"tournament_update|announcement|support_reply|spotlight_video|report_only|none\",\"data\":{}}}. tournament_update data may contain name,prize,rules(array),schedule(array of date,time,match),ranking(array of result Win/Loss,number,name). announcement data title,body. support_reply data text in visitor language. spotlight_video data video_id (exact id from Videos list, approved only), name, description. When user says make that game/date approved video spotlight, pick matching approved video from data. Never delete, publish video, change password/settings. Do not invent prize/rules if not given. Summary in same language/script as instruction. Use current data given, never ask user for teams data."+ctx;
 let cfError="";
 if(env.AI){try{const r=await env.AI.run("@cf/zai-org/glm-4.7-flash",{messages:[{role:"system",content:system},{role:"user",content:instruction}],max_tokens:2500});const text=String((r&&r.response)||(r&&r.result&&r.result.response)||(r&&r.choices&&r.choices[0]&&r.choices[0].message&&(r.choices[0].message.content||r.choices[0].message.reasoning_content||r.choices[0].text))||(r&&r.output_text)||"").trim();if(text)return {provider:"Cloudflare",...parseAiAction(text)};cfError="empty keys:"+(r?Object.keys(r).join(","):"null");}catch(e){cfError=String(e&&e.message||e);}}
 if(env.OPENAI_API_KEY){const r=await fetch("https://api.openai.com/v1/chat/completions",{method:"POST",headers:{authorization:`Bearer ${String(env.OPENAI_API_KEY).trim()}`,"content-type":"application/json"},body:JSON.stringify({model:env.OPENAI_MODEL||"gpt-5.4-mini",messages:[{role:"system",content:system},{role:"user",content:instruction}],max_tokens:700})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error("Cloudflare AI failed ("+cfError.slice(0,120)+") and OpenAI fallback failed. Check the OpenAI key.");return {provider:"OpenAI",...parseAiAction(d.choices?.[0]?.message?.content||"")};}
 throw new Error(env.AI?"Cloudflare AI limit/error and OpenAI key is not connected. Website is still working.":"AI is not connected yet. Add Workers AI binding or OpenAI key. Website is still working.");
}
async function aiManagerGet(env){await ensureAiQueue(env);const {results}=await env.DB.prepare("SELECT * FROM ai_manager_queue ORDER BY created_at DESC LIMIT 30").all();return json({providers:{cloudflare:!!env.AI,openai:!!env.OPENAI_API_KEY},duplicates:await duplicateReport(env),queue:results.map(r=>({...r,action:JSON.parse(r.action_json||"{}")}))},200,NO_STORE);}
async function aiManagerPost(env,request){const b=await bodyJson(request);const instruction=String(b.instruction||"").trim().slice(0,2000);if(!instruction)return err(400,"empty","Write an instruction first.");let r;try{r=await aiManagerCall(env,instruction);if(/spotlight/i.test(instruction)&&r.action.type!=="spotlight_video"){const vids=(await env.DB.prepare("SELECT id,title FROM videos WHERE status='approved' ORDER BY created_at DESC").all()).results||[];const low=instruction.toLowerCase();const v=vids.find(x=>low.includes(String(x.title||"").toLowerCase()))||(vids.length===1?vids[0]:null);if(v)r.action={type:"spotlight_video",data:{video_id:v.id,name:v.title,description:""}};}}catch(e){return err(503,"ai_unavailable",e.message);}await ensureAiQueue(env);const id=crypto.randomUUID(),now=Math.floor(Date.now()/1000);await env.DB.prepare("INSERT INTO ai_manager_queue (id,source,instruction,provider,summary,action_json,status,created_at,updated_at) VALUES (?1,?2,?3,?4,?5,?6,'pending',?7,?7)").bind(id,String(b.source||"Admin").slice(0,30),instruction,r.provider,r.summary,JSON.stringify(r.action),now).run();await activity(env,"ai_manager_preview","ai",id,null,null,r.provider);return json({ok:true,id,provider:r.provider,summary:r.summary,action:r.action},200,NO_STORE);}
async function aiManagerDecide(env,id,approve){await ensureAiQueue(env);const row=await env.DB.prepare("SELECT * FROM ai_manager_queue WHERE id=?1").bind(id).first();if(!row)return err(404,"not_found","Instruction not found.");if(row.status!=="pending")return err(409,"done","This instruction is already decided.");const action=JSON.parse(row.action_json||"{}");if(approve){if(action.type==="tournament_update"){const st=await loadSettings(env);const cur=st["tournament.data"]||{};const d=action.data||{};const next={...cur};for(const k of ["name","prize","rules","schedule","ranking"])if(d[k]!==undefined)next[k]=d[k];await setSetting(env,"tournament.data",next,true);}else if(action.type==="spotlight_video"){const d=action.data||{};const v=await env.DB.prepare("SELECT id,title FROM videos WHERE id=?1 AND status='approved'").bind(String(d.video_id||"")).first();if(!v)return err(400,"invalid_spotlight_video","Spotlight video must be an approved video.");await setSetting(env,"spotlight.video_id",v.id,true);await setSetting(env,"spotlight.name",String(d.name||v.title||"").slice(0,120),true);await setSetting(env,"spotlight.description",String(d.description||"").slice(0,500),true);await setSetting(env,"spotlight.image_url","",true);}else if(action.type==="announcement"){const d=action.data||{};const now=Math.floor(Date.now()/1000);await env.DB.prepare("INSERT INTO announcements (id,title,body,is_active,sort_order,created_at,updated_at) VALUES (?1,?2,?3,1,0,?4,?4)").bind(crypto.randomUUID(),String(d.title||"Announcement").slice(0,120),String(d.body||"").slice(0,1000),now).run();}}await env.DB.prepare("UPDATE ai_manager_queue SET status=?2,updated_at=?3 WHERE id=?1").bind(id,approve?"approved":"rejected",Math.floor(Date.now()/1000)).run();await activity(env,approve?"ai_manager_approved":"ai_manager_rejected","ai",id);return json({ok:true},200,NO_STORE);}

async function requireAdmin(env, request, mutation) {
  const s = await loadSettings(env);
  const user = await currentUser(env, request);
  if (!user) return { error: err(401, "unauthorized", "Please sign in with an approved admin account.") };
  if (!isAdminUser(user)) return { error: err(403, "admin_only", "Admin access only. The Owner or a Super Admin must approve your account first.") };
  if (mutation) {
    const origin = request.headers.get("origin");
    if (origin) {
      let originHost = null;
      try {
        originHost = new URL(origin).host;
      } catch {
      }
      if (originHost !== new URL(request.url).host) return { error: err(403, "bad_origin", "Request rejected.") };
    }
  }
  return { settings: s, user };
}
// Owner + Super Admin gate (Manage Admins, Menu On/Off, Welcome Card).
// Normal Admin is blocked here. Error code stays owner_only for compat.
function requireSuperAdmin(auth) {
  return canManageAdmins(auth && auth.user) ? null
    : err(403, "owner_only", "Only the Owner or a Super Admin can do this.");
}
// v92 public Staff list: visitors (no login) see Owner > Super Admin >
// Admin with photo + name + role only. Email/id/private fields are never
// selected into the response. NO_STORE + fresh DB read, so a role change
// shows in the list immediately. Manage Admins stays private Owner/Super.
async function publicStaff(env, request) {
  await ensureUsersTable(env);
  const { results } = await env.DB.prepare(
    "SELECT id, username, email, display_name, name_style_json, photo_data, is_admin, is_super_admin FROM users WHERE is_admin = 1 OR is_super_admin = 1 OR lower(trim(coalesce(email,''))) = ?1 LIMIT 500"
  ).bind(OWNER_EMAIL).all();
  const me = request ? await currentUser(env, request) : null;
  const rank = (u) => isOwnerUser(u) ? 0 : isSuperAdminUser(u) ? 1 : 2;
  const staff = results
    .filter((u) => isAdminUser(u))
    .sort((a, b) => rank(a) - rank(b) || String(a.username || "").localeCompare(String(b.username || "")))
    .map((u) => ({ username: u.username, display_name: staffDisplayNameOf(u), name_style: staffNameStyleOf(u),
      is_self: !!(me && me.id === u.id && isAdminUser(me)), photo: u.photo_data || null,
      is_admin: true, is_owner: isOwnerUser(u), is_super_admin: isSuperAdminUser(u),
      role: roleOf(u) }));
  return json({ staff }, 200, NO_STORE);
}
async function adminUsersList(env) {
  await ensureUsersTable(env);
  const { results } = await env.DB.prepare(
    "SELECT id, username, email, is_admin, is_super_admin, photo_data, created_at, admin_approved_at FROM users ORDER BY created_at ASC LIMIT 500"
  ).all();
  return json({ users: results.map((u) => ({ id: u.id, username: u.username, email: u.email || null, photo: u.photo_data || null,
    is_admin: isAdminUser(u), is_owner: isOwnerUser(u), is_super_admin: isSuperAdminUser(u),
    role: roleOf(u),
    created_at: u.created_at, admin_approved_at: u.admin_approved_at || null })) }, 200, NO_STORE);
}
// Role actions (Owner or Super Admin actor only):
//   approve      -> Make Admin        (is_admin=1, super flag kept)
//   revoke       -> Remove Admin      (is_admin=0, is_super_admin=0)
//   make-super   -> Make Super Admin  (is_admin=1, is_super_admin=1)
//   remove-super -> Remove Super Admin (is_super_admin=0, stays Admin)
// The Owner account can never be changed/removed/demoted by anyone,
// including the Owner and any Super Admin (403 owner_protected).
async function adminUserApprove(env, auth, id, action) {
  const denied = requireSuperAdmin(auth);
  if (denied) return denied;
  await ensureUsersTable(env);
  const target = await env.DB.prepare("SELECT id, username, email, is_admin, is_super_admin FROM users WHERE id = ?1").bind(id).first();
  if (!target) return err(404, "not_found", "Account not found.");
  if (isOwnerUser(target)) {
    return err(403, "owner_protected", "The Owner account can never be removed or changed.");
  }
  let isAdmin = Number(target.is_admin) === 1 ? 1 : 0;
  let isSuper = Number(target.is_super_admin) === 1 ? 1 : 0;
  if (action === "approve") isAdmin = 1;
  else if (action === "revoke") { isAdmin = 0; isSuper = 0; }
  else if (action === "make-super") { isAdmin = 1; isSuper = 1; }
  else if (action === "remove-super") { isSuper = 0; isAdmin = 1; }
  else return err(400, "invalid_role_action", "Unknown role action.");
  const now = nowSec();
  await env.DB.prepare("UPDATE users SET is_admin = ?2, is_super_admin = ?3, admin_approved_by = ?4, admin_approved_at = ?5, updated_at = ?6 WHERE id = ?1")
    .bind(target.id, isAdmin, isSuper, isAdmin ? auth.user.id : null, isAdmin ? now : null, now).run();
  const after = { ...target, is_admin: isAdmin, is_super_admin: isSuper };
  await activity(env, "admin_role_" + action.replace("-", "_"), "user", target.id, roleOf(target), roleOf(after),
    `username=${target.username} email=${target.email || ""} by=${auth.user.email || auth.user.username} by_role=${roleOf(auth.user)}`);
  return json({ ok: true, user: { id: target.id, username: target.username, email: target.email || null,
    is_admin: isAdminUser(after), is_owner: false, is_super_admin: isSuperAdminUser(after), role: roleOf(after) } }, 200, NO_STORE);
}

async function ensureVideoVisibility(env) {
  const { results } = await env.DB.prepare("PRAGMA table_info(videos)").all();
  if (!results.some((r) => r.name === "is_public")) {
    await env.DB.prepare("ALTER TABLE videos ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0").run();
  }
}
async function adminVideoVisibility(env, request, id) {
  await ensureVideoVisibility(env);
  const body = await bodyJson(request);
  const isPublic = body.is_public === true ? 1 : 0;
  const row = await env.DB.prepare("UPDATE videos SET is_public = ?2, updated_at = ?3 WHERE id = ?1 AND status = 'approved' RETURNING id").bind(id, isPublic, nowSec()).first();
  if (!row) return err(404, "not_found", "Approved video not found.");
  await activity(env, isPublic ? "video_shown" : "video_hidden", "video", id);
  return json({ ok: true, video_id: id, is_public: !!isPublic }, 200, NO_STORE);
}
async function adminVideos(env, url) {
  await ensureVideoVisibility(env);
  const status = url.searchParams.get("status") || "pending";
  if (!["pending", "approved", "rejected", "uploading"].includes(status)) {
    return err(400, "invalid_status", "Invalid status.");
  }
  if (status === "pending") {
    try {
      await cleanupExpiredUploads(env, 5);
    } catch {
    }
  }
  const { results } = await env.DB.prepare(
    `SELECT id, status, title, ludo_username, video_date, content_type, size_bytes, reject_reason, created_at, reviewed_at, is_public
     FROM videos WHERE status = ?1 ORDER BY created_at DESC LIMIT 20`
  ).bind(status).all();
  return json({ videos: results }, 200, NO_STORE);
}
async function adminPreview(env, id) {
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  const key = v.status === "approved" ? v.approved_key : v.pending_key;
  if (!key) return err(404, "not_found", "Video file not found.");
  const url = await presign(b2Config(env), "GET", key, 300);
  return new Response(null, { status: 302, headers: { location: url, ...NO_STORE } });
}
async function adminApprove(env, id) {
  await ensureVideoVisibility(env);
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  if (v.status === "approved") return json({ video_id: id, status: "approved" }, 200, NO_STORE);
  if (v.status !== "pending") return err(409, "not_pending", "This video is not pending.");
  const s = await loadSettings(env);
  const caps = capsOf(s);
  const claimed = await env.DB.prepare(
    "UPDATE videos SET status = 'approving', updated_at = ?2 WHERE id = ?1 AND status = 'pending' RETURNING id"
  ).bind(id, nowSec()).first();
  if (!claimed) return err(409, "already_reviewed", "This video was already reviewed.");
  const moved = await env.DB.prepare(
    `UPDATE storage_totals
     SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1), approved_bytes = approved_bytes + ?1
     WHERE id = 1 AND approved_bytes + ?1 <= ?2 RETURNING approved_bytes`
  ).bind(v.size_bytes, caps["caps.approved_cap_mb"] * MB).first();
  if (!moved) {
    await env.DB.prepare("UPDATE videos SET status = 'pending', updated_at = ?2 WHERE id = ?1 AND status = 'approving'").bind(id, nowSec()).run();
    return err(503, "approved_storage_full", "Approved video storage is full. Delete some approved videos first.");
  }
  const cfg = b2Config(env);
  const ext = VIDEO_TYPES[v.content_type];
  const approvedKey = `approved/${id}.${ext}`;
  try {
    await b2Copy(cfg, v.pending_key, approvedKey);
    const head = await b2Head(cfg, approvedKey);
    await env.DB.prepare(
      `UPDATE videos SET status = 'approved', is_public = 0, approved_key = ?2, approved_etag = ?3,
         size_bytes = ?4, reviewed_at = ?5, updated_at = ?5 WHERE id = ?1 AND status = 'approving'`
    ).bind(id, approvedKey, head ? head.etag : v.pending_etag, head ? head.size : v.size_bytes, nowSec()).run();
  } catch (e) {
    await env.DB.prepare(
      `UPDATE storage_totals SET pending_reserved_bytes = pending_reserved_bytes + ?1,
         approved_bytes = MAX(0, approved_bytes - ?1) WHERE id = 1`
    ).bind(v.size_bytes).run();
    await env.DB.prepare("UPDATE videos SET status = 'pending', updated_at = ?2 WHERE id = ?1 AND status = 'approving'").bind(id, nowSec()).run();
    throw e;
  }
  try {
    await b2Delete(cfg, v.pending_key);
  } catch {
  }
  await activity(env, "video_approved", "video", id, "pending", "approved");
  return json({ video_id: id, status: "approved" }, 200, NO_STORE);
}
async function adminReject(env, request, id) {
  const body = await bodyJson(request);
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  if (v.status === "rejected") return json({ video_id: id, status: "rejected" }, 200, NO_STORE);
  if (v.status !== "pending") return err(409, "not_pending", "This video is not pending.");
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'rejected', reject_reason = ?2, reviewed_at = ?3, updated_at = ?3
     WHERE id = ?1 AND status = 'pending' RETURNING size_bytes`
  ).bind(id, cleanStr(body.reason, 300) || null, nowSec()).first();
  if (!claimed) return err(409, "already_reviewed", "This video was already reviewed.");
  await env.DB.prepare(
    "UPDATE storage_totals SET pending_reserved_bytes = MAX(0, pending_reserved_bytes - ?1) WHERE id = 1"
  ).bind(claimed.size_bytes).run();
  if (v.pending_key) {
    try {
      await b2Delete(b2Config(env), v.pending_key);
    } catch {
    }
  }
  await activity(env, "video_rejected", "video", id, "pending", "rejected");
  return json({ video_id: id, status: "rejected" }, 200, NO_STORE);
}
async function adminDeleteVideo(env, id) {
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  if (v.status === "deleted") return json({ video_id: id, status: "deleted" }, 200, NO_STORE);
  if (v.status !== "approved") return err(409, "not_approved", "Only approved videos can be deleted this way. Reject pending videos instead.");
  const claimed = await env.DB.prepare(
    `UPDATE videos SET status = 'deleted', reviewed_at = ?2, updated_at = ?2
     WHERE id = ?1 AND status = 'approved' RETURNING size_bytes`
  ).bind(id, nowSec()).first();
  if (!claimed) return err(409, "already_reviewed", "This video was already reviewed.");
  await env.DB.prepare(
    "UPDATE storage_totals SET approved_bytes = MAX(0, approved_bytes - ?1) WHERE id = 1"
  ).bind(claimed.size_bytes).run();
  if (v.approved_key) {
    try {
      await b2Delete(b2Config(env), v.approved_key);
    } catch {
    }
  }
  await purgeMediaCache(v);
  await activity(env, "video_deleted", "video", id, "approved", "deleted");
  return json({ video_id: id, status: "deleted" }, 200, NO_STORE);
}
async function adminEditVideo(env, request, id) {
  const body = await bodyJson(request);
  const v = await env.DB.prepare("SELECT * FROM videos WHERE id = ?1").bind(id).first();
  if (!v) return err(404, "not_found", "Video not found.");
  const title = body.title !== void 0 ? cleanStr(body.title, 80) : v.title;
  const videoDate = body.video_date !== void 0 ? cleanStr(body.video_date, 10) : v.video_date;
  if (!title) return err(400, "invalid_title", "Please enter a video title.");
  if (!validVideoDate(videoDate)) return err(400, "invalid_date", "Please choose a valid video date.");
  await env.DB.prepare("UPDATE videos SET title = ?2, video_date = ?3, updated_at = ?4 WHERE id = ?1").bind(id, title, videoDate, nowSec()).run();
  await activity(env, "video_edited", "video", id, v.video_date, videoDate);
  return json({ video_id: id, title, video_date: videoDate }, 200, NO_STORE);
}
var USERNAME_RE = /^[a-zA-Z0-9_.-]{3,24}$/;
async function ensureUsersTable(env) {
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
    session_version INTEGER NOT NULL DEFAULT 1, photo_data TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)`).run();
  try {
    await env.DB.prepare("ALTER TABLE users ADD COLUMN photo_data TEXT").run();
  } catch {
  }
  try {
    await env.DB.prepare("ALTER TABLE users ADD COLUMN email TEXT").run();
  } catch {
  }
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN google_sub TEXT").run(); } catch {}
  await env.DB.prepare("CREATE UNIQUE INDEX IF NOT EXISTS users_google_sub ON users (google_sub) WHERE google_sub IS NOT NULL").run();
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN facebook_id TEXT").run(); } catch {}
  await env.DB.prepare("CREATE UNIQUE INDEX IF NOT EXISTS users_facebook_id ON users (facebook_id) WHERE facebook_id IS NOT NULL").run();
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0").run(); } catch {}
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN is_super_admin INTEGER NOT NULL DEFAULT 0").run(); } catch {}
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN admin_approved_by TEXT").run(); } catch {}
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN admin_approved_at INTEGER").run(); } catch {}
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN display_name TEXT").run(); } catch {}
  try { await env.DB.prepare("ALTER TABLE users ADD COLUMN name_style_json TEXT").run(); } catch {}
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS password_reset_codes (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, code_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    used INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)`).run();
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS pending_registrations (
    id TEXT PRIMARY KEY, username TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL,
    code_hash TEXT NOT NULL, expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL)`).run();
}
async function userRegister(env, request) {
  if (!sessionSecretOk(env)) return authUnavailable();
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const username = cleanStr(body.username, 24);
  const password = String(body.password || "");
  const confirm = String(body.confirm_password || "");
  const email = cleanStr(body.email, 120).toLowerCase();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return err(400, "invalid_email", "Please enter a valid email address.");
  if (!USERNAME_RE.test(username)) return err(400, "invalid_username", "Username must be 3-24 characters: letters, numbers, dot, dash or underscore.");
  if (passwordTooLong(password) || passwordTooLong(confirm)) return passwordTooLongErr();
  if (password.length < 8) return err(400, "weak_password", "Password must be at least 8 characters.");
  if (password !== confirm) return err(400, "password_mismatch", "Passwords do not match. Please try again.");
  // v108: Cloudflare Turnstile captcha BEFORE any pending account is
  // created or any email code is sent. No captcha pass = no email.
  const regCaptcha = await verifyTurnstile(env, request, body.turnstile_token, "register");
  if (!regCaptcha.ok) return err(403, "turnstile_failed", regCaptcha.reason);
  const scope = await ipScope(env, request);
  if (!await reserveCounter(env, utcDay(), "user_register", scope, 10)) {
    return err(429, "rate_limited", "Too many attempts. Please try again later.");
  }
  const existing = await env.DB.prepare("SELECT id FROM users WHERE lower(username) = lower(?1)").bind(username).first();
  if (existing) return err(409, "username_taken", "This username is already taken. Please choose another.");
  const existingEmail = await env.DB.prepare("SELECT id FROM users WHERE lower(email) = lower(?1)").bind(email).first();
  if (existingEmail) return err(409, "email_taken", "This email is already registered. Please login or use another email.");
  const code = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1e6).padStart(6, "0");
  const codeHash = await hmacHex(env.SESSION_SECRET, "register:" + email + ":" + code);
  await env.DB.prepare("DELETE FROM pending_registrations WHERE lower(email) = lower(?1) OR lower(username) = lower(?2)").bind(email, username).run();
  await env.DB.prepare("INSERT INTO pending_registrations (id, username, email, password_hash, code_hash, expires_at, attempts, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, 0, ?7)").bind(uuid(), username, email, await hashUserPassword(password), codeHash, nowSec() + 600, nowSec()).run();
  if (!await sendResetEmail(env, email, code, "register")) return err(503, "email_failed", "We could not send the verification email. Please try again later.");
  return json({ ok: true, needs_code: true, message: "We sent a 6-digit code to your email. Enter it to finish registration." }, 200, NO_STORE);
}

// v107: progressive login protection (Velly rule): 5 failed password
// tries -> wait 1 minute, 5 more failed -> wait 10 minutes, after that
// an emailed 6-digit code is required before login completes. The bucket
// is per DEVICE (secure HttpOnly device cookie, random ID hashed
// server-side), not per account: an attacker locking their own device
// does not lock the owner out on another device. With no device cookie
// the bucket falls back to the IP. Honest limit: someone who clears
// cookies and gets a fresh device ID starts a fresh device bucket; the
// 20/hour per-IP cap and the email-code stage still slow them down.
// It also applies to unknown usernames so lock messages do not reveal
// whether an account exists. A successful login (normal or with code)
// clears that device's streak.

var DEVICE_COOKIE_RE = /^[A-Za-z0-9_-]{32,64}$/;
function deviceIdOf(request) {
  const id = parseCookies(request).jdc_device || "";
  return DEVICE_COOKIE_RE.test(id) ? id : null;
}
function newDeviceId() {
  return [...crypto.getRandomValues(new Uint8Array(24))].map((b) => b.toString(16).padStart(2, "0")).join("");
}
var deviceCookie = (id) => `jdc_device=${id}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=${365 * 86400}`;
function withDeviceCookie(res, id) {
  const out = new Response(res.body, res);
  out.headers.append("set-cookie", deviceCookie(id));
  return out;
}
async function loginGuardScope(env, request) {
  const id = deviceIdOf(request);
  return id ? await sha256Hex("login-device:" + id) : await sha256Hex("login-ip:" + await ipScope(env, request));
}
async function ensureLoginGuard(env) {
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS login_guard (
    scope TEXT PRIMARY KEY, fails INTEGER NOT NULL DEFAULT 0,
    stage INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0,
    code_hash TEXT, code_expires_at INTEGER NOT NULL DEFAULT 0,
    code_attempts INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL DEFAULT 0,
    pending_user_id TEXT)`).run();
  try { await env.DB.prepare("ALTER TABLE login_guard ADD COLUMN pending_user_id TEXT").run(); } catch {}
}
async function loginGuardRow(env, scope) {
  await ensureLoginGuard(env);
  return await env.DB.prepare("SELECT * FROM login_guard WHERE scope = ?1").bind(scope).first();
}
async function saveLoginGuard(env, scope, g) {
  await ensureLoginGuard(env);
  await env.DB.prepare(`INSERT INTO login_guard (scope, fails, stage, locked_until, code_hash, code_expires_at, code_attempts, updated_at, pending_user_id)
    VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
    ON CONFLICT(scope) DO UPDATE SET fails = ?2, stage = ?3, locked_until = ?4,
      code_hash = ?5, code_expires_at = ?6, code_attempts = ?7, updated_at = ?8, pending_user_id = ?9`)
    .bind(scope, g.fails, g.stage, g.locked_until, g.code_hash || null, g.code_expires_at || 0, g.code_attempts || 0, nowSec(), g.pending_user_id || null).run();
}
async function clearLoginGuard(env, scope) {
  try {
    await ensureLoginGuard(env);
    await env.DB.prepare("DELETE FROM login_guard WHERE scope = ?1").bind(scope).run();
  } catch {}
}
function loginLockResponse(waitSeconds) {
  const wait = Math.max(1, Math.ceil(waitSeconds));
  const label = wait >= 60 ? `${Math.ceil(wait / 60)} minute${Math.ceil(wait / 60) === 1 ? "" : "s"} (${wait} seconds)` : `${wait} second${wait === 1 ? "" : "s"}`;
  return json({ error: { code: "login_locked", message: `Too many incorrect attempts. Please wait ${label} and try again.` }, wait_seconds: wait, retry_after_seconds: wait }, 429, NO_STORE);
}

// v108: email-code gate shared by password / Google / Facebook login.
// Required (a) after the device bucket 10-minute stage for any user, and
// (b) on EVERY login for Owner and Super Admin only (Velly rule) -
// Admin and normal users keep the normal bucket flow with no code.
// Order: correct password / verified Google -> Cloudflare Turnstile
// captcha -> only then the 6-digit email code is sent -> code -> session.
// No captcha pass = no email sent. Email unavailable = fail closed,
// Forgot Password is the way back. Returns { response } when the login
// must stop here, or { ok: true } when the code verified.
async function loginCodeGate(env, request, user, guardScope, guard, body, logMethod) {
  const now = nowSec();
  const hourWindow = utcDay() + ":" + Math.floor(now / 3600);
  const g = guard
    ? { ...guard, stage: guard.stage >= 2 ? 3 : (guard.stage || 0), locked_until: 0 }
    : { fails: 0, stage: 0, locked_until: 0, code_hash: null, code_expires_at: 0, code_attempts: 0, pending_user_id: null };
  const loginCode = cleanStr(body.code, 6);
  if (loginCode) {
    if (!await reserveCounter(env, hourWindow, "user_login_code_try_ip", await ipScope(env, request), 20)) {
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(429, "rate_limited", "Too many code attempts. Please try again later.") };
    }
    // Claim one attempt atomically BEFORE comparing, so parallel guesses
    // cannot burst past the 5-try cap on a stale read.
    await ensureLoginGuard(env);
    const claimed = await env.DB.prepare(
      `UPDATE login_guard SET code_attempts = code_attempts + 1, updated_at = ?4
       WHERE scope = ?1 AND pending_user_id = ?2 AND code_hash IS NOT NULL
         AND code_expires_at >= ?3 AND code_attempts < 5
       RETURNING code_attempts, code_hash`
    ).bind(guardScope, user.id, now, now).first();
    const codeHash = await hmacHex(env.SESSION_SECRET, "login-code:" + user.id + ":" + loginCode);
    const codeOk = !!claimed && timingSafeEqual(codeHash, claimed.code_hash || "");
    if (!codeOk) {
      if (claimed && claimed.code_attempts >= 5) {
        await env.DB.prepare("UPDATE login_guard SET code_hash = NULL, code_expires_at = 0, code_attempts = 0, pending_user_id = NULL, updated_at = ?2 WHERE scope = ?1").bind(guardScope, now).run();
      }
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(401, "invalid_login_code", "This code is invalid or expired. Please sign in again to get a new code.") };
    }
    // Consume the code atomically so it cannot be replayed in parallel.
    const consumed = await env.DB.prepare(
      "UPDATE login_guard SET code_hash = NULL, code_expires_at = 0, code_attempts = 0, pending_user_id = NULL, updated_at = ?3 WHERE scope = ?1 AND code_hash = ?2 RETURNING scope"
    ).bind(guardScope, claimed.code_hash, now).first();
    if (!consumed) {
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(401, "invalid_login_code", "This code is invalid or expired. Please sign in again to get a new code.") };
    }
    return { ok: true };
  }
  const codeWaiting = g.pending_user_id === user.id && g.code_hash && g.code_expires_at >= now && (g.code_attempts || 0) < 5;
  if (!codeWaiting && !body.turnstile_token && !turnstileBypassed(env)) {
    await saveLoginGuard(env, guardScope, g);
    await recordLoginLog(env, request, user.username, "failed", logMethod);
    return { response: json({ needs_login_captcha: true, message: "For your security, please complete the verification. Then we will send a 6-digit code to your email." }, 200, NO_STORE) };
  }
  if (!codeWaiting) {
    const captcha = await verifyTurnstile(env, request, body.turnstile_token, "login-code");
    if (!captcha.ok) {
      await saveLoginGuard(env, guardScope, g);
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(403, "turnstile_failed", captcha.reason) };
    }
    if (!user.email) {
      await saveLoginGuard(env, guardScope, g);
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(503, "email_failed", "For your security, a code must be sent to your email, but no email is saved on this account. Please use Forgot Password or contact the admin.") };
    }
    const codeLimit = canManageAdmins(user) ? 10 : 3;
    if (!await reserveCounter(env, hourWindow, "user_login_code", guardScope, codeLimit)) {
      await saveLoginGuard(env, guardScope, g);
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(429, "rate_limited", "Too many code requests. Please try again later or use Forgot Password.") };
    }
    const code = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1e6).padStart(6, "0");
    if (!await sendResetEmail(env, user.email, code, "login")) {
      await saveLoginGuard(env, guardScope, g);
      await recordLoginLog(env, request, user.username, "failed", logMethod);
      return { response: err(503, "email_failed", "For your security, we tried to send a code to your email but it could not be sent. Please try again later or use Forgot Password.") };
    }
    g.code_hash = await hmacHex(env.SESSION_SECRET, "login-code:" + user.id + ":" + code);
    g.code_expires_at = now + 600;
    g.code_attempts = 0;
    g.pending_user_id = user.id;
  }
  await saveLoginGuard(env, guardScope, g);
  await recordLoginLog(env, request, user.username, "failed", logMethod);
  return { response: json({ needs_login_code: true, message: "For your security, we sent a 6-digit code to your email. Enter it to finish signing in." }, 200, NO_STORE) };
}
async function userLogin(env, request) {
  if (!sessionSecretOk(env)) return authUnavailable();
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const username = cleanStr(body.username, 24);
  const password = typeof body.password === "string" ? body.password : "";
  const loginCode = cleanStr(body.code, 6);
  const incomingDevice = deviceIdOf(request);
  const newDevice = incomingDevice ? null : newDeviceId();
  const done = (res) => newDevice ? withDeviceCookie(res, newDevice) : res;
  if (passwordTooLong(password)) {
    await recordLoginLog(env, request, username, "failed", "password");
    return done(passwordTooLongErr());
  }
  const scope = await ipScope(env, request);
  const hourWindow = utcDay() + ":" + Math.floor(nowSec() / 3600);
  if (!await reserveCounter(env, hourWindow, "user_login", scope, 20)) {
    await recordLoginLog(env, request, username, "failed", "password");
    return done(err(429, "rate_limited", "Too many login attempts. Please try again later."));
  }
  // v107 progressive guard: per-device bucket (hashed device cookie),
  // IP bucket fallback when the device cookie is missing/invalid.
  const guardScope = incomingDevice
    ? await sha256Hex("login-device:" + incomingDevice)
    : await sha256Hex("login-ip:" + scope);
  const now = nowSec();
  let guard = await loginGuardRow(env, guardScope);
  if (guard && guard.locked_until > now) {
    // Correct password also waits during the lock.
    await recordLoginLog(env, request, username, "failed", "password_lock");
    return done(loginLockResponse(guard.locked_until - now));
  }
  // The 10-minute lock has passed: from here the code stage applies,
  // whether this try has the right password or not.
  if (guard && guard.stage === 2) {
    guard = { ...guard, stage: 3, locked_until: 0 };
    await saveLoginGuard(env, guardScope, guard);
  }
  const user = await env.DB.prepare("SELECT * FROM users WHERE lower(username) = lower(?1)").bind(username).first();
  const passwordOk = await verifyUserPassword(password, user ? user.password_hash : DUMMY_PASSWORD_HASH);
  if (!user || !passwordOk) {
    const g = guard || { fails: 0, stage: 0, locked_until: 0, code_hash: null, code_expires_at: 0, code_attempts: 0 };
    g.fails = (g.fails || 0) + 1;
    g.locked_until = 0;
    let lockSeconds = 0;
    if (g.stage >= 3) {
      // Code stage: 5 more wrong passwords lock for 10 minutes again,
      // then the code is still required. No way around the code.
      if (g.fails >= 15) { g.fails = 10; lockSeconds = 600; }
    } else if (g.fails >= 10) {
      g.stage = 2; lockSeconds = 600;
    } else if (g.fails >= 5 && g.stage < 1) {
      g.stage = 1; lockSeconds = 60;
    } else if (g.fails >= 5 && g.stage === 1 && g.fails >= 10) {
      g.stage = 2; lockSeconds = 600;
    }
    if (lockSeconds) g.locked_until = now + lockSeconds;
    await saveLoginGuard(env, guardScope, g);
    await recordLoginLog(env, request, user ? user.username : username, "failed", lockSeconds ? "password_lock" : "password");
    if (lockSeconds) return done(loginLockResponse(lockSeconds));
    return done(err(401, "invalid_login", "Username or password is incorrect."));
  }
  // Password is correct. Email code required after the device bucket
  // 10-minute stage (any user) and on EVERY Owner/Super Admin login.
  if ((guard && guard.stage >= 2) || canManageAdmins(user)) {
    const gate = await loginCodeGate(env, request, user, guardScope, guard, body, "password_code");
    if (gate.response) return done(gate.response);
    await clearLoginGuard(env, guardScope);
    const codeToken = await makeUserSession(env, user);
    await recordLoginLog(env, request, user.username, "success", "password_code");
    return done(json({ ...publicUser(user) }, 200, { ...NO_STORE, "set-cookie": userCookie(codeToken) }));
  }
  await clearLoginGuard(env, guardScope);
  const token = await makeUserSession(env, user);
  await recordLoginLog(env, request, user.username, "success", "password");
  return done(json({ ...publicUser(user) }, 200, { ...NO_STORE, "set-cookie": userCookie(token) }));
}

function b64urlBytes(x){x=x.replace(/-/g,"+").replace(/_/g,"/");while(x.length%4)x+="=";return Uint8Array.from(atob(x),c=>c.charCodeAt(0));}
const DEFAULT_GOOGLE_CLIENT_ID = "431368375110-rem41432e7kcnlmesd9652e8t5d734ef.apps.googleusercontent.com";
function googleClientId(env){ return (env && env.GOOGLE_CLIENT_ID) || DEFAULT_GOOGLE_CLIENT_ID; }
async function verifyGoogleIdToken(env,token){
 if(!googleClientId(env))return null;
 const parts=String(token||"").split(".");if(parts.length!==3)return null;
 let head,payload;try{head=JSON.parse(new TextDecoder().decode(b64urlBytes(parts[0])));payload=JSON.parse(new TextDecoder().decode(b64urlBytes(parts[1])));}catch{return null;}
 if(head.alg!=="RS256"||!head.kid)return null;
 if(payload.aud!==googleClientId(env)||!["accounts.google.com","https://accounts.google.com"].includes(payload.iss)||!payload.exp||payload.exp<nowSec()||payload.email_verified!==true&&payload.email_verified!=="true"||!payload.sub||!payload.email)return null;
 const jwks=await (await fetch("https://www.googleapis.com/oauth2/v3/certs")).json();
 const jwk=(jwks.keys||[]).find(k=>k.kid===head.kid);if(!jwk)return null;
 const key=await crypto.subtle.importKey("jwk",jwk,{name:"RSASSA-PKCS1-v1_5",hash:"SHA-256"},false,["verify"]);
 const ok=await crypto.subtle.verify("RSASSA-PKCS1-v1_5",key,b64urlBytes(parts[2]),new TextEncoder().encode(parts[0]+"."+parts[1]));
 return ok?payload:null;
}
async function userGoogleLogin(env,request){
 if(!sessionSecretOk(env))return authUnavailable();
 await ensureUsersTable(env);
 if(!googleClientId(env)){await recordLoginLog(env,request,"Unknown","failed","google");return err(503,"google_not_configured","Google sign-in is not available yet.");}
 const body=await bodyJson(request);
 const claims=await verifyGoogleIdToken(env,body.credential);
 if(!claims){await recordLoginLog(env,request,"Unknown","failed","google");return err(401,"invalid_google_token","Google sign-in could not be verified. Please try again.");}
 const email=String(claims.email).toLowerCase();let isNew=false;
 let user=await env.DB.prepare("SELECT * FROM users WHERE google_sub=?1").bind(claims.sub).first();
 if(!user)user=await env.DB.prepare("SELECT * FROM users WHERE lower(email)=lower(?1)").bind(email).first();
 if(user){
   if(user.google_sub&&user.google_sub!==claims.sub){await recordLoginLog(env,request,user.username,"failed","google");return err(409,"google_link_conflict","This email is linked to another Google account.");}
   if(!user.google_sub)await env.DB.prepare("UPDATE users SET google_sub=?2,email=COALESCE(email,?3),updated_at=?4 WHERE id=?1").bind(user.id,claims.sub,email,nowSec()).run();
 }else{
   let base=(String(claims.name||email.split("@")[0]).replace(/[^a-zA-Z0-9_.-]/g,"").slice(0,20)||"user");if(base.length<3)base+="410";
   let username=base;
   for(let i=0;await env.DB.prepare("SELECT id FROM users WHERE lower(username)=lower(?1)").bind(username).first();i++)username=(base.slice(0,18)+String(i+1)).slice(0,24);
   user={id:uuid(),username,email,photo_data:claims.picture||null,session_version:1};isNew=true;
   await env.DB.prepare("INSERT INTO users (id,username,email,google_sub,password_hash,session_version,created_at,updated_at) VALUES (?1,?2,?3,?4,?5,1,?6,?6)").bind(user.id,username,email,claims.sub,await hashUserPassword(uuid()+uuid()),nowSec()).run();
 }
 const googleUser={...user,email:user.email||email};
 if(canManageAdmins(googleUser)){
   const guardScope=await loginGuardScope(env,request);
   const gate=await loginCodeGate(env,request,googleUser,guardScope,await loginGuardRow(env,guardScope),body,"password_code");
   if(gate.response)return gate.response;
   await clearLoginGuard(env,guardScope);
 }
 const token=await makeUserSession(env,user);
 await recordLoginLog(env,request,user.username,"success","google");
 return json({...publicUser(googleUser),is_new:isNew},200,{...NO_STORE,"set-cookie":userCookie(token)});
}

async function userFacebookLogin(env,request){
 if(!sessionSecretOk(env))return authUnavailable();
 await ensureUsersTable(env);
 if(!env.FACEBOOK_APP_ID||!env.FACEBOOK_APP_SECRET){await recordLoginLog(env,request,"Unknown","failed","facebook");return err(503,"facebook_not_configured","Facebook sign-in is not available yet.");}
 const body=await bodyJson(request);const token=String(body.access_token||"");
 if(!token||token.length>2000){await recordLoginLog(env,request,"Unknown","failed","facebook");return err(401,"invalid_facebook_token","Facebook sign-in could not be verified. Please try again.");}
 const appToken=env.FACEBOOK_APP_ID+"|"+env.FACEBOOK_APP_SECRET;
 const debugUrl="https://graph.facebook.com/debug_token?input_token="+encodeURIComponent(token)+"&access_token="+encodeURIComponent(appToken);
 let debug;try{debug=await (await fetch(debugUrl)).json();}catch{await recordLoginLog(env,request,"Unknown","failed","facebook");return err(502,"facebook_unavailable","Facebook sign-in is unavailable. Please try again later.");}
 const d=debug&&debug.data;
 if(!d||d.is_valid!==true||String(d.app_id)!==String(env.FACEBOOK_APP_ID)||!d.user_id||(d.expires_at&&d.expires_at<nowSec())){await recordLoginLog(env,request,"Unknown","failed","facebook");return err(401,"invalid_facebook_token","Facebook sign-in could not be verified. Please try again.");}
 let me;try{me=await (await fetch("https://graph.facebook.com/me?fields=id,name,email,picture.type(large)&access_token="+encodeURIComponent(token))).json();}catch{await recordLoginLog(env,request,"Unknown","failed","facebook");return err(502,"facebook_unavailable","Facebook sign-in is unavailable. Please try again later.");}
 if(!me||String(me.id)!==String(d.user_id)){await recordLoginLog(env,request,"Unknown","failed","facebook");return err(401,"invalid_facebook_token","Facebook sign-in could not be verified. Please try again.");}
 const email=me.email?String(me.email).toLowerCase():null;
 const picture=me.picture&&me.picture.data&&me.picture.data.url?String(me.picture.data.url):null;
 let isNew=false;let user=await env.DB.prepare("SELECT * FROM users WHERE facebook_id=?1").bind(String(me.id)).first();
 if(!user&&email)user=await env.DB.prepare("SELECT * FROM users WHERE lower(email)=lower(?1)").bind(email).first();
 if(user){
   if(user.facebook_id&&String(user.facebook_id)!==String(me.id)){await recordLoginLog(env,request,user.username,"failed","facebook");return err(409,"facebook_link_conflict","This email is linked to another Facebook account.");}
   await env.DB.prepare("UPDATE users SET facebook_id=?2,email=COALESCE(email,?3),photo_data=COALESCE(photo_data,?4),updated_at=?5 WHERE id=?1").bind(user.id,String(me.id),email,picture,nowSec()).run();
 }else{
   let base=(String(me.name||(email?email.split("@")[0]:"user")).replace(/[^a-zA-Z0-9_.-]/g,"").slice(0,20)||"user");if(base.length<3)base+="410";
   let username=base;
   for(let i=0;await env.DB.prepare("SELECT id FROM users WHERE lower(username)=lower(?1)").bind(username).first();i++)username=(base.slice(0,18)+String(i+1)).slice(0,24);
   user={id:uuid(),username,email,photo_data:picture,session_version:1};isNew=true;
   await env.DB.prepare("INSERT INTO users (id,username,email,facebook_id,photo_data,password_hash,session_version,created_at,updated_at) VALUES (?1,?2,?3,?4,?5,?6,1,?7,?7)").bind(user.id,username,email,String(me.id),picture,await hashUserPassword(uuid()+uuid()),nowSec()).run();
 }
 const fbUser={...user,email:user.email||email};
 if(canManageAdmins(fbUser)){
   const guardScope=await loginGuardScope(env,request);
   const gate=await loginCodeGate(env,request,fbUser,guardScope,await loginGuardRow(env,guardScope),body,"password_code");
   if(gate.response)return gate.response;
   await clearLoginGuard(env,guardScope);
 }
 const session=await makeUserSession(env,user);
 await recordLoginLog(env,request,user.username,"success","facebook");
 return json({...publicUser({...user,email:user.email||email,photo_data:user.photo_data||picture||null}),is_new:isNew},200,{...NO_STORE,"set-cookie":userCookie(session)});
}
async function userMe(env, request) {
  await ensureUsersTable(env);
  const data = await readUserSession(env, parseCookies(request).jdc_user);
  if (!data) return json({ user: null }, 200, NO_STORE);
  const user = await env.DB.prepare("SELECT id, username, email, display_name, name_style_json, is_admin, is_super_admin, session_version, photo_data FROM users WHERE id = ?1").bind(data.uid).first();
  if (!user || user.session_version !== data.ver) return json({ user: null }, 200, NO_STORE);
  return json({ user: publicUser(user) }, 200, NO_STORE);
}
async function userResetPassword(env, request) {
  // Change-password is a signed-in action only. Knowing/guessing a
  // username + current password from a guest request must never change
  // the password or bump session_version (that bypassed the Owner/Super
  // every-login email code). The UI has no guest change-password form;
  // signed-out recovery stays on forgot-password + email code.
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const username = cleanStr(body.username, 24);
  const password = String(body.password || "");
  const confirm = String(body.confirm_password || "");
  const current = String(body.current_password || "");
  if (passwordTooLong(password) || passwordTooLong(confirm) || passwordTooLong(current)) return passwordTooLongErr();
  if (password.length < 8) return err(400, "weak_password", "Password must be at least 8 characters.");
  if (password !== confirm) return err(400, "password_mismatch", "Passwords do not match. Please try again.");
  const sessionUser = await currentUser(env, request);
  if (!sessionUser) return err(401, "not_logged_in", "Please sign in first to change your password.");
  if (username && username.toLowerCase() !== String(sessionUser.username || "").toLowerCase()) {
    return err(403, "not_your_account", "You can change only your own password.");
  }
  const hourWindow = utcDay() + ":" + Math.floor(nowSec() / 3600);
  if (!await reserveCounter(env, hourWindow, "user_change_pw", await ipScope(env, request), 10)) {
    return err(429, "rate_limited", "Too many attempts. Please try again later.");
  }
  if (!await reserveCounter(env, hourWindow, "user_change_pw_user", sessionUser.id, 5)) {
    return err(429, "rate_limited", "Too many attempts. Please try again later.");
  }
  const user = await env.DB.prepare("SELECT * FROM users WHERE id = ?1").bind(sessionUser.id).first();
  const currentOk = await verifyUserPassword(current, user ? user.password_hash : DUMMY_PASSWORD_HASH);
  if (!user || !currentOk) {
    await recordLoginLog(env, request, sessionUser.username, "failed", "password");
    return err(401, "invalid_login", "Current password is incorrect.");
  }
  await env.DB.prepare("UPDATE users SET password_hash = ?2, session_version = session_version + 1, updated_at = ?3 WHERE id = ?1").bind(user.id, await hashUserPassword(password), nowSec()).run();
  try { await activity(env, "password_changed", "user", user.id, null, null, { username: user.username }); } catch {}
  await recordLoginLog(env, request, user.username, "success", "password");
  return json({ ok: true }, 200, { ...NO_STORE, "set-cookie": clearUserCookie });
}
async function userPhoto(env, request) {
  await ensureUsersTable(env);
  const data = await readUserSession(env, parseCookies(request).jdc_user);
  if (!data) return err(401, "not_logged_in", "Please login first.");
  const user = await env.DB.prepare("SELECT id, session_version FROM users WHERE id = ?1").bind(data.uid).first();
  if (!user || user.session_version !== data.ver) return err(401, "not_logged_in", "Please login first.");
  if (request.method === "DELETE") {
    await env.DB.prepare("UPDATE users SET photo_data = NULL, updated_at = ?2 WHERE id = ?1").bind(user.id, nowSec()).run();
    return json({ ok: true, photo: null }, 200, NO_STORE);
  }
  const body = await bodyJson(request);
  const photo = String(body.photo || "");
  const m = photo.match(/^data:image\/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)$/);
  if (!m) return err(400, "invalid_photo", "Only JPG, PNG or WebP profile photos are allowed.");
  if (photo.length > 4e5) return err(400, "photo_too_large", "Profile photo is too large. Please choose a smaller photo (under 300 KB).");
  let head;
  try {
    head = atob(m[2].slice(0, 24));
  } catch {
    return err(400, "invalid_photo", "This photo file is not valid.");
  }
  const b = [...head].map((c) => c.charCodeAt(0));
  const okMagic = m[1] === "jpeg" && b[0] === 255 && b[1] === 216 || m[1] === "png" && b[0] === 137 && b[1] === 80 || m[1] === "webp" && head.startsWith("RIFF");
  if (!okMagic) return err(400, "invalid_photo", "This photo file is not valid.");
  await env.DB.prepare("UPDATE users SET photo_data = ?2, updated_at = ?3 WHERE id = ?1").bind(user.id, photo, nowSec()).run();
  return json({ ok: true, photo }, 200, NO_STORE);
}
async function sendResetEmail(env, email, code, kind = "reset") {
  if (!env.BREVO_API_KEY || !env.EMAIL_FROM) return false;
  try {
    const r = await fetch("https://api.brevo.com/v3/smtp/email", {
      method: "POST",
      headers: { "api-key": env.BREVO_API_KEY.trim(), "content-type": "application/json" },
      body: JSON.stringify({
        sender: { email: env.EMAIL_FROM, name: "410 JUTTDONTCARE" },
        to: [{ email }],
        subject: kind === "register" ? "Your registration verification code" : kind === "login" ? "Your sign-in verification code" : "Your password reset code",
        textContent: kind === "register" ? `Welcome to 410 JUTTDONTCARE. Your registration verification code is ${code}. Enter it to finish creating your account. It expires in 10 minutes.` : kind === "login" ? `Your 410 JUTTDONTCARE sign-in verification code is ${code}. Enter it to finish signing in. It expires in 10 minutes. If you did not try to sign in, change your password.` : `Your 410 JUTTDONTCARE password reset code is ${code}. Enter it to set a new password. It expires in 10 minutes. If you did not request this, ignore this email.`
      })
    });
    return r.ok;
  } catch {
    return false;
  }
}
async function userForgotPassword(env, request) {
  if (!sessionSecretOk(env)) return authUnavailable();
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const email = cleanStr(body.email, 120).toLowerCase();
  // v108: Cloudflare Turnstile captcha BEFORE any reset code email is
  // sent (checked before the account lookup, so it reveals nothing).
  const forgotCaptcha = await verifyTurnstile(env, request, body.turnstile_token, "forgot-password");
  if (!forgotCaptcha.ok) return err(403, "turnstile_failed", forgotCaptcha.reason);
  const scope = await ipScope(env, request);
  if (!await reserveCounter(env, utcDay() + ":" + Math.floor(nowSec() / 3600), "user_forgot", scope, 5)) {
    return err(429, "rate_limited", "Too many reset requests. Please try again later.");
  }
  const user = await env.DB.prepare("SELECT id, email FROM users WHERE lower(email) = lower(?1)").bind(email).first();
  const answer = json({ ok: true, message: "If this email is registered, a reset code has been sent." }, 200, NO_STORE);
  if (!user) return answer;
  if (!await reserveCounter(env, utcDay() + ":" + Math.floor(nowSec() / 3600), "user_forgot_user", user.id, 3)) return answer;
  const code = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1e6).padStart(6, "0");
  const codeHash = await hmacHex(env.SESSION_SECRET, "reset:" + user.id + ":" + code);
  await env.DB.prepare("UPDATE password_reset_codes SET used = 1 WHERE user_id = ?1 AND used = 0").bind(user.id).run();
  await env.DB.prepare("INSERT INTO password_reset_codes (id, user_id, code_hash, expires_at, attempts, used, created_at) VALUES (?1, ?2, ?3, ?4, 0, 0, ?5)").bind(uuid(), user.id, codeHash, nowSec() + 600, nowSec()).run();
  await sendResetEmail(env, user.email, code);
  return answer;
}
async function userResetWithCode(env, request) {
  if (!sessionSecretOk(env)) return authUnavailable();
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const email = cleanStr(body.email, 120).toLowerCase();
  const code = cleanStr(body.code, 6);
  const password = String(body.password || "");
  const confirm = String(body.confirm_password || "");
  if (passwordTooLong(password) || passwordTooLong(confirm)) return passwordTooLongErr();
  if (password.length < 8) return err(400, "weak_password", "Password must be at least 8 characters.");
  if (password !== confirm) return err(400, "password_mismatch", "Passwords do not match. Please try again.");
  if (!await reserveCounter(env, utcDay() + ":" + Math.floor(nowSec() / 3600), "user_reset_code_try_ip", await ipScope(env, request), 20)) {
    return err(429, "rate_limited", "Too many code attempts. Please try again later.");
  }
  const user = await env.DB.prepare("SELECT id FROM users WHERE lower(email) = lower(?1)").bind(email).first();
  if (!user) return err(400, "invalid_code", "This reset code is invalid or expired. Please request a new code.");
  const row = await env.DB.prepare("SELECT * FROM password_reset_codes WHERE user_id = ?1 AND used = 0 ORDER BY created_at DESC LIMIT 1").bind(user.id).first();
  if (!row || row.expires_at < nowSec()) {
    return err(400, "invalid_code", "This reset code is invalid or expired. Please request a new code.");
  }
  // Atomic attempt claim before comparing (parallel guesses share the cap).
  const claimed = await env.DB.prepare(
    "UPDATE password_reset_codes SET attempts = attempts + 1 WHERE id = ?1 AND used = 0 AND attempts < 5 AND expires_at >= ?2 RETURNING attempts, code_hash"
  ).bind(row.id, nowSec()).first();
  if (!claimed) return err(400, "invalid_code", "This reset code is invalid or expired. Please request a new code.");
  const codeHash = await hmacHex(env.SESSION_SECRET, "reset:" + user.id + ":" + code);
  if (!timingSafeEqual(codeHash, claimed.code_hash)) {
    return err(400, "invalid_code", "This reset code is invalid or expired. Please request a new code.");
  }
  const consumed = await env.DB.prepare("UPDATE password_reset_codes SET used = 1 WHERE id = ?1 AND used = 0 RETURNING id").bind(row.id).first();
  if (!consumed) return err(400, "invalid_code", "This reset code is invalid or expired. Please request a new code.");
  await env.DB.prepare("UPDATE users SET password_hash = ?2, session_version = session_version + 1, updated_at = ?3 WHERE id = ?1").bind(user.id, await hashUserPassword(password), nowSec()).run();
  await clearLoginGuard(env, await loginGuardScope(env, request));
  return json({ ok: true }, 200, { ...NO_STORE, "set-cookie": clearUserCookie });
}
async function userVerifyRegistration(env, request) {
  if (!sessionSecretOk(env)) return authUnavailable();
  await ensureUsersTable(env);
  const body = await bodyJson(request);
  const email = cleanStr(body.email, 120).toLowerCase();
  const code = cleanStr(body.code, 6);
  if (!await reserveCounter(env, utcDay() + ":" + Math.floor(nowSec() / 3600), "user_verify_code_try_ip", await ipScope(env, request), 20)) {
    return err(429, "rate_limited", "Too many code attempts. Please try again later.");
  }
  const row = await env.DB.prepare("SELECT * FROM pending_registrations WHERE lower(email) = lower(?1) ORDER BY created_at DESC LIMIT 1").bind(email).first();
  if (!row || row.expires_at < nowSec()) {
    return err(400, "invalid_code", "This code is invalid or expired. Please register again to get a new code.");
  }
  const claimed = await env.DB.prepare(
    "UPDATE pending_registrations SET attempts = attempts + 1 WHERE id = ?1 AND attempts < 5 AND expires_at >= ?2 RETURNING attempts, code_hash"
  ).bind(row.id, nowSec()).first();
  if (!claimed) return err(400, "invalid_code", "This code is invalid or expired. Please register again to get a new code.");
  const codeHash = await hmacHex(env.SESSION_SECRET, "register:" + email + ":" + code);
  if (!timingSafeEqual(codeHash, claimed.code_hash)) {
    return err(400, "invalid_code", "This code is invalid or expired. Please register again to get a new code.");
  }
  const consumedPending = await env.DB.prepare("DELETE FROM pending_registrations WHERE id = ?1 RETURNING id").bind(row.id).first();
  if (!consumedPending) return err(400, "invalid_code", "This code is invalid or expired. Please register again to get a new code.");
  const user = { id: uuid(), username: row.username, session_version: 1 };
  try {
    await env.DB.prepare("INSERT INTO users (id, username, email, password_hash, session_version, created_at, updated_at) VALUES (?1, ?2, ?3, ?4, 1, ?5, ?5)").bind(user.id, row.username, row.email, row.password_hash, nowSec()).run();
  } catch {
    return err(409, "username_taken", "This username or email is already registered.");
  }
  const token = await makeUserSession(env, user);
  return json({ ...publicUser({ username: user.username, email: row.email || null, photo_data: null, is_admin: 0 }) }, 201, { ...NO_STORE, "set-cookie": userCookie(token) });
}
async function adminTickets(env, url) {
  try {
    await env.DB.prepare("ALTER TABLE support_tickets ADD COLUMN seen_at INTEGER").run();
  } catch {
  }
  try {
    const cutoff = nowSec() - 2 * 24 * 3600;
    await env.DB.prepare(
      "DELETE FROM ticket_replies WHERE ticket_id IN (SELECT id FROM support_tickets WHERE status = 'done' AND seen_at IS NOT NULL AND closed_at IS NOT NULL AND seen_at < ?1 AND closed_at < ?1)"
    ).bind(cutoff).run();
    await env.DB.prepare(
      "DELETE FROM support_tickets WHERE status = 'done' AND seen_at IS NOT NULL AND closed_at IS NOT NULL AND seen_at < ?1 AND closed_at < ?1"
    ).bind(cutoff).run();
  } catch {
  }
  const status = url.searchParams.get("status");
  const source = url.searchParams.get("source");
  const category = url.searchParams.get("category");
  let sql = `SELECT id, source, name, ludo_star_id, category, question, status, created_at, updated_at
             FROM support_tickets WHERE 1 = 1`;
  const binds = [];
  if (status === "open" || status === "done") {
    sql += " AND status = ?";
    binds.push(status);
  }
  if (source === "support" || source === "portal") {
    sql += " AND source = ?";
    binds.push(source);
  }
  if (category) {
    sql += " AND category = ?";
    binds.push(category);
  }
  sql += " ORDER BY created_at DESC LIMIT 20";
  const { results } = await env.DB.prepare(sql).bind(...binds).all();
  try {
    for (const t of results) {
      await env.DB.prepare("UPDATE support_tickets SET seen_at = ?2 WHERE id = ?1 AND seen_at IS NULL").bind(t.id, nowSec()).run();
    }
  } catch {
  }
  for (const t of results) {
    const { results: replies } = await env.DB.prepare(
      "SELECT id, sender, body, created_at, updated_at FROM ticket_replies WHERE ticket_id = ?1 ORDER BY created_at ASC"
    ).bind(t.id).all();
    t.replies = replies;
  }
  return json({ tickets: results }, 200, NO_STORE);
}
async function adminTicketPatch(env, request, id) {
  const body = await bodyJson(request);
  if (!["open", "done"].includes(body.status)) return err(400, "invalid_status", "Invalid status.");
  const t = await env.DB.prepare("SELECT status FROM support_tickets WHERE id = ?1").bind(id).first();
  if (!t) return err(404, "not_found", "Ticket not found.");
  await env.DB.prepare(
    "UPDATE support_tickets SET status = ?2, updated_at = ?3, closed_at = ?4 WHERE id = ?1"
  ).bind(id, body.status, nowSec(), body.status === "done" ? nowSec() : null).run();
  await activity(env, "ticket_status_changed", "ticket", id, t.status, body.status);
  return json({ ticket_id: id, status: body.status }, 200, NO_STORE);
}
async function adminTicketDelete(env, id) {
  const t = await env.DB.prepare("SELECT status FROM support_tickets WHERE id = ?1").bind(id).first();
  if (!t) return err(404, "not_found", "Ticket not found.");
  await env.DB.prepare("DELETE FROM ticket_replies WHERE ticket_id = ?1").bind(id).run();
  await env.DB.prepare("DELETE FROM support_tickets WHERE id = ?1").bind(id).run();
  await activity(env, "ticket_deleted", "ticket", id, t.status, null);
  return json({ ticket_id: id, deleted: true }, 200, NO_STORE);
}
async function adminTicketReply(env, request, ticketId, replyId) {
  const t = await env.DB.prepare("SELECT id, status FROM support_tickets WHERE id = ?1").bind(ticketId).first();
  if (!t) return err(404, "not_found", "Ticket not found.");
  if (request.method === "DELETE") {
    const del = await env.DB.prepare(
      "DELETE FROM ticket_replies WHERE id = ?1 AND ticket_id = ?2 AND sender = 'admin' RETURNING id"
    ).bind(replyId, ticketId).first();
    if (!del) return err(404, "not_found", "Reply not found.");
    await activity(env, "ticket_reply_deleted", "ticket", ticketId);
    return json({ ok: true }, 200, NO_STORE);
  }
  const body = await bodyJson(request);
  const text = cleanStr(body.body, 2e3);
  if (!text) return err(400, "invalid_reply", "Please write a reply.");
  if (request.method === "POST") {
    const count = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM ticket_replies WHERE ticket_id = ?1"
    ).bind(ticketId).first();
    if (count.c >= 20) return err(429, "reply_limit", "This ticket already has the maximum number of replies.");
    const id = uuid();
    await env.DB.prepare(
      "INSERT INTO ticket_replies (id, ticket_id, body, created_at, updated_at) VALUES (?1, ?2, ?3, ?4, ?4)"
    ).bind(id, ticketId, text, nowSec()).run();
    await env.DB.prepare("UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1").bind(ticketId, nowSec()).run();
    await activity(env, "ticket_reply_added", "ticket", ticketId);
    return json({ reply_id: id }, 201, NO_STORE);
  }
  const updated = await env.DB.prepare(
    "UPDATE ticket_replies SET body = ?3, updated_at = ?4 WHERE id = ?1 AND ticket_id = ?2 AND sender = 'admin' RETURNING id"
  ).bind(replyId, ticketId, text, nowSec()).first();
  if (!updated) return err(404, "not_found", "Reply not found.");
  await env.DB.prepare("UPDATE support_tickets SET updated_at = ?2 WHERE id = ?1").bind(ticketId, nowSec()).run();
  await activity(env, "ticket_reply_edited", "ticket", ticketId);
  return json({ reply_id: replyId }, 200, NO_STORE);
}
async function adminMenu(env, request, settings, auth) {
  const denied = requireSuperAdmin(auth);
  if (denied) return denied;
  const body = await bodyJson(request);
  const before = menuOf(settings);
  const after = { home: !!body.home, videos: !!body.videos, support: !!body.support, tournament: !!body.tournament, club: body.club !== false, vip: body.vip !== false, info: body.info !== false };
  await setSetting(env, "menu.home", after.home, true);
  await setSetting(env, "menu.videos", after.videos, true);
  await setSetting(env, "menu.support", after.support, true);
  await setSetting(env, "menu.tournament", after.tournament, true);
  await setSetting(env, "menu.club", after.club, true);
  await setSetting(env, "menu.vip", after.vip, true);
  await setSetting(env, "menu.info", after.info, true);
  await bumpSettingsVersion(env, settings);
  await activity(env, "menu_toggled", "menu", null, JSON.stringify(before), JSON.stringify(after));
  return json({ menu: after }, 200, NO_STORE);
}
var STRING_SETTINGS = {
  "site.title": 80,
  "site.tagline": 120,
  "site.club_code": 30,
  "club.title": 80,
  "club.description": 1000,
  "club.name": 80,
  "club.code": 30,
  "club.join_instructions": 1000,
  "club.join_link": 500,
  "vip.title": 80,
  "vip.description": 1000,
  "vip.benefits": 2000,
  "vip.join_instructions": 1000,
  "vip.join_link": 500
};
async function adminSettingsGet(env, settings, auth) {
  const caps = capsOf(settings);
  if (!canManageAdmins(auth && auth.user)) {
    // v105: normal Admin gets tournament settings only.
    return json({ settings: { "tournament.data": settings["tournament.data"] || null,
      "reg_4p_enabled": settings["reg_4p_enabled"] !== false,
      "reg_2p_enabled": settings["reg_2p_enabled"] !== false,
      menu: menuOf(settings), caps: {} } }, 200, NO_STORE);
  }
  return json({
    settings: {
      "site.title": settings["site.title"] || "",
      "site.tagline": settings["site.tagline"] || "",
      "site.club_code": settings["site.club_code"] || "",
      "club.title": clubPageOf(settings).title,
      "club.description": clubPageOf(settings).description,
      "club.name": clubPageOf(settings).name,
      "club.code": clubPageOf(settings).code,
      "club.join_instructions": clubPageOf(settings).join_instructions,
      "club.join_link": clubPageOf(settings).join_link,
      "vip.title": vipPageOf(settings).title,
      "vip.description": vipPageOf(settings).description,
      "vip.benefits": vipPageOf(settings).benefits,
      "vip.join_instructions": vipPageOf(settings).join_instructions,
      "vip.join_link": vipPageOf(settings).join_link,
      "social.facebook": settings["social.facebook"] || "",
      "social.instagram": settings["social.instagram"] || "",
      "social.snapchat": settings["social.snapchat"] || "",
      "social.whatsapp": settings["social.whatsapp"] || "",
      "social.facebook_on": settings["social.facebook_on"] !== false,
      "social.instagram_on": settings["social.instagram_on"] !== false,
      "social.snapchat_on": settings["social.snapchat_on"] !== false,
      "social.whatsapp_on": settings["social.whatsapp_on"] === true,
      "support.categories": settings["support.categories"] || [],
      "tournament.data": settings["tournament.data"] || null,
      "reg_4p_enabled": settings["reg_4p_enabled"] !== false,
      "reg_2p_enabled": settings["reg_2p_enabled"] !== false,
      menu: menuOf(settings),
      caps
    }
  }, 200, NO_STORE);
}
async function adminSettingsPut(env, request, settings, auth) {
  const body = await bodyJson(request);
  const updates = body.settings || {};
  if (!canManageAdmins(auth && auth.user)) {
    const allowed = ["tournament.data", "reg_4p_enabled", "reg_2p_enabled"];
    if (Object.keys(updates).some((k) => !allowed.includes(k))) return requireSuperAdmin(auth);
  }
  const caps = capsOf(settings);
  for (const [key, value] of Object.entries(updates)) {
    if (key in STRING_SETTINGS) {
      if (typeof value !== "string" || value.length > STRING_SETTINGS[key]) return err(400, "invalid_setting", `Invalid value for ${key}.`);
      if ((key === "club.join_link" || key === "vip.join_link") && value.trim() && !/^https:\/\/[^\s]+$/i.test(value.trim())) return err(400, "invalid_setting", "Join link must be a valid https URL, or empty to hide the button.");
    } else if (key.startsWith("social.")) {
      const network = key.slice(7);
      if (network.endsWith("_on")) {
        if (typeof value !== "boolean") return err(400, "invalid_social", "Social on/off must be true or false.");
      } else if (!["facebook", "instagram", "snapchat", "whatsapp"].includes(network) || typeof value !== "string" || !validSocialUrl(network, value.trim())) {
        return err(400, "invalid_social", `${network} link must be a valid https ${network} URL, or empty to hide the icon.`);
      }
    } else if (key === "support.categories") {
      if (!Array.isArray(value) || value.length === 0 || value.length > 10 || value.some((c) => typeof c !== "string" || !c.trim() || c.length > 60)) {
        return err(400, "invalid_categories", "Categories must be a list of short names.");
      }
    } else if (key === "reg_4p_enabled" || key === "reg_2p_enabled") {
      if (typeof value !== "boolean") return err(400, "invalid_registration_setting", "Registration on/off must be true or false.");
    } else if (key === "tournament.data") {
      if (!value || typeof value !== "object" || JSON.stringify(value).length > 2e4) return err(400, "invalid_tournament", "Tournament data is invalid.");
    } else if (key in CAP_DEFS) {
      caps[key] = Number(value);
    } else {
      return err(400, "unknown_setting", `Unknown setting: ${key}`);
    }
  }
  const capError = validateCaps(caps);
  if (capError) return err(400, "invalid_caps", capError);
  const changed = [];
  for (const [key, value] of Object.entries(updates)) {
    const isPublic = !key.startsWith("caps.");
    await setSetting(env, key, key.startsWith("social.") && typeof value === "string" ? value.trim() : value, isPublic);
    changed.push(key);
  }
  if (changed.length) {
    await bumpSettingsVersion(env, settings);
    await activity(env, "settings_updated", "settings", null, null, null, { keys: changed });
  }
  return json({ ok: true, changed }, 200, NO_STORE);
}
async function adminAnnouncements(env, request, id) {
  if (request.method === "GET") {
    const { results } = await env.DB.prepare(
      "SELECT * FROM announcements ORDER BY sort_order ASC, created_at DESC LIMIT 50"
    ).all();
    return json({ announcements: results }, 200, NO_STORE);
  }
  const body = await bodyJson(request);
  if (request.method === "DELETE") {
    await env.DB.prepare("DELETE FROM announcements WHERE id = ?1").bind(id).run();
    await activity(env, "announcement_changed", "announcement", id, null, "deleted");
    return json({ ok: true }, 200, NO_STORE);
  }
  const title = cleanStr(body.title, 120);
  const text = cleanStr(body.body, 2e3);
  if (!title || !text) return err(400, "invalid_announcement", "Title and text are required.");
  const isActive = body.is_active === false ? 0 : 1;
  const sortOrder = Number.isInteger(body.sort_order) ? body.sort_order : 0;
  if (request.method === "POST") {
    const newId = uuid();
    await env.DB.prepare(
      `INSERT INTO announcements (id, title, body, is_active, sort_order, created_at, updated_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?6)`
    ).bind(newId, title, text, isActive, sortOrder, nowSec()).run();
    await activity(env, "announcement_changed", "announcement", newId, null, "created");
    return json({ id: newId }, 201, NO_STORE);
  }
  await env.DB.prepare(
    "UPDATE announcements SET title = ?2, body = ?3, is_active = ?4, sort_order = ?5, updated_at = ?6 WHERE id = ?1"
  ).bind(id, title, text, isActive, sortOrder, nowSec()).run();
  await activity(env, "announcement_changed", "announcement", id, null, "updated");
  return json({ id }, 200, NO_STORE);
}
async function adminSpotlight(env, request, settings) {
  const body = await bodyJson(request);
  const name = cleanStr(body.name, 80);
  const description = cleanStr(body.description, 500);
  const imageUrl = cleanStr(body.image_url, 500);
  const videoId = cleanStr(body.video_id, 60);
  if (!validHttpsUrl(imageUrl)) return err(400, "invalid_image", "Spotlight image must be an https URL, or empty.");
  if (videoId) {
    const v = await env.DB.prepare("SELECT id FROM videos WHERE id = ?1 AND status = 'approved'").bind(videoId).first();
    if (!v) return err(400, "invalid_spotlight_video", "Spotlight video must be an approved video.");
  }
  await setSetting(env, "spotlight.name", name, true);
  await setSetting(env, "spotlight.description", description, true);
  await setSetting(env, "spotlight.image_url", imageUrl, true);
  await setSetting(env, "spotlight.video_id", videoId, true);
  await bumpSettingsVersion(env, settings);
  await activity(env, "spotlight_changed", "spotlight", null, null, null, { has_video: !!videoId });
  return json({ ok: true }, 200, NO_STORE);
}
// v99: Admin Activity + login logs are Owner/Super Admin only. Normal
// Admin gets 403 here (and in the router); guest/user are already
// denied by requireAdmin before this runs.
async function adminActivityList(env, auth) {
  const denied = requireSuperAdmin(auth);
  if (denied) return denied;
  await ensureLoginLogs(env);
  const { results } = await env.DB.prepare(
    "SELECT id, action, target_type, target_id, before_status, after_status, detail_json, created_at FROM admin_activity ORDER BY created_at DESC LIMIT 20"
  ).all();
  const logs = await env.DB.prepare(
    "SELECT id, username, result, method, city, country, created_at FROM login_logs ORDER BY created_at DESC, rowid DESC LIMIT 100"
  ).all();
  const login_logs = (logs.results || []).map((r) => ({
    id: r.id,
    username: r.username || "Unknown",
    result: r.result === "success" ? "success" : "failed",
    method: ["password", "google", "facebook", "password_lock", "password_code"].includes(r.method) ? r.method : "password",
    city: r.city || "Unknown",
    country: r.country || "Unknown",
    created_at: r.created_at
  }));
  return json({ activity: results, login_logs }, 200, NO_STORE);
}
async function adminCleanup(env) {
  const cfg = b2Config(env);
  const expiredRemoved = await cleanupExpiredUploads(env, 100);
  const tombstoneCutoff = nowSec() - 30 * 86400;
  const tomb = await env.DB.prepare(
    "DELETE FROM videos WHERE status IN ('rejected','deleted') AND reviewed_at IS NOT NULL AND reviewed_at < ?1 RETURNING id"
  ).bind(tombstoneCutoff).all();
  const sums = await env.DB.prepare(
    `SELECT
       COALESCE(SUM(CASE WHEN status IN ('uploading','pending','approving') THEN size_bytes ELSE 0 END), 0) AS pending,
       COALESCE(SUM(CASE WHEN status = 'approved' THEN size_bytes ELSE 0 END), 0) AS approved
     FROM videos`
  ).first();
  const cleanupSettings = await loadSettings(env);
  const spotlightBytes = (cleanupSettings["spotlight.file_key"] ? Number(cleanupSettings["spotlight.file_size"]) || 0 : 0) + (cleanupSettings["schedule.file_key"] ? Number(cleanupSettings["schedule.file_size"]) || 0 : 0);
  await env.DB.prepare(
    "UPDATE storage_totals SET pending_reserved_bytes = ?1, approved_bytes = ?2, spotlight_bytes = ?3 WHERE id = 1"
  ).bind(sums.pending, sums.approved, spotlightBytes).run();
  const counts = {
    expired_uploads_removed: expiredRemoved,
    tombstones_removed: tomb.results.length,
    pending_reserved_bytes: sums.pending,
    approved_bytes: sums.approved,
    spotlight_bytes: spotlightBytes
  };
  await activity(env, "cleanup_run", "cleanup", null, null, null, counts);
  return json(counts, 200, NO_STORE);
}
var cacheKeyFor = (video, chunk) => new Request(`https://cache.jdc/media/${video.id}/${chunk}/${encodeURIComponent(video.approved_etag || "noetag")}`);
async function purgeMediaCache(video) {
  if (typeof caches === "undefined" || !caches.default) return;
  const chunks = chunksForRange(0, Math.max(0, video.size_bytes - 1));
  await Promise.all(chunks.map((c) => caches.default.delete(cacheKeyFor(video, c)).catch(() => false)));
}
async function getChunk(env, video, chunkIndex, caps) {
  const start = chunkIndex * CHUNK_SIZE;
  const end = Math.min(start + CHUNK_SIZE, video.size_bytes) - 1;
  const cache = typeof caches !== "undefined" && caches.default ? caches.default : null;
  const keyReq = cacheKeyFor(video, chunkIndex);
  if (cache) {
    const hit = await cache.match(keyReq);
    if (hit) return new Uint8Array(await hit.arrayBuffer());
  }
  const day = utcDay();
  const chunkBytes = end - start + 1;
  if (!await reserveCounter(env, day, "media_reads", "global", caps["caps.media_daily_reads"])) return null;
  if (!await reserveCounter(env, day, "media_bytes", "global", caps["caps.media_daily_mb"] * MB, chunkBytes)) {
    await releaseCounter(env, day, "media_reads", "global");
    return null;
  }
  const res = await b2GetRange(b2Config(env), video.approved_key, start, end);
  const etag = (res.headers.get("etag") || "").replace(/"/g, "");
  const bytes = new Uint8Array(await res.arrayBuffer());
  if (video.approved_etag && etag && etag !== video.approved_etag) {
    await activity(env, "media_etag_mismatch", "video", video.id);
    throw new Error("Media ETag mismatch");
  }
  if (cache) {
    await cache.put(keyReq, new Response(bytes, {
      headers: {
        "content-type": video.content_type,
        "content-length": String(bytes.length),
        "cache-control": "public, max-age=604800, immutable"
      }
    })).catch(() => {
    });
  }
  return bytes;
}
async function mediaRoute(env, request, id) {
  await ensureVideoVisibility(env);
  const video = await env.DB.prepare(
    "SELECT * FROM videos WHERE id = ?1 AND status = 'approved'"
  ).bind(id).first();
  if (!video || !video.approved_key) return err(404, "not_found", "Video not found.");
  const s = await loadSettings(env);
  if (!video.is_public && s["spotlight.video_id"] !== id) return err(404, "not_found", "Video not found.");
  const caps = capsOf(s);
  const size = video.size_bytes;
  const baseHeaders = {
    "content-type": video.content_type,
    "accept-ranges": "bytes",
    etag: `"${video.approved_etag || video.id}"`,
    "cache-control": "public, max-age=31536000, immutable"
  };
  if (request.method === "HEAD") {
    return new Response(null, { status: 200, headers: { ...baseHeaders, "content-length": String(size) } });
  }
  let range = parseRange(request.headers.get("range"), size);
  const ifRange = request.headers.get("if-range");
  if (ifRange && ifRange.replace(/"/g, "") !== (video.approved_etag || "")) range = null;
  if (range === "ignore") range = null;
  if (range === "invalid") {
    return new Response(null, { status: 416, headers: { "content-range": `bytes */${size}` } });
  }
  const start = range ? range.start : 0;
  const end = range ? range.end : size - 1;
  const length = end - start + 1;
  const headers = { ...baseHeaders, "content-length": String(length) };
  if (range) headers["content-range"] = `bytes ${start}-${end}/${size}`;
  const chunkIndexes = chunksForRange(start, end);
  let firstChunk;
  try {
    firstChunk = await getChunk(env, video, chunkIndexes[0], caps);
  } catch {
    return err(502, "media_error", "Video is temporarily unavailable. Please try again later.");
  }
  if (firstChunk === null) return err(503, "media_budget", MSG.mediaBudget);
  const stream = new ReadableStream({
    async start(controller) {
      try {
        for (let i = 0; i < chunkIndexes.length; i++) {
          const chunk = i === 0 ? firstChunk : await getChunk(env, video, chunkIndexes[i], caps);
          if (chunk === null) {
            controller.error(new Error("media budget"));
            return;
          }
          const chunkStart = chunkIndexes[i] * CHUNK_SIZE;
          const sliceStart = Math.max(0, start - chunkStart);
          const sliceEnd = Math.min(chunk.length, end - chunkStart + 1);
          controller.enqueue(chunk.subarray(sliceStart, sliceEnd));
        }
        controller.close();
      } catch (e) {
        controller.error(e);
      }
    }
  });
  return new Response(stream, { status: range ? 206 : 200, headers });
}
var SPOTLIGHT_TOTAL_CAP = 9728 * MB;
async function spotlightUploadStart(env, request, settings) {
  const body = await bodyJson(request);
  // v89: same B2 presigned upload also serves the Schedule gallery picture.
  const target = body.target === "schedule" ? "schedule" : "spotlight";
  const kind = target === "schedule" ? "image" : cleanStr(body.kind, 10);
  const contentType = cleanStr(body.content_type, 60);
  const size = Number(body.size_bytes);
  const caps = capsOf(settings);
  if (kind === "image") {
    const maxMb = target === "schedule" ? SCHEDULE_IMAGE_MAX_MB : SPOTLIGHT_IMAGE_MAX_MB;
    const typeOk = target === "schedule" ? !!IMAGE_TYPES[contentType] : contentType === "image/jpeg";
    if (!typeOk) return err(415, "wrong_type", target === "schedule" ? "Schedule picture must be a JPG, PNG or WebP image." : "Spotlight image must be a JPG file.");
    if (!Number.isInteger(size) || size <= 0) return err(400, "invalid_size", "Invalid image file.");
    if (size > maxMb * MB) {
      return err(413, "too_large", `This image is too large. Maximum size is ${maxMb} MB.`);
    }
  } else if (kind === "video") {
    if (!VIDEO_TYPES[contentType]) return err(415, "wrong_type", MSG.wrongType);
    if (!Number.isInteger(size) || size <= 0) return err(400, "invalid_size", "Invalid video file.");
    if (size > caps["caps.max_video_mb"] * MB) {
      return err(413, "too_large", `This video is too large. Maximum size is ${caps["caps.max_video_mb"]} MB.`);
    }
  } else {
    return err(400, "invalid_kind", "Spotlight upload must be an image or a video.");
  }
  const reserved = await env.DB.prepare(
    `UPDATE storage_totals SET spotlight_bytes = spotlight_bytes + ?1
     WHERE id = 1 AND pending_reserved_bytes + approved_bytes + spotlight_bytes + ?1 <= ?2
     RETURNING spotlight_bytes`
  ).bind(size, SPOTLIGHT_TOTAL_CAP).first();
  if (!reserved) return err(503, "storage_full", MSG.storageFull);
  const ext = kind === "image" ? IMAGE_TYPES[contentType] : VIDEO_TYPES[contentType];
  const incomingKey = `${target}/incoming/${uuid()}.${ext}`;
  const payload = b64url(new TextEncoder().encode(JSON.stringify({
    key: incomingKey,
    target,
    kind,
    content_type: contentType,
    size,
    exp: nowSec() + 3600
  })));
  if (!sessionSecretOk(env)) { await env.DB.prepare("UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1").bind(size).run(); return authUnavailable(); }
  const token = `${payload}.${await hmacHex(env.SESSION_SECRET, payload)}`;
  const uploadUrl = await presign(b2Config(env), "PUT", incomingKey, 600, {
    "content-type": contentType,
    "content-length": String(size)
  });
  return json({ upload_url: uploadUrl, upload_token: token, expires_in: 600 }, 201, NO_STORE);
}
async function spotlightUploadComplete(env, request) {
  const body = await bodyJson(request);
  const token = typeof body.upload_token === "string" ? body.upload_token : "";
  const [payload, sig] = token.split(".");
  if (!sessionSecretOk(env)) return authUnavailable();
  if (!payload || !sig || !timingSafeEqual(sig, await hmacHex(env.SESSION_SECRET, payload))) {
    return err(400, "invalid_token", "Upload session expired. Please try again.");
  }
  let data;
  try {
    data = JSON.parse(new TextDecoder().decode(b64urlDecode(payload)));
  } catch {
    return err(400, "invalid_token", "Upload session expired. Please try again.");
  }
  if (data.exp < nowSec()) return err(400, "invalid_token", "Upload session expired. Please try again.");
  const claimed = await env.DB.prepare(
    "INSERT OR IGNORE INTO used_upload_tokens (token_hash, created_at) VALUES (?1, ?2) RETURNING token_hash"
  ).bind(await sha256Hex(token), nowSec()).first();
  if (!claimed) return err(409, "token_used", "This upload was already completed.");
  const cfg = b2Config(env);
  const release = () => env.DB.prepare(
    "UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1"
  ).bind(data.size).run();
  const fail = async (message) => {
    try {
      await b2Delete(cfg, data.key);
    } catch {
    }
    await release();
    return err(400, "verification_failed", message);
  };
  const head = await b2Head(cfg, data.key);
  if (!head) return fail("Upload was not received. Please try again.");
  if (head.size !== data.size) return fail("Uploaded file size does not match. Please try again.");
  const target = data.target === "schedule" ? "schedule" : "spotlight";
  const imageMsg = target === "schedule" ? "Schedule picture must be a JPG, PNG or WebP image." : "Spotlight image must be a JPG file.";
  if (head.contentType && head.contentType !== data.content_type) {
    return fail(data.kind === "image" ? imageMsg : MSG.wrongType);
  }
  const rangeRes = await b2GetRange(cfg, data.key, 0, 15);
  const first16 = new Uint8Array(await rangeRes.arrayBuffer());
  const magic = data.kind === "image" ? imageMagicOk(data.content_type, first16) : magicOk(data.content_type, first16);
  if (!magic) return fail(data.kind === "image" ? imageMsg : MSG.wrongType);
  const ext = data.kind === "image" ? IMAGE_TYPES[data.content_type] : VIDEO_TYPES[data.content_type];
  const finalKey = `${target}/current-${uuid()}.${ext}`;
  await b2Copy(cfg, data.key, finalKey);
  const finalHead = await b2Head(cfg, finalKey);
  try {
    await b2Delete(cfg, data.key);
  } catch {
  }
  const settings = await loadSettings(env);
  const oldKey = settings[`${target}.file_key`] || "";
  const oldSize = oldKey ? Number(settings[`${target}.file_size`]) || 0 : 0;
  await setSetting(env, `${target}.file_key`, finalKey, false);
  await setSetting(env, `${target}.file_kind`, data.kind, true);
  await setSetting(env, `${target}.file_size`, data.size, false);
  await setSetting(env, `${target}.file_etag`, finalHead ? finalHead.etag : head.etag, false);
  await setSetting(env, `${target}.file_content_type`, data.content_type, false);
  if (target === "schedule") {
    const tour = { ...(settings["tournament.data"] || {}), schedule_picture: "/schedule-media" };
    await setSetting(env, "tournament.data", tour, true);
  }
  await bumpSettingsVersion(env, settings);
  if (oldKey && oldKey !== finalKey) {
    try {
      await b2Delete(cfg, oldKey);
    } catch {
    }
    if (oldSize) {
      await env.DB.prepare(
        "UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1"
      ).bind(oldSize).run();
    }
  }
  await activity(
    env,
    target === "schedule" ? "schedule_picture_changed" : "spotlight_changed",
    target,
    null,
    oldKey ? "replaced" : "none",
    data.kind,
    { size_bytes: data.size }
  );
  return json({ ok: true, kind: data.kind, url: target === "schedule" ? "/schedule-media" : "/spotlight-media" }, 200, NO_STORE);
}
async function spotlightFileDelete(env, target = "spotlight") {
  const settings = await loadSettings(env);
  const oldKey = settings[`${target}.file_key`] || "";
  const oldSize = oldKey ? Number(settings[`${target}.file_size`]) || 0 : 0;
  if (oldKey) {
    try {
      await b2Delete(b2Config(env), oldKey);
    } catch {
    }
    await purgeMediaCache({
      id: target,
      approved_etag: settings[`${target}.file_etag`] || "",
      size_bytes: oldSize
    });
  }
  await setSetting(env, `${target}.file_key`, "", false);
  await setSetting(env, `${target}.file_kind`, "", true);
  await setSetting(env, `${target}.file_size`, 0, false);
  await setSetting(env, `${target}.file_etag`, "", false);
  await setSetting(env, `${target}.file_content_type`, "", false);
  if (target === "schedule") {
    const tour = { ...(settings["tournament.data"] || {}) };
    if (tour.schedule_picture === "/schedule-media") tour.schedule_picture = "";
    await setSetting(env, "tournament.data", tour, true);
  }
  if (oldSize) {
    await env.DB.prepare(
      "UPDATE storage_totals SET spotlight_bytes = MAX(0, spotlight_bytes - ?1) WHERE id = 1"
    ).bind(oldSize).run();
  }
  await bumpSettingsVersion(env, settings);
  await activity(env, target === "schedule" ? "schedule_picture_changed" : "spotlight_changed", target, null, "file", "removed");
  return json({ ok: true }, 200, NO_STORE);
}
async function spotlightMedia(env, request, target = "spotlight") {
  const settings = await loadSettings(env);
  if (target === "schedule" ? !menuOf(settings).tournament : !menuOf(settings).home) return err(404, "not_found", "Not found.");
  const key = settings[`${target}.file_key`] || "";
  if (!key) return err(404, "not_found", "Not found.");
  const file = {
    id: target,
    approved_key: key,
    approved_etag: settings[`${target}.file_etag`] || "",
    size_bytes: Number(settings[`${target}.file_size`]) || 0,
    content_type: settings[`${target}.file_content_type`] || "application/octet-stream"
  };
  const caps = capsOf(settings);
  const size = file.size_bytes;
  const baseHeaders = {
    "content-type": file.content_type,
    "accept-ranges": "bytes",
    etag: `"${file.approved_etag || target}"`,
    "cache-control": "public, max-age=300"
  };
  if (request.method === "HEAD") {
    return new Response(null, { status: 200, headers: { ...baseHeaders, "content-length": String(size) } });
  }
  let range = parseRange(request.headers.get("range"), size);
  if (range === "ignore") range = null;
  if (range === "invalid") {
    return new Response(null, { status: 416, headers: { "content-range": `bytes */${size}` } });
  }
  const start = range ? range.start : 0;
  const end = range ? range.end : size - 1;
  const headers = { ...baseHeaders, "content-length": String(end - start + 1) };
  if (range) headers["content-range"] = `bytes ${start}-${end}/${size}`;
  const chunkIndexes = chunksForRange(start, end);
  let firstChunk;
  try {
    firstChunk = await getChunk(env, file, chunkIndexes[0], caps);
  } catch {
    return err(502, "media_error", "Picture is temporarily unavailable. Please try again later.");
  }
  if (firstChunk === null) return err(503, "media_budget", MSG.mediaBudget);
  const stream = new ReadableStream({
    async start(controller) {
      try {
        for (let i = 0; i < chunkIndexes.length; i++) {
          const chunk = i === 0 ? firstChunk : await getChunk(env, file, chunkIndexes[i], caps);
          if (chunk === null) {
            controller.error(new Error("media budget"));
            return;
          }
          const chunkStart = chunkIndexes[i] * CHUNK_SIZE;
          controller.enqueue(chunk.subarray(
            Math.max(0, start - chunkStart),
            Math.min(chunk.length, end - chunkStart + 1)
          ));
        }
        controller.close();
      } catch (e) {
        controller.error(e);
      }
    }
  });
  return new Response(stream, { status: range ? 206 : 200, headers });
}
var index_default = {
  async fetch(request, env) {
    if (isCorsPreflight(request)) return corsPreflight(request);
    return withSecurityHeaders(await handleRequest(request, env), request);
  }
};
async function handleRequest(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    const method = request.method;
    try {
      if (path === "/api/public/bootstrap" && method === "GET") return await publicBootstrap(env, request);
      if (path === "/api/public/menu" && method === "GET") return await publicMenu(env);
      if (path === "/api/public/welcome" && method === "GET") return await publicWelcome(env);
      if (path === "/api/public/videos" && method === "GET") return await publicVideos(env, url);
      if (path === "/api/public/staff" && method === "GET") return await publicStaff(env, request);
      let m = /^\/api\/public\/videos\/([\w-]+)$/.exec(path);
      if (m && method === "GET") return await publicVideo(env, m[1]);
      if (path === "/api/uploads/start" && method === "POST") return await uploadStart(env, request);
      m = /^\/api\/uploads\/([\w-]+)\/file$/.exec(path);
      if (m && method === "PUT") return await uploadFile(env, request, m[1]);
      m = /^\/api\/uploads\/([\w-]+)\/fail-report$/.exec(path);
      if (m && method === "POST") return await uploadFailReport(env, request, m[1]);
      m = /^\/api\/uploads\/([\w-]+)\/(complete|cancel|refresh-url)$/.exec(path);
      if (m && method === "POST") {
        if (m[2] === "complete") return await uploadComplete(env, request, m[1]);
        if (m[2] === "cancel") return await uploadCancel(env, request, m[1]);
        return await uploadRefreshUrl(env, request, m[1]);
      }
      if (path === "/api/user/register" && method === "POST") return await userRegister(env, request);
      if (path === "/api/user/login" && method === "POST") return await userLogin(env, request);
      if (path === "/api/user/google" && method === "POST") return await userGoogleLogin(env, request);
      if (path === "/api/user/facebook" && method === "POST") return await userFacebookLogin(env, request);
      if (path === "/api/user/me" && method === "GET") return await userMe(env, request);
      if (path === "/api/user/reset-password" && method === "POST") return await userResetPassword(env, request);
      if (path === "/api/user/verify-registration" && method === "POST") return await userVerifyRegistration(env, request);
      if (path === "/api/user/forgot-password" && method === "POST") return await userForgotPassword(env, request);
      if (path === "/api/user/reset-with-code" && method === "POST") return await userResetWithCode(env, request);
      if (path === "/api/user/staff-name" && method === "POST") return await userStaffName(env, request);
      if (path === "/api/user/photo" && (method === "POST" || method === "DELETE")) return await userPhoto(env, request);
      if (path === "/api/user/logout" && method === "POST") return json({ ok: true }, 200, { ...NO_STORE, "set-cookie": clearUserCookie });
      if (path === "/api/tournament/mine" && method === "GET") return await myTeam(env, request);
      if (path === "/api/tournament/teams" && method === "GET") return await gatedTeams(env, request);
      if (path === "/api/tournament/prize" && method === "GET") return await gatedPrize(env, request);
      if (path === "/api/tournament/teams" && method === "POST") return await registerTeam(env, request);
      m = /^\/api\/tournament\/teams\/(\d+)\/edit$/.exec(path);
      if (m && method === "POST") return await editTeam(env, request, m[1], false);
      if (path === "/api/tickets" && method === "POST") return await createTicket(env, request, "support");
      if (path === "/api/support-us/tickets" && method === "POST") return await createTicket(env, request, "portal");
      if (path === "/api/tickets/status" && method === "GET") return await ticketStatus(env, request, url);
      if (path === "/api/tickets/follow-up" && method === "POST") return await ticketFollowUp(env, request);
      if (path === "/spotlight-media" && (method === "GET" || method === "HEAD")) return await spotlightMedia(env, request);
      if (path === "/schedule-media" && (method === "GET" || method === "HEAD")) return await spotlightMedia(env, request, "schedule");
      m = /^\/media\/([\w-]+)$/.exec(path);
      if (m && (method === "GET" || method === "HEAD")) return await mediaRoute(env, request, m[1]);
      if (path.startsWith("/api/admin/")) {
        // v80: the old admin-password login is removed. Admin panel access
        // comes only from a signed-in owner / owner-approved admin account.
        if (path === "/api/admin/login" || path === "/api/admin/change-password") return err(404, "not_found", "Not found.");
        const mutation = method !== "GET" && method !== "HEAD";
        const auth = await requireAdmin(env, request, mutation);
        if (auth.error) return auth.error;
        const s = auth.settings;
        if (path === "/api/admin/logout" && method === "POST") {
          const res = json({ ok: true }, 200, NO_STORE);
          res.headers.append("set-cookie", clearUserCookie);
          for (const c of clearCookies) res.headers.append("set-cookie", c);
          return res;
        }
        if (path === "/api/admin/me" && method === "GET") return json({ ok: true, user: publicUser(auth.user) }, 200, NO_STORE);
        if (path === "/api/admin/users" && method === "GET") {
          const denied = requireSuperAdmin(auth);
          if (denied) return denied;
          return await adminUsersList(env);
        }
        m = /^\/api\/admin\/users\/([\w-]+)\/(approve|revoke|make-super|remove-super)$/.exec(path);
        if (m && method === "POST") return await adminUserApprove(env, auth, m[1], m[2]);
        if (path === "/api/admin/videos" && method === "GET") return await adminVideos(env, url);
        m = /^\/api\/admin\/videos\/([\w-]+)\/visibility$/.exec(path);
        if (m && method === "POST") return await adminVideoVisibility(env, request, m[1]);
        m = /^\/api\/admin\/videos\/([\w-]+)\/(preview|approve|reject|delete)$/.exec(path);
        if (m) {
          if (m[2] === "preview" && method === "GET") return await adminPreview(env, m[1]);
          if (m[2] === "approve" && method === "POST") return await adminApprove(env, m[1]);
          if (m[2] === "reject" && method === "POST") return await adminReject(env, request, m[1]);
          if (m[2] === "delete" && method === "POST") return await adminDeleteVideo(env, m[1]);
        }
        m = /^\/api\/admin\/videos\/([\w-]+)$/.exec(path);
        if (m && method === "PATCH") return await adminEditVideo(env, request, m[1]);
        if (path === "/api/admin/tickets" && method === "GET") return await adminTickets(env, url);
        m = /^\/api\/admin\/tickets\/([\w-]+)\/replies(?:\/([\w-]+))?$/.exec(path);
        if (m && (method === "POST" && !m[2] || (method === "PATCH" || method === "DELETE") && m[2])) {
          return await adminTicketReply(env, request, m[1], m[2]);
        }
        m = /^\/api\/admin\/tickets\/([\w-]+)$/.exec(path);
        if (m && method === "PATCH") return await adminTicketPatch(env, request, m[1]);
        if (m && method === "DELETE") return await adminTicketDelete(env, m[1]);
        if (path === "/api/admin/menu" && method === "PUT") return await adminMenu(env, request, s, auth);
        if (path === "/api/admin/welcome" && method === "GET") return await adminWelcomeGet(env, s, auth);
        if (path === "/api/admin/welcome" && method === "PUT") return await adminWelcomePut(env, request, s, auth);
        if (path === "/api/admin/settings" && method === "GET") return await adminSettingsGet(env, s, auth);
        if (path === "/api/admin/settings" && method === "PUT") return await adminSettingsPut(env, request, s, auth);
        if (path === "/api/admin/announcements" && (method === "GET" || method === "POST")) return await adminAnnouncements(env, request, null);
        m = /^\/api\/admin\/announcements\/([\w-]+)$/.exec(path);
        if (m && (method === "PATCH" || method === "DELETE")) return await adminAnnouncements(env, request, m[1]);
        if (path.startsWith("/api/admin/spotlight") || path === "/api/admin/ai-manager" || path.startsWith("/api/admin/ai-manager/") || path === "/api/admin/cleanup") {
          const denied = requireSuperAdmin(auth);
          if (denied) return denied;
        }
        if (path === "/api/admin/spotlight" && method === "PUT") return await adminSpotlight(env, request, s);
        if (path === "/api/admin/spotlight/upload/start" && method === "POST") return await spotlightUploadStart(env, request, s);
        if (path === "/api/admin/spotlight/upload/complete" && method === "POST") return await spotlightUploadComplete(env, request);
        if (path === "/api/admin/spotlight/file" && method === "DELETE") return await spotlightFileDelete(env);
        if (path === "/api/admin/schedule-picture/upload/start" && method === "POST") return await spotlightUploadStart(env, request, s);
        if (path === "/api/admin/schedule-picture/upload/complete" && method === "POST") return await spotlightUploadComplete(env, request);
        if (path === "/api/admin/schedule-picture/file" && method === "DELETE") return await spotlightFileDelete(env, "schedule");
        m = /^\/api\/admin\/teams\/(\d+)\/edit$/.exec(path);
        if (m && method === "POST") return await editTeam(env, request, m[1], true);
        m = /^\/api\/admin\/teams\/(\d+)\/delete$/.exec(path);
        if (m && method === "POST") return await deleteTeam(env, m[1]);
        m = /^\/api\/admin\/teams\/(\d+)\/history$/.exec(path);
        if (m && method === "GET") return await teamHistory(env, m[1]);
        if (path === "/api/admin/activity" && method === "GET") {
          const denied = requireSuperAdmin(auth);
          if (denied) return denied;
          return await adminActivityList(env, auth);
        }
        if (path === "/api/admin/ai-manager" && method === "GET") return await aiManagerGet(env);
        if (path === "/api/admin/ai-manager" && method === "POST") return await aiManagerPost(env, request);
        m = /^\/api\/admin\/ai-manager\/([\w-]+)\/(approve|reject)$/.exec(path);
        if (m && method === "POST") return await aiManagerDecide(env, m[1], m[2] === "approve");
        if (path === "/api/admin/cleanup" && method === "POST") return await adminCleanup(env);
        return err(404, "not_found", "Not found.");
      }
      return err(404, "not_found", "Not found.");
    } catch (e) {
      const detail = String(e && e.message || "unknown error").replace(/(password|token|secret|key)\s*[:=]\s*\S+/gi, "$1=[redacted]").slice(0, 300);
      console.error("worker error", detail);
      try {
        await activity(env, "server_error", "route", path, null, null, detail);
      } catch {
      }
      return err(500, "server_error", "Something went wrong. Please try again later.");
    }
}
export {
  index_default as default
};
