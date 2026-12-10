-- The senders whose mail the scraper reads gigs from (worker-mailers.ts), edited on the
-- review page. senders is a JSON list of lowercase addresses, or "@domain" for any address
-- there; private is 0 or 1.
CREATE TABLE mailers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  senders TEXT NOT NULL,
  presenter TEXT,
  venue TEXT,
  url TEXT,
  hints TEXT,
  private INTEGER NOT NULL DEFAULT 0,
  notes TEXT,
  created_at TEXT NOT NULL
);
