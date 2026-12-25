-- Run each query in D1 console after schema3; expected results in comments.
SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' ORDER BY name;
-- expect 9: admin_activity, announcements, site_settings, storage_totals,
-- support_tickets, ticket_replies, usage_counters, used_upload_tokens, videos
SELECT COUNT(*) AS settings_rows FROM site_settings;
-- expect 31
PRAGMA table_info(announcements);
-- expect: id, title, body, is_active, sort_order, starts_at, ends_at, created_at, updated_at
PRAGMA table_info(site_settings);
-- expect: key, value_json, is_public, updated_at
PRAGMA table_info(videos);
-- expect 19 columns incl. ludo_username, video_date, incomplete_key, pending_key, approved_key, refresh_count
SELECT id, title, body FROM announcements WHERE is_active = 1 AND (starts_at IS NULL OR starts_at <= 9999999999) AND (ends_at IS NULL OR ends_at >= 0) ORDER BY sort_order ASC, created_at DESC LIMIT 20;
-- expect: no error (0 rows is fine) -- this is the exact bootstrap query shape
