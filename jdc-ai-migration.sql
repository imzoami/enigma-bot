-- JDC D1 migration: allow AI auto-replies in ticket_replies.
-- Live DB (schema3) has CHECK (sender IN ('admin','player')).
-- SQLite cannot alter a CHECK, so recreate the table preserving all rows.
-- Run once on jdc-db BEFORE deploying the AI worker. Safe to re-run:
-- after migration the same steps rebuild the identical table.
CREATE TABLE IF NOT EXISTS ticket_replies_new (
  id TEXT PRIMARY KEY,
  ticket_id TEXT NOT NULL REFERENCES support_tickets(id),
  sender TEXT NOT NULL DEFAULT 'admin' CHECK (sender IN ('admin','player','ai')),
  body TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
INSERT OR IGNORE INTO ticket_replies_new (id, ticket_id, sender, body, created_at, updated_at)
  SELECT id, ticket_id, sender, body, created_at, updated_at FROM ticket_replies;
DROP TABLE ticket_replies;
ALTER TABLE ticket_replies_new RENAME TO ticket_replies;
CREATE INDEX IF NOT EXISTS idx_ticket_replies_ticket ON ticket_replies(ticket_id, created_at ASC);
