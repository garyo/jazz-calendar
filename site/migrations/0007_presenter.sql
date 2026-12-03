-- Who presents a gig, such as a concert series, when not the venue. Public: the scraper
-- reads it with the gig and the listing credits it.
ALTER TABLE submissions ADD COLUMN presenter TEXT;
