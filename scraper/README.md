# jazzcal — the scraper

Collects jazz and jazz-adjacent events from Boston-area venues and calendars, and publishes
them to the site as `events.json` and `status.json`. The site builds its `/calendar.ics`
feeds from `events.json`.

```sh
uv sync
uv run jazzcal run                 # scrape every enabled source, build var/out/
uv run jazzcal run --source nec    # just one source (repeatable)
uv run jazzcal show lilypad        # print what a source yields, without storing it
uv run jazzcal run --offline       # rebuild from cached pages only, no network
uv run jazzcal publish             # upload var/out/ to the site
uv run jazzcal submit ../private/gigs.json  # queue gigs for review on /admin (see submit.py)
uv run jazzcal mail --file saved.eml  # show what an email would queue (see mail.py)
uv run jazzcal schema              # regenerate ../schema/events.schema.json
uv run jazzcal adapters            # list the adapters and the options each takes
```

Checks: `uv run ruff format . && uv run ruff check . && uvx ty check && uv run pytest -q`

## How it works

- **`../data/venues.yaml`** is the venue registry. **`../data/sources.yaml`** lists the
  sources, each handled by an *adapter* for its platform (`ics`, `tribe`, `jsonld`,
  `squarespace`, ...). Their order sets priority when two sources list the same event.
  Loading checks every source, enabled or not: its settings (`models.Source`) and its
  adapter's `options`. A misspelled or ill-typed setting, a regex that doesn't compile or an
  unknown adapter stops the run with the source's id.
- **Adapters** (`src/jazzcal/adapters/`) fetch through `http.Http` and return
  `ScrapedEvent`s. Parsing is a pure function tested against saved pages in
  `tests/fixtures/`. An adapter that takes options declares them as a pydantic model,
  `@adapter("jsonld", options=JsonLdOptions)`, and receives them parsed. Shared helpers for
  clock times, all-caps titles, cancellations and JSON-LD live in `adapters/__init__.py`
  and `adapters/times.py`. A `ScrapedEvent` drops an end that isn't after its start.
- **`http.Http`** is polite and careful by construction:
  - It sends an identifying User-Agent.
  - It honors robots.txt (RFC 9309, wildcards included) and Crawl-delay. A robots.txt that
    answers with a server error blocks its host for the rest of the run, but isn't cached.
  - It waits at least 3 s between requests to a host.
  - It retries a server error, timeout or failed connection twice, backing off (5 s, then
    10 s) or waiting out a Retry-After of up to a minute. A longer Retry-After ends the try.
  - Pages fetched within `--max-age` (6 h) come from the cache in `var/cache/`; older ones are
    revalidated with a conditional GET. Event detail pages that adapters follow from a list
    page are reused for 5 days (`DETAIL_MAX_AGE`); the list pages still refresh every run.
  - It follows at most 5 redirects, and checks robots.txt for every host along the way.
  - It fetches only http(s) URLs on public addresses, so a page can't redirect it into
    the local network. The site's own host (`$JAZZCAL_SITE`) is exempt, for local testing.
  - It stops reading a response at 10 MB.
- **`store.Store`** (SQLite, `var/jazzcal.db`) keeps every source's listings.
  - A source that fails keeps its last good listings, and the failure shows in `status.json`.
    After 7 days of failures its events are dropped.
  - A run that finds no events at all counts as a failure ("0 events (had N upcoming last
    run)") when the last successful run found shows still to come. That's usually a broken
    page rather than an empty calendar.
  - An event a source stops listing is dropped after two runs without it.
  - After each scrape, the store forgets listings a source has dropped whose events ended over
    30 days ago, and the cache deletes pages unused for 30 days (except on `--offline` runs).
- **`pipeline.scrape_source`** runs a source's adapter and applies its `title_strip` and
  `title_replace` to the titles (`Source.retitle`, ignoring case). When the adapter finds
  nothing and the source has a `fallback` (`llmtext`), it tries that on the same page. The
  fallback's events are listed, but the run is recorded as failed ("textschedule found
  nothing; llmtext found 12"), so the adapter that stopped reading the page shows in
  `status.json` and in alerts. Both finding nothing is an empty calendar, judged as above;
  the fallback failing fails the run. `jazzcal show` prints what it returns.
- **`pipeline.build`**:
  1. Resolves venues (by id, name, alias or street address).
  2. Classifies each event as jazz, adjacent or other (`classify.py`).
  3. Merges duplicates (same venue and night, similar title, and a start within an hour, or
     the same start when one source lists a show twice). A set starting before 4 am belongs
     to the previous night (`config.night_of`), as on the site.
  4. Drops past events.
  5. Gives each event a stable id, which is also its calendar UID. A new event's id derives
     from its leading listing (`sha1(source|uid)`). Each listing remembers the id it was
     published under, and an event keeps the id of its longest-standing listing. So when a
     higher-priority source starts or stops listing a show, calendar apps don't see it
     deleted and added again.

### When sources keep failing

If an enabled source fails on 2 runs in a row, the run sends one [ntfy](https://ntfy.sh)
notification listing every such source with its error. While they keep failing it repeats
at most once a week, or sooner when another source starts failing. It uses the same settings
as `deploy/run.sh`: `NTFY_USER` and `NTFY_PASS` (nothing is sent without them), `NTFY_URL`
(default `https://ntfy.oberbrunner.com`) and `NTFY_TOPIC` (default `misc`). A failed
notification never fails the run. `run.sh` posts separately, at high priority, when a whole
run fails: on the first failure in a row only, then once more, at normal priority, when the
command next succeeds. A marker in `var/` (`failing-run`, `failing-refresh`) remembers which
commands are failing, so a broken commit alerts once, not every minute. A failed daily run
also uploads no `status.json`, so the site's stale-data alarm keeps reminding you daily.

### Weekly regulars

`../data/regulars.yaml` lists standing series that venues publish with no dated listings, such
as Wally's jam. The feed carries them in a separate `regulars` list, and the site shows them in
their own section. They never become calendar events: a standing schedule doesn't promise any
particular night. Only list what a venue or organizer stands behind, and recheck it now and
then. `when` is the schedule in the venue's words; `days` (plus `nth`, for e.g. 1st and 3rd
Fridays) lets the site show a series in views of the days it usually runs.

### Venues and regulars added on the site

The owner can add venues and approve regulars on the site's `/admin` page, which keeps them in
D1. Each scrape (not `--offline`) saves `$JAZZCAL_SITE/api/registry` to `var/site-registry.json`
with `JAZZCAL_PUBLISH_TOKEN` (`site_registry.py`); when the site can't be reached it keeps the
last copy. `Registry.load` adds that copy's venues after `venues.yaml`, whose entries win on a
shared id, and its regulars after `regulars.yaml`, skipping any at an unknown venue. Added venues
resolve venue names like any other, so other sources' listings there are kept too.

### Removing listings on request

We remove any venue's or performer's listings when asked. The repo is public, so nothing in it
records who asked: listings are hidden on the site's `/admin` page (its Hidden tab, kept in D1
with a private note), and only a venue's opt-out goes in `venues.yaml`.

| Asked to remove | Do this |
|---|---|
| One listing | Hidden tab: words from its title, plus its venue and night. |
| A performer, everywhere | Hidden tab: their name alone. That covers their weekly series too. |
| A submitted gig or series | "Unpublish" it on `/admin` (or hide it as above). |
| A venue added on `/admin` | Unpublish its listings, then delete it on the Venues tab. If it may be added again, also add it to `venues.yaml` with `opted_out`. |
| A venue in `venues.yaml` | Set `opted_out: <date>` on it, and `enabled: false` on its own sources. |
| A series in `regulars.yaml` | Delete the entry, or hide it by title. |

Changes on `/admin` go live within a minute or two (see below). A hidden listing's fields must
all match; title words match as whole words, ignoring case. The scraper reads hidden listings
with the site's venues and regulars (`site_registry.py`, without the note) and drops every
source's copy of a match before merging; one without a night also hides matching regulars.

An opted-out venue stays in `venues.yaml` so its name, aliases and address still recognize its
listings from every source, aggregators included; they're dropped, its own sources aren't
fetched, and it leaves the feed. A venue added on the site that matches it by name or address is
skipped, so it can't come back under another id. A `venues.yaml` change goes live with the next
daily run once pushed; to act at once, `git pull` in the Mac's checkout and `sudo launchctl
kickstart system/com.bostonjazzcalendar.scraper`.

### Publishing approvals quickly

`/api/registry` also reports the feed's *revision*, a count the site bumps with every change to
what the feed shows (an approval, unpublishing, confirming a regular, a venue edit). A publish
that included the approved submissions records the revision it read in `var/published-revision`:
a full `jazzcal run --publish` (not one limited by `--source`), or `jazzcal refresh`.

`jazzcal refresh` runs every minute. It reads the registry and stops there unless the
revision has moved on. Otherwise it scrapes only the `submissions` source, rebuilds the feed with
every other source as last scraped, and uploads `events.json`. It leaves the rest to the daily
run: `status.json` (the site's stale-data alarm watches its age), the healthcheck ping, and the
feed's `generated_at`, which stays the last full build's. Whichever of the two runs first, a
refresh after it does nothing. Every command that changes `var/` holds a lock
(`var/jazzcal.lock`, `runlock.py`), so the two never overlap; the second waits.

### Runs asked for on the review page

The review page's Runs tab asks the scraper to run now rather than wait for the daily run: a
full run, one source, or a rebuild (no scraping: the feed rebuilt from the store with the latest
code, for a change to the code or the rules, then `events.json` uploaded as a refresh does). The
site keeps the requests in D1 and serves the oldest queued one in `/api/registry`. When
`jazzcal refresh` finds one, it does nothing else and exits 10; `deploy/run.sh` then pulls main
and runs `jazzcal requested`, which tells the site the run has started (`POST /api/runs/:id`),
carries it out and reports how it ended, with the error if it failed. Its scraping ignores the
page cache (`--max-age 0`), so the site spaces these runs out: a full run every half hour, one
source every ten minutes.

### Gigs from mail

Mail to `newsletters@bostonjazzcalendar.com` reaches the site's Worker through Cloudflare Email
Routing. The Worker keeps mail from the senders listed on the review page's Mail tab, and the
owner's own (the `MAIL_OWNER` secret), and passes the rest on to the owner
(`site/src/worker-mail.ts`); `/api/registry` serves the senders and counts what's waiting, so
`jazzcal refresh` reads it within a minute (`mail.py`). The owner's mail is a forward, read as
from its original sender when that's listed. Mail from or forwarded from a *private* sender is
never shown to a model. A model (`mail.MODEL`) lists the shows the email announces; a show is
kept only when the email bears out its title, date and time, as with `llmtext`, and only the
jazz and adjacent ones still to come, not in the feed and not queued from earlier mail, are
queued for review on /admin (with `JAZZCAL_SUBMIT_TOKEN`). When an email gives a show no
title, as a musician's note often doesn't, the title need only be made of the email's words.
A date it gives as "this Sunday", "Friday" or "tomorrow" counts from when the email was
written, the earliest of its Date lines (in a forward, the original's), and the gig's notes
say so; "next Sunday", which people read differently, isn't taken.
The Mail tab shows what came of each message, a log of what became of each show the model
listed (queued, or left out and why), and the text the model read. It lists mail passed on to
the owner too, by sender and subject, so a new sender (such as Eventbrite) is easy to spot
and add.

Mail may give no more than a link to an Eventbrite event, as when a Facebook event's ticket
link is all there is to copy. With `EVENTBRITE_TOKEN` (a free personal token: Eventbrite's
Account Settings, Developer Links, API Keys), the title, time, venue and price Eventbrite's API
gives for each event a message links to join the text the model reads (`eventbrite.py`), and
the event's page becomes the gig's link. Eventbrite's terms forbid scraping its pages, so
nothing reads them. Without the token, the Mail tab's note says the links were left.

To teach it a new newsletter, add the sender on the Mail tab with hints on how its mail is laid
out and subscribe the address; a request to confirm the subscription still comes to the owner.
Save a message's original from the Mail tab and `jazzcal mail --file saved.eml` shows what it
would yield, queueing nothing; the Mail tab's Read again tries a message once more.

The `submissions` source is `exact`: it lists exactly what's approved, so a gig it stops listing
leaves the feed at once, rather than after the two missed runs other sources get.

### Submitted gigs

Musicians and venues can submit gigs on the site; the owner approves them on its `/admin` page
(see `../site/README.md`). The `submissions` source reads the approved, upcoming ones from
`$JAZZCAL_SITE/api/submissions/approved` with `JAZZCAL_PUBLISH_TOKEN`, so it needs no settings
of its own. Each comes with the venue id and relevance the editor chose (`ScrapedEvent.relevance`,
which `classify.py` takes as certain) and links to the page the submitter gave as confirmation.
It sits below the venues' own sources, so their listing of the same show wins. To try it against
a local `wrangler dev`: `JAZZCAL_SITE=http://127.0.0.1:8787 uv run jazzcal show submissions`.

### Classification

`classify.py` decides jazz, adjacent or other with keyword rules. A ruling is *certain* when
it rests on something decisive: the source's word, an explicit jazz genre in the title or tags,
or a dedicated jazz room. The rest are guesses.

With `--classifier claude-haiku-5-5` (or `JAZZCAL_CLASSIFIER`), those guesses go to a language
model (`llm.py`), 25 listings per request, one question per title at each venue. A model may
carry an effort, as in `claude-sonnet-5-5@medium` (default low). Verdicts are cached in the
store by content, model and prompt, so only new or changed listings cost anything.
- It may answer "unknown", which changes nothing.
- It can drop a listing the rules kept only when at least 85% sure. Missing a local gig is
  worse than listing a stray show.
- A source's `unknown:` setting gives the fallback for rooms where unfamiliar acts are
  usually jazz.

With `--lookup claude-haiku-5-5` (or `JAZZCAL_LOOKUP`), the answers it's unsure of (under 80%
confidence, or "unknown") are asked again, one act at a time, by a model that can search the
web: a listing's text often doesn't say what the act plays, and a small model may not know the
name. Up to three searches per act, at about a cent each.

The owner reviews what stays doubtful. Each build lists in `review.json` the acts answered with
under 80% confidence, the "unknown"s that were looked up or are at venues that book jazz
regularly (unknowns elsewhere are nearly all other music), and, at those venues, acts a lookup
left off the calendar: a lookup can confidently mistake a local player for someone else of the
same name. The site's review page shows them (the Acts
tab), and a weekly ntfy note says how many are waiting. The owner's ruling comes back through
`/api/registry` and settles that title at that venue for good, over the rules and the model.

`uv run jazzcal eval [--classifier MODEL]` scores rules alone and rules plus the model against
the hand labels in `eval/labels.yaml` and the owner's rulings. It leads with missed shows. A
labeled listing is scored from a private copy in the store once its source drops it
(`Store.save_labeled`), so labels outlive their shows. Any classifier that has a `name` and
`classify(questions) -> {id: Verdict}` can be compared this way.

### Reading pages with a model

The `llmtext` adapter reads a page's text with a language model (`$JAZZCAL_EXTRACTOR`,
default `claude-haiku-5-5`, with `ANTHROPIC_API_KEY`), for schedules written as prose or in
layouts no adapter knows. It's meant mostly as a source's `fallback`, for when the page
changes and the source's own adapter finds nothing, until that adapter is fixed. It only
keeps what the page bears out:
each listing quotes the page's words for its date and time, and is dropped unless the quotes
and the title are on the page and our own parsers read the same date and start time from the
quotes. Answers are cached by the page's text (`var/cache/llmtext/`), so an unchanged page
costs nothing. Effort stays at `medium`: at `low`, models stopped after a dozen listings of a
long page.

We publish facts and links only, never venue descriptions or images. Every event links back to
its venue or source. The feed's `sources` list credits each source its events came from, and a
listing that came through a third party (`via: true`, e.g. Ticketmaster) says so on the site
and in calendar descriptions ("Listing via Ticketmaster").

## Adding a source

1. Find the venue's most structured data. In order of preference: an ICS feed, a JSON API,
   JSON-LD in the page, then HTML. See `../research/venues.md`. A venue or presenter that
   sells tickets on Eventbrite is an `eventbrite` source: its organizer id ends its page's
   address, eventbrite.com/o/<name>-<id> (an event page names its organizer).
2. Check robots.txt. If it disallows the path, don't work around it; ask the venue instead.
3. Add the venue to `venues.yaml` if it's new, then the source to `sources.yaml`, with a
   `credit`: a name and public page for people, plus `via: true` when it's a third party to
   the venue (a ticket seller or aggregator). The site and calendar feeds credit it from there.
   The file's header describes the settings any source can have (`include`, `exclude`,
   `unknown`, `title_strip`, ...); `uv run jazzcal adapters` lists each adapter's `options`.
   Both are checked when the registry loads, so a typo fails at once rather than being
   ignored.
4. Check what comes out with `uv run jazzcal show <id>` and `uv run jazzcal run --source <id>`.
5. Save a test fixture, then redact it before committing:
   `uv run python tests/redact.py [--keep SELECTOR] tests/fixtures/<file>`. Fixtures keep
   facts and structure only, never venue descriptions, bios or images.

## Deployment

The scraper runs once a day on a small always-on machine and publishes to the Cloudflare site
through its authenticated publish API (see `../site/README.md`). Secrets live in an env file
outside the repo; `deploy/jazzcal.env.example` lists them.

### macOS (launchd), the current setup

```sh
git clone <repo> ~/src/jazz-calendar && cd ~/src/jazz-calendar/scraper && uv sync --frozen
mkdir -p ~/.config/jazzcal
install -m 600 deploy/jazzcal.env.example ~/.config/jazzcal/env   # then fill it in
deploy/run.sh                                                    # one manual run to check
sudo cp deploy/com.bostonjazzcalendar.scraper.plist /Library/LaunchDaemons/
sudo launchctl bootstrap system /Library/LaunchDaemons/com.bostonjazzcalendar.scraper.plist
```

Replace `USERNAME` in the plist with the account that runs it (`sed -i "" "s/USERNAME/$(whoami)/g" ...`).

Then the one-minute refresh (see "Publishing approvals quickly"):

```sh
sudo cp deploy/com.bostonjazzcalendar.refresh.plist /Library/LaunchDaemons/
sudo sed -i "" "s/USERNAME/$(whoami)/g" /Library/LaunchDaemons/com.bostonjazzcalendar.refresh.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/com.bostonjazzcalendar.refresh.plist
```

`deploy/run.sh` with no arguments pulls main and does the daily run; `deploy/run.sh refresh`
runs `jazzcal refresh` on the code already checked out, so the refresh doesn't pull every
minute and picks up new code after the next daily run, or with a run asked for on the review
page, which pulls first.

Day to day:
- Run now: the review page's Runs tab, or `sudo launchctl kickstart system/com.bostonjazzcalendar.scraper`
- Logs: `~/Library/Logs/jazzcal.log`, and `~/Library/Logs/jazzcal-refresh.log` for the refresh
- Update: push to main. Each run pulls first (fast-forward only), so it takes effect on the
  next run; to deploy sooner, `git pull` on the machine and run it now.
- Remove: `sudo launchctl bootout system/com.bostonjazzcalendar.scraper` (and `.refresh`)

### Linux (systemd)

```sh
sudo useradd --system --home /opt/jazz-calendar jazzcal
sudo git clone <repo> /opt/jazz-calendar && sudo chown -R jazzcal /opt/jazz-calendar
sudo -u jazzcal sh -c 'cd /opt/jazz-calendar/scraper && uv sync --frozen'
sudo install -m 600 deploy/jazzcal.env.example /etc/jazzcal.env   # then edit it
sudo cp deploy/jazzcal*.service deploy/jazzcal*.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now jazzcal.timer jazzcal-refresh.timer
```

Run now with `sudo systemctl start jazzcal`; logs are in `journalctl -u jazzcal`. Each run
pulls main first, as on macOS.

Either way, set `JAZZCAL_HEALTHCHECK_URL` to get an alert when daily runs stop.

`jazzcal publish` uploads `events.json`, then `status.json`, so the status always describes
a publish that went through. Every upload of `events.json` is followed by the link-preview
cards that each build draws from it (`card.py`): tonight's and tomorrow night's shows as
`og/<night>.png`, which the site shows in previews of links to it. A card that fails to upload
only logs a warning, since the site falls back to its static image. Each upload is retried up to 3 times on server errors and failed
connections. The healthcheck ping comes last; if it fails, the run logs a warning but still
succeeds.
