-- JDC D1 RESET / FIX -- one-paste fix for wrong schema in jdc-db.
-- Drops the wrong tables (attempts/players etc.) AND the JDC tables,
-- then recreates the exact schema the worker (jdc-worker.js) uses + seed.
-- Safe now: staging is fresh, no real videos/tickets yet. Do NOT run
-- after real data exists -- it deletes videos/tickets/settings.
-- If other wrong table names remain, list them first:
--   SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%';
-- and DROP TABLE IF EXISTS <name>; each one not in the keep-list below.
-- Keep-list: videos, support_tickets, ticket_replies, site_settings,
-- announcements, admin_activity, storage_totals, usage_counters, used_upload_tokens
DROP TABLE IF EXISTS attempts;
DROP TABLE IF EXISTS players;
DROP TABLE IF EXISTS ticket_replies;
DROP TABLE IF EXISTS support_tickets;
DROP TABLE IF EXISTS videos;
DROP TABLE IF EXISTS announcements;
DROP TABLE IF EXISTS admin_activity;
DROP TABLE IF EXISTS site_settings;
DROP TABLE IF EXISTS storage_totals;
DROP TABLE IF EXISTS usage_counters;
DROP TABLE IF EXISTS used_upload_tokens;

-- JDC website D1 schema (final B2 design, section 1)
CREATE TABLE IF NOT EXISTS videos (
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
CREATE INDEX IF NOT EXISTS idx_videos_status_created ON videos(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_videos_status_date ON videos(status, video_date DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS support_tickets (
  id TEXT PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL DEFAULT 'support' CHECK (source IN ('support','portal')),
  name TEXT NOT NULL,
  ludo_star_id TEXT,
  category TEXT,
  question TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  closed_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tickets_status_created ON support_tickets(status, created_at DESC);

CREATE TABLE IF NOT EXISTS site_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  is_public INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS announcements (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 0,
  starts_at INTEGER,
  ends_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_activity (
  id TEXT PRIMARY KEY,
  action TEXT NOT NULL,
  target_type TEXT,
  target_id TEXT,
  before_status TEXT,
  after_status TEXT,
  detail_json TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_created ON admin_activity(created_at DESC);

CREATE TABLE IF NOT EXISTS storage_totals (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  pending_reserved_bytes INTEGER NOT NULL DEFAULT 0,
  approved_bytes INTEGER NOT NULL DEFAULT 0,
  spotlight_bytes INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO storage_totals (id, pending_reserved_bytes, approved_bytes) VALUES (1, 0, 0);

CREATE TABLE IF NOT EXISTS usage_counters (
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  scope TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind, scope)
);

CREATE TABLE IF NOT EXISTS used_upload_tokens (
  token_hash TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_replies (
  id TEXT PRIMARY KEY,
  ticket_id TEXT NOT NULL REFERENCES support_tickets(id),
  sender TEXT NOT NULL DEFAULT 'admin' CHECK (sender IN ('admin','player')),
  body TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ticket_replies_ticket ON ticket_replies(ticket_id, created_at ASC);

-- Default settings. Safe to re-run: existing values are kept (INSERT OR IGNORE).
-- Social links start empty = icon hidden. Enigma adds the real Snapchat link
-- in final configuration; no Snapchat ID text is ever displayed.
INSERT OR IGNORE INTO site_settings (key, value_json, is_public, updated_at) VALUES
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
