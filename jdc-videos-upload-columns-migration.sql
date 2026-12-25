-- JDC D1 migration (a1d045ca): failed-upload daily-limit release columns.
-- Run ONCE on live D1 jdc-db BEFORE deploying the new jdc-worker.js.
-- Do NOT re-run: SQLite/D1 ADD COLUMN has no IF NOT EXISTS, a second run
-- fails with "duplicate column name" (harmless, data is not touched).
-- Existing rows keep NULL upload_day/upload_scope; new uploads fill them.
ALTER TABLE videos ADD COLUMN upload_day TEXT;
ALTER TABLE videos ADD COLUMN upload_scope TEXT;
