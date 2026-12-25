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
