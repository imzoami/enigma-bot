-- JDC D1 RESET SCHEMA 2 -- exact schema derived from every SQL query in
-- jdc-worker.js (76 DB.prepare call sites; settings keys from loadSettings /
-- setSetting / CAP_DEFS / menuOf / capsOf in the same file).
--
-- WARNING: this DROPS the tables below and recreates them empty, then seeds
-- the 31 site_settings rows + the storage_totals singleton. Run only on the
-- fresh/wrong-schema staging DB. Do NOT run after real videos/tickets exist.
-- Tables not listed here are NOT touched. To find any other wrong tables:
--   SELECT name FROM sqlite_master WHERE type = 'table'
--     AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%';
-- Keep-list (9): videos, support_tickets, ticket_replies, site_settings,
-- announcements, admin_activity, storage_totals, usage_counters,
-- used_upload_tokens.

-- Drop children before parents (ticket_replies -> support_tickets).
DROP TABLE IF EXISTS ticket_replies;
DROP TABLE IF EXISTS support_tickets;
DROP TABLE IF EXISTS videos;
DROP TABLE IF EXISTS announcements;
DROP TABLE IF EXISTS admin_activity;
DROP TABLE IF EXISTS site_settings;
DROP TABLE IF EXISTS storage_totals;
DROP TABLE IF EXISTS usage_counters;
DROP TABLE IF EXISTS used_upload_tokens;
-- Known wrong-schema leftovers from the first staging attempt.
DROP TABLE IF EXISTS attempts;
DROP TABLE IF EXISTS players;

-- videos: uploadStart INSERTs (id,status,title,ludo_username,video_date,
-- content_type,size_bytes,incomplete_key,complete_token_hash,
-- upload_expires_at,created_at,updated_at); refresh_count is read/incremented
-- but never inserted, so it needs DEFAULT 0. pending_*/approved_*,
-- reject_reason, reviewed_at are set later by complete/approve/reject/delete.
-- Statuses used: uploading, pending, approving, approved, rejected, deleted.
CREATE TABLE videos (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('uploading','pending','approving','approved','rejected','deleted')),
  title TEXT NOT NULL,
  ludo_username TEXT,
  video_date TEXT NOT NULL,
  content_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  incomplete_key TEXT,
  pending_key TEXT,
  approved_key TEXT,
  pending_etag TEXT,
  approved_etag TEXT,
  complete_token_hash TEXT,
  upload_expires_at INTEGER,
  refresh_count INTEGER NOT NULL DEFAULT 0,
  reject_reason TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  reviewed_at INTEGER
);
-- publicVideos: status='approved' [video_date=?] cursor on
-- (video_date, created_at, id) ORDER BY video_date DESC, created_at DESC, id DESC
CREATE INDEX idx_videos_public ON videos(status, video_date DESC, created_at DESC, id DESC);
-- adminVideos: status=? ORDER BY created_at DESC
CREATE INDEX idx_videos_status_created ON videos(status, created_at DESC);
-- cleanupExpiredUploads: status='uploading' AND upload_expires_at < ?
CREATE INDEX idx_videos_upload_expiry ON videos(status, upload_expires_at);
-- adminCleanup tombstones: status IN ('rejected','deleted') AND reviewed_at < ?
CREATE INDEX idx_videos_status_reviewed ON videos(status, reviewed_at);

-- support_tickets: createTicket INSERTs (id,code_hash,source,name,
-- ludo_star_id,category,question,status,created_at,updated_at); closed_at is
-- set/cleared by adminTicketPatch and ticketFollowUp. code_hash is looked up
-- alone (ticketStatus/ticketFollowUp) and must be UNIQUE. source is
-- 'support' (ticket form, category set) or 'portal' (Support Us, category NULL).
CREATE TABLE support_tickets (
  id TEXT PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL CHECK (source IN ('support','portal')),
  name TEXT NOT NULL,
  ludo_star_id TEXT,
  category TEXT,
  question TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  closed_at INTEGER
);
-- adminTickets: optional status/source/category filters, ORDER BY created_at DESC
CREATE INDEX idx_tickets_admin ON support_tickets(status, source, category, created_at DESC);

-- ticket_replies: ticketFollowUp INSERTs sender='player' explicitly, but
-- adminTicketReply POST INSERTs only (id,ticket_id,body,created_at,updated_at)
-- and later filters sender='admin' -- so sender MUST default to 'admin'.
CREATE TABLE ticket_replies (
  id TEXT PRIMARY KEY,
  ticket_id TEXT NOT NULL REFERENCES support_tickets(id),
  sender TEXT NOT NULL DEFAULT 'admin' CHECK (sender IN ('admin','player')),
  body TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX idx_ticket_replies_ticket ON ticket_replies(ticket_id, created_at ASC);

-- site_settings: loadSettings SELECTs key,value_json,is_public and
-- JSON.parse()s value_json, so every value must be valid JSON of the type the
-- worker expects (boolean / string / number / array). setSetting upserts
-- ON CONFLICT(key) updating value_json+updated_at only (is_public is NOT
-- updated on conflict), so the seed is_public flags below must already match
-- the worker's setSetting calls: caps.*, admin.session_version and
-- spotlight.file_key/file_size/file_etag/file_content_type are private (0);
-- everything else seeded is public (1).
CREATE TABLE site_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  is_public INTEGER NOT NULL DEFAULT 0 CHECK (is_public IN (0,1)),
  updated_at INTEGER NOT NULL
);

-- announcements: publicBootstrap filters is_active=1 AND
-- (starts_at IS NULL OR starts_at<=now) AND (ends_at IS NULL OR ends_at>=now)
-- ORDER BY sort_order ASC, created_at DESC; admin INSERT/UPDATE never set
-- starts_at/ends_at, so both stay nullable. Admin list SELECTs *.
CREATE TABLE announcements (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  sort_order INTEGER NOT NULL DEFAULT 0,
  starts_at INTEGER,
  ends_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX idx_announcements_public ON announcements(is_active, sort_order ASC, created_at DESC);

-- admin_activity: activity() INSERTs all 8 columns; adminActivityList
-- ORDER BY created_at DESC. before/after/detail/target are nullable
-- (login_success/login_failed pass none).
CREATE TABLE admin_activity (
  id TEXT PRIMARY KEY,
  action TEXT NOT NULL,
  target_type TEXT,
  target_id TEXT,
  before_status TEXT,
  after_status TEXT,
  detail_json TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX idx_activity_created ON admin_activity(created_at DESC);

-- storage_totals: singleton id=1, only ever UPDATEd (never INSERTed by the
-- worker), so the seed row below is required or every reservation fails.
-- Columns: pending_reserved_bytes (upload/complete/reject/approve/cleanup),
-- approved_bytes (approve/delete/cleanup), spotlight_bytes (spotlight
-- upload start/complete/delete/cleanup).
CREATE TABLE storage_totals (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  pending_reserved_bytes INTEGER NOT NULL DEFAULT 0,
  approved_bytes INTEGER NOT NULL DEFAULT 0,
  spotlight_bytes INTEGER NOT NULL DEFAULT 0
);
INSERT INTO storage_totals (id, pending_reserved_bytes, approved_bytes, spotlight_bytes)
VALUES (1, 0, 0, 0);

-- usage_counters: reserveCounter upserts ON CONFLICT(day,kind,scope) with a
-- conditional WHERE count+amount<=cap RETURNING count, so the composite
-- PRIMARY KEY is the conflict target. day holds a date, or date:hour /
-- date:15min-window strings for ticket-status/login counters.
CREATE TABLE usage_counters (
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  scope TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind, scope)
);

-- used_upload_tokens: spotlightUploadComplete INSERT OR IGNORE ... RETURNING
-- token_hash for one-time-token replay protection; PK is the conflict target.
CREATE TABLE used_upload_tokens (
  token_hash TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL
);

-- Seed: exactly the 31 dotted keys the worker reads, JSON values of the
-- expected types. menu.* are booleans (menuOf checks !== false);
-- site.*/social.*/spotlight.name|description|image_url|video_id|file_kind|
-- file_key|file_etag|file_content_type are strings ('' = empty/hidden);
-- support.categories is the exact 5-category array createTicket validates
-- against; spotlight.file_size, settings_version, admin.session_version and
-- caps.* are numbers (caps defaults = CAP_DEFS def values in the worker).
-- Social links seed empty (icon hidden); the real Snapchat link is set later
-- via Admin Settings -- its ID text is never displayed on the site.
INSERT INTO site_settings (key, value_json, is_public, updated_at) VALUES
  ('menu.home', 'true', 1, 0),
  ('menu.videos', 'true', 1, 0),
  ('menu.support', 'true', 1, 0),
  ('site.title', '"410 JUTTDONTCARE"', 1, 0),
  ('site.tagline', '"Official Ludo Star Club"', 1, 0),
  ('site.club_code', '"1644607"', 1, 0),
  ('social.facebook', '""', 1, 0),
  ('social.instagram', '""', 1, 0),
  ('social.snapchat', '""', 1, 0),
  ('support.categories', '["General question","Video upload","Club joining","Report a problem","Suggestion"]', 1, 0),
  ('spotlight.name', '""', 1, 0),
  ('spotlight.description', '""', 1, 0),
  ('spotlight.image_url', '""', 1, 0),
  ('spotlight.video_id', '""', 1, 0),
  ('spotlight.file_key', '""', 0, 0),
  ('spotlight.file_kind', '""', 1, 0),
  ('spotlight.file_size', '0', 0, 0),
  ('spotlight.file_etag', '""', 0, 0),
  ('spotlight.file_content_type', '""', 0, 0),
  ('settings_version', '1', 1, 0),
  ('admin.session_version', '1', 0, 0),
  ('caps.max_video_mb', '50', 0, 0),
  ('caps.uploads_per_day', '20', 0, 0),
  ('caps.uploads_per_ip_day', '2', 0, 0),
  ('caps.pending_cap_mb', '2048', 0, 0),
  ('caps.approved_cap_mb', '7168', 0, 0),
  ('caps.tickets_per_ip_day', '3', 0, 0),
  ('caps.tickets_per_day', '100', 0, 0),
  ('caps.ticket_status_per_ip_hour', '10', 0, 0),
  ('caps.media_daily_mb', '800', 0, 0),
  ('caps.media_daily_reads', '2000', 0, 0);
