-- JDC D1 migration (c422a776): failed-upload daily-limit release columns.
-- Run on live D1 jdc-db BEFORE deploying the new jdc-worker.js.
-- Run each statement separately: if a column already exists, that one
-- statement errors with "duplicate column name" -- skip it, data untouched.
-- Note: new worker also falls back gracefully if these columns are missing.
ALTER TABLE videos ADD COLUMN upload_day TEXT;
ALTER TABLE videos ADD COLUMN upload_scope TEXT;
