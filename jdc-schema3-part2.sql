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

