-- How many shows the scraper queued from each message it read, for the Mail tab's
-- summary. Messages read before this have it in their note: "queued 2: ..." or
-- "queued nothing", which casts to 0.
ALTER TABLE mail ADD COLUMN queued INTEGER;

UPDATE mail SET queued = CAST(substr(note, 8) AS INTEGER)
WHERE status = 'done' AND note LIKE 'queued %';
