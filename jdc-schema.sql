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
