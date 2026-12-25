-- JDC D1 RESET SCHEMA 3 -- exact schema derived from every SQL query in
-- jdc-worker.js (76 DB.prepare call sites; settings keys from loadSettings /
-- setSetting / CAP_DEFS / menuOf / capsOf in the same file).
--
-- SCHEMA3 = schema2 content, re-issue because live bootstrap returns
-- server_error while local schema2 bootstrap returns 200: the live D1
-- therefore does NOT match schema2 (wrong/missing table or column, e.g.
-- announcements without is_active/sort_order/starts_at/ends_at), or the
-- Worker DB binding points at a different/empty database.
-- Run via: npx wrangler d1 execute jdc-db --remote --file=jdc-reset-schema3.sql
-- (multi-statement safe). If using the D1 console, run the three part files
-- jdc-schema3-part1/2/3.sql in order instead of one big paste.
-- After running, verify with jdc-schema3-verify.sql and check the Worker
-- binding DB -> jdc-db (database_id in wrangler.jsonc) before retesting.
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

