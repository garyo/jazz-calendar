-- Mail passed on to the owner is listed too, with status 'passed': its sender and subject,
-- never its text, which isn't kept. SQLite can't change a CHECK constraint, so the table is
-- rebuilt.
CREATE TABLE mail_new (
  id TEXT PRIMARY KEY,
  received TEXT NOT NULL,
  sender TEXT NOT NULL,
  subject TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new'
    CHECK (status IN ('new', 'done', 'ignored', 'failed', 'passed')),
  handled TEXT,
  note TEXT                    -- what the scraper made of it, or why it was passed on
);

INSERT INTO mail_new (id, received, sender, subject, status, handled, note)
  SELECT id, received, sender, subject, status, handled, note FROM mail;
DROP TABLE mail;
ALTER TABLE mail_new RENAME TO mail;
CREATE INDEX mail_by_status ON mail (status, received);
