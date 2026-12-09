-- Mail sent to the listings address (worker-mail.ts). The raw message is in R2 at
-- mail/<id>.eml until the scraper ignores it; this row records where it stands.
-- Timestamps are ISO 8601 UTC. sender is the From header's address, lowercased.
CREATE TABLE mail (
  id TEXT PRIMARY KEY,
  received TEXT NOT NULL,
  sender TEXT NOT NULL,
  subject TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new'
    CHECK (status IN ('new', 'done', 'ignored', 'failed')),
  handled TEXT,
  note TEXT                    -- what the scraper made of it
);

CREATE INDEX mail_by_status ON mail (status, received);
