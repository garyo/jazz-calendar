"""Scrape sources into the store, then build the published feed from it."""

import hashlib
import itertools
import logging
import re
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from textwrap import shorten
from typing import NamedTuple
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from jazzcal import notify
from jazzcal.adapters import get_adapter, is_cancelled, uncancelled
from jazzcal.classify import Ruling, classify, tags
from jazzcal.config import TZ, Registry, VenueConfig, night_of
from jazzcal.export import site_url
from jazzcal.http import Http, redact
from jazzcal.llm import Classifier, Question, Verdict
from jazzcal.models import (
    Event,
    EventsFile,
    JazzLevel,
    ReviewAct,
    ReviewFile,
    ScrapedEvent,
    Source,
    SourceCredit,
    StatusFile,
)
from jazzcal.store import MAX_MISSES, Store

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(days=7)
"""Stop publishing a failing source's events this long after its last success."""
PAST_GRACE = timedelta(hours=3)
"""Keep events without an end time this long after they start."""
SAME_EVENT_WINDOW = timedelta(minutes=60)
SAME_TITLE_SCORE = 85
DROP_CONFIDENCE = 0.85
"""A classifier may drop a listing the rules kept only when at least this sure."""
ADD_CONFIDENCE = 0.5
"""...and add one the rules left out only when at least this sure."""
REVIEW_BELOW = 0.8
"""Answers less sure than this, or "unknown", are looked up on the web (with a lookup
classifier), and any still in doubt go to the owner for review (see _for_review)."""
REMIND_EVERY = timedelta(days=7)
"""How often to remind the owner of acts awaiting review."""
DESCRIPTION_LIMIT = 1200
"""Characters of description a classifier sees; enough to identify the act."""
VENUE_PROFILES = {
    "dedicated": "a jazz club",
    "regular": "books jazz regularly among other music",
    "occasional": "mostly non-jazz; books jazz occasionally",
}
ALERT_AFTER = 2
"""Consecutive failed runs after which a source is worth a notification..."""
ALERT_EVERY = timedelta(days=7)
"""...and how often to repeat it while the source keeps failing."""
KEEP_FOR = timedelta(days=30)
"""How long to remember past events their sources have dropped, and cached pages unused."""
FETCH_THREADS = 6
"""How many hosts are fetched at once."""


def scrape(
    registry: Registry,
    store: Store,
    http: Http,
    only: set[str] | None = None,
    now: datetime | None = None,
) -> None:
    now = now or datetime.now(TZ)
    sources = [
        s
        for s in registry.sources
        if s.enabled
        and not (only and s.id not in only)
        and not (s.venue and registry.venues[s.venue].opted_out)
    ]
    for source, outcome in _fetch_all(sources, http):
        if isinstance(outcome, Exception):
            # One broken source must not stop the others; its last good listings stand.
            log.error("source %s failed", source.id, exc_info=outcome)
            store.record_failure(source.id, redact(f"{type(outcome).__name__}: {outcome}"))
            continue
        events, problem = outcome
        log.info("source %s: %d events", source.id, len(events))
        # Nothing at all, where the last run found shows still to come, more likely means a
        # broken page than an empty calendar: keep the last good listings.
        if (
            not events
            and not source.exact
            and (had := sum(not _past(e, now) for e in store.last_found(source.id)))
        ):
            found_by = (
                f"{source.adapter} or {source.fallback}" if source.fallback else source.adapter
            )
            error = f"0 events from {found_by} (had {had} upcoming last run)"
            log.warning("source %s: %s; keeping its listings", source.id, error)
            store.record_failure(source.id, error)
            continue
        store.record_success(source.id, events, problem)

    listings = store.prune(now - KEEP_FOR)
    pages = 0 if http.offline else http.prune_cache(KEEP_FOR)  # offline runs need the cache
    log.info("pruned %d old listings and %d cached pages", listings, pages)


Scraped = tuple[list[ScrapedEvent], str | None]


def _fetch_all(sources: list[Source], http: Http) -> list[tuple[Source, Scraped | Exception]]:
    """Each source's listings, or the error that stopped it, in the sources' order.

    Sources on different hosts are fetched at once, those on the same host one after another.
    Politeness doesn't rest on this grouping: the Http client spaces each host's requests
    whichever threads make them."""
    by_host: dict[str, list[Source]] = {}
    for source in sources:
        by_host.setdefault(urlsplit(source.url).hostname or source.url, []).append(source)

    def fetch(group: list[Source]) -> dict[str, Scraped | Exception]:
        outcomes: dict[str, Scraped | Exception] = {}
        for source in group:
            try:
                outcomes[source.id] = scrape_source(source, http)
            except Exception as e:
                outcomes[source.id] = e
        return outcomes

    with ThreadPoolExecutor(FETCH_THREADS, thread_name_prefix="fetch") as pool:
        outcomes = {k: v for done in pool.map(fetch, by_host.values()) for k, v in done.items()}
    return [(source, outcomes[source.id]) for source in sources]


def scrape_source(source: Source, http: Http) -> Scraped:
    """What a source lists, with the source's title rewrites applied, less any they leave
    without a title; and a problem to report, if any.

    The events are its adapter's or, when the adapter finds none and the source has a
    fallback, the fallback's. The fallback finding something means the adapter has likely
    stopped reading the page, which is the problem; the fallback failing raises."""
    events, problem = get_adapter(source.adapter)(source, http), None
    if not events and source.fallback:
        try:
            events = get_adapter(source.fallback)(source, http)
        except Exception as e:
            raise FallbackError(
                f"{source.adapter} found nothing and {source.fallback} failed: "
                f"{type(e).__name__}: {e}"
            ) from e
        if events:
            problem = f"{source.adapter} found nothing; {source.fallback} found {len(events)}"
            log.warning("source %s: %s", source.id, problem)
    if source.title_strip or source.title_replace:
        events = [
            e.model_copy(update={"title": title})
            for e in events
            if (title := source.retitle(e.title))
        ]
    return events, problem


def _cancellation(event: ScrapedEvent) -> ScrapedEvent:
    """The event marked cancelled, without the label, when its title says it's cancelled."""
    if not is_cancelled(event.title):
        return event
    title = uncancelled(event.title) or event.title
    return event.model_copy(update={"title": title, "cancelled": True})


class FallbackError(Exception):
    """A source's adapter found nothing, and its fallback failed."""


def _past(event: ScrapedEvent, now: datetime) -> bool:
    return (event.end or event.start + PAST_GRACE) < now


def alert_failing(
    registry: Registry,
    store: Store,
    now: datetime,
    send: Callable[[str, str], bool] = notify.send,
) -> None:
    """Send one notification listing every enabled source that has failed ALERT_AFTER runs in
    a row, when one of them has just got there or hasn't been mentioned for ALERT_EVERY."""
    enabled = {s.id for s in registry.sources if s.enabled}
    failing = [f for f in store.failing(ALERT_AFTER) if f.source in enabled]
    if not any(f.notified is None or now - f.notified >= ALERT_EVERY for f in failing):
        return
    lines = [f"{f.source} ({f.runs} runs): {shorten(redact(f.error), 120)}" for f in failing]
    sources = "source" if len(failing) == 1 else "sources"
    title = f"Boston Jazz Calendar: {len(failing)} {sources} failing"
    if send(title, "\n".join(lines)):
        store.mark_notified([f.source for f in failing], now)


@dataclass
class Candidate:
    priority: int
    source: Source
    scraped: ScrapedEvent
    venue: str
    ruling: Ruling
    first_seen: str = ""
    """When the source first listed it, as stored (ISO 8601, UTC)."""
    published_id: str | None = None
    """The id it was last published under."""
    verdict: Verdict | None = None
    """The classifier's answer, when it was asked."""
    searched: bool = False
    """Whether that answer came from looking the act up."""
    merged: list["Candidate"] = field(default_factory=list)
    id: str = ""
    """The id to publish it under, once _assign_ids has run."""

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys([self.source.id, *(m.source.id for m in self.merged)]))


class Built(NamedTuple):
    feed: EventsFile
    status: StatusFile
    review: ReviewFile


def build(
    registry: Registry,
    store: Store,
    now: datetime,
    classifier: Classifier | None = None,
    lookup: Classifier | None = None,
) -> Built:
    candidates = []
    unresolved: Counter[str] = Counter()
    withheld = 0
    statuses = []
    for priority, source in enumerate(registry.sources):
        status = store.status(source.id)
        if status:
            statuses.append(status)
        if not (source.enabled and status and status.last_success):
            continue
        if now - status.last_success > STALE_AFTER:
            log.warning("source %s stale since %s; skipping it", source.id, status.last_success)
            continue
        published_ids = store.published_ids(source.id)
        for listing in store.current(source.id, 1 if source.exact else MAX_MISSES):
            scraped = _cancellation(listing)
            if _past(scraped, now):
                continue
            venue_id = registry.venue_for(source, scraped)
            if not venue_id:
                unresolved[f"{source.id}: {scraped.venue_name or scraped.venue}"] += 1
                continue
            if registry.withheld(venue_id, scraped.title, night_of(scraped)):
                withheld += 1
                continue
            if owned := registry.ruled(venue_id, scraped.title):
                store.save_labeled(source.id, venue_id, scraped)
            ruling = (
                Ruling(owned, True)
                if owned
                else classify(scraped, source, registry.venues[venue_id])
            )
            if ruling.certain and ruling.relevance == "other":
                continue
            first_seen, published_id = published_ids[scraped.uid]
            candidates.append(
                Candidate(priority, source, scraped, venue_id, ruling, first_seen, published_id)
            )
    for name, count in unresolved.most_common():
        log.info("unknown venue (%d events) %s", count, name)
    if withheld:
        log.info("left out %d listings on request", withheld)
    if classifier:
        uncertain = [c for c in candidates if not c.ruling.certain]
        overrule(classifier, store, registry, uncertain, lookup)

    listed = [c for c in candidates if c.ruling.relevance != "other"]
    deduped = _dedup(listed)
    _assign_ids(deduped)
    store.save_event_ids(
        [
            (c.source.id, c.scraped.uid, group.id)
            for group in deduped
            for c in (group, *group.merged)
            if c.published_id != group.id
        ]
    )
    events = sorted((_publish(c, registry) for c in deduped), key=lambda e: e.start)
    used = {source_id for e in events for source_id in e.sources}
    return Built(
        EventsFile(
            generated_at=now,
            venues=[v.public() for v in registry.venues.values() if not v.opted_out],
            events=events,
            regulars=[
                r for r in registry.regulars if not registry.withheld(r.venue, r.title, None)
            ],
            sources=[
                SourceCredit(id=s.id, **s.credit.model_dump())
                for s in registry.sources
                if s.id in used and s.credit
            ],
        ),
        StatusFile(generated_at=now, sources=statuses),
        ReviewFile(generated_at=now, acts=_review(candidates, registry)),
    )


def overrule(
    classifier: Classifier,
    store: Store,
    registry: Registry,
    candidates: list[Candidate],
    lookup: Classifier | None = None,
) -> None:
    """Replace uncertain rulings with the classifier's verdicts, asking only about new listings.

    Listings with one title at one venue (an early and a late show, a run of nights) are one
    question, asked with the fullest description among them, so they get one verdict. With
    `lookup`, a classifier that searches the web, the acts the first answers leave in doubt
    are asked about again, and those answers stand."""
    acts: dict[tuple[str, str], list[Candidate]] = {}
    for c in candidates:
        acts.setdefault((c.venue, c.scraped.title), []).append(c)
    questions: list[tuple[Question, list[Candidate]]] = []
    for i, ((venue_id, title), group) in enumerate(acts.items()):
        venue = registry.venues[venue_id]
        fullest = max(group, key=lambda c: len(c.scraped.text or ""))
        q = Question(
            id=str(i),
            title=title,
            venue=f"{venue.name}, {venue.town}",
            venue_profile=VENUE_PROFILES[venue.jazz_level],
            tags=fullest.scraped.categories,
            description=(fullest.scraped.text or "")[:DESCRIPTION_LIMIT] or None,
        )
        questions.append((q, group))
    verdicts = _verdicts(classifier, store, [q for q, _ in questions])
    looked_up: dict[str, Verdict] = {}
    if lookup:
        unsure = [q for q, _ in questions if q.id not in verdicts or doubtful(verdicts[q.id])]
        looked_up = _verdicts(lookup, store, unsure)
        verdicts |= looked_up
    # Missing a local gig is worse than listing a stray show, so "unknown" changes nothing and
    # dropping a listing the rules kept takes a confident verdict.
    for q, group in questions:
        verdict = verdicts.get(q.id)
        if verdict is None:
            continue
        searched = q.id in looked_up
        for c in group:
            c.verdict, c.searched = verdict, searched
        if verdict.relevance == "unknown":
            continue
        name = lookup.name if lookup and searched else classifier.name
        relevance = verdict.relevance
        logged: set[str] = set()  # one line per change, not per night the act is listed
        for c in group:
            ruled = c.ruling.relevance
            if relevance == "other" and ruled != "other" and verdict.confidence < DROP_CONFIDENCE:
                continue
            if ruled == "other" and relevance != "other" and verdict.confidence < ADD_CONFIDENCE:
                continue
            if ruled != relevance and ruled not in logged:
                logged.add(ruled)
                log.info(
                    "%s: %r at %s: %s -> %s (%.2f, %s)", name, q.title, c.venue,
                    ruled, relevance, verdict.confidence, verdict.reason,
                )  # fmt: skip
            c.ruling = Ruling(relevance, True)


def doubtful(verdict: Verdict) -> bool:
    """An answer worth a second look: "unknown", or less sure than REVIEW_BELOW."""
    return verdict.relevance == "unknown" or verdict.confidence < REVIEW_BELOW


def _verdicts(
    classifier: Classifier, store: Store, questions: list[Question]
) -> dict[str, Verdict]:
    """The classifier's answers by question id, from the cache or asked now."""
    keys = {q.id: q.cache_key(classifier.name, classifier.prompt) for q in questions}
    cached = store.verdicts(list(keys.values()))
    missing = [q for q in questions if keys[q.id] not in cached]
    if missing:
        log.info("asking %s about %d listings", classifier.name, len(missing))
        answers = classifier.classify(missing)
        fresh = {keys[q.id]: answers[q.id] for q in missing if q.id in answers}
        store.save_verdicts(fresh)
        cached |= fresh
    return {q.id: cached[keys[q.id]] for q in questions if keys[q.id] in cached}


def _review(candidates: list[Candidate], registry: Registry) -> list[ReviewAct]:
    """The acts the owner should look at: see REVIEW_BELOW. One per title at a venue."""
    acts: dict[tuple[str, str], list[Candidate]] = {}
    for c in candidates:
        if (v := c.verdict) and _for_review(c, v, registry.venues[c.venue].jazz_level):
            acts.setdefault((c.venue, c.scraped.title), []).append(c)
    review = []
    for (venue, title), group in acts.items():
        first = min(group, key=lambda c: c.scraped.start)
        verdict = first.verdict
        assert verdict
        relevance = first.ruling.relevance
        review.append(
            ReviewAct(
                venue=venue,
                venue_name=registry.venues[venue].name,
                title=title,
                nights=sorted({night_of(c.scraped) for c in group}),
                url=first.scraped.url,
                verdict=verdict.relevance,
                confidence=verdict.confidence,
                reason=verdict.reason,
                listed=None if relevance == "other" else relevance,
            )
        )
    return sorted(review, key=lambda a: a.nights[0])


def _for_review(c: Candidate, verdict: Verdict, jazz_level: JazzLevel) -> bool:
    """Whether the owner should look at a listing's act: its answer is doubtful (unknowns that
    weren't looked up count only where jazz is regular: elsewhere nearly all are other music),
    or a lookup left it off the calendar where jazz is regular, since a lookup can confidently
    mistake a local player for someone else of the same name."""
    regular = jazz_level == "regular"
    if verdict.relevance == "unknown":
        return c.searched or regular
    return verdict.confidence < REVIEW_BELOW or (
        c.searched and regular and c.ruling.relevance == "other"
    )


def remind_review(
    review: ReviewFile,
    store: Store,
    now: datetime,
    send: Callable[[str, str], bool] = notify.send,
) -> None:
    """Tell the owner how many acts await review, at most every REMIND_EVERY."""
    count = len(review.acts)
    last = store.reminded("review")
    if not count or (last and now - last < REMIND_EVERY):
        return
    acts = "act awaits" if count == 1 else "acts await"
    if send(f"Boston Jazz Calendar: {count} {acts} review", f"{site_url()}/admin"):
        store.mark_reminded("review", now)


def _dedup(candidates: list[Candidate]) -> list[Candidate]:
    """Merge listings of one event from several sources into the highest-priority one."""
    kept: dict[tuple[str, object], list[Candidate]] = {}
    for c in sorted(candidates, key=lambda c: c.priority):
        group = kept.setdefault((c.venue, night_of(c.scraped)), [])
        match = next((k for k in group if _same_event(k, c)), None)
        if match:
            match.merged.append(c)
        else:
            group.append(c)
    return [c for group in kept.values() for c in group]


def _same_event(a: Candidate, b: Candidate) -> bool:
    """Whether two listings at one venue on one night are one show. Sources' clocks differ, so
    any two may start a little apart; one source listing a show twice gives both the same
    start, where its early and late sets don't."""
    window = timedelta(0) if b.source.id in a.sources else SAME_EVENT_WINDOW
    return abs(a.scraped.start - b.scraped.start) <= window and same_title(
        a.scraped.title, b.scraped.title
    )


def same_title(a: str, b: str) -> bool:
    """Whether two titles name one show, as listings on the same night may word it."""
    return fuzz.token_set_ratio(_norm(a), _norm(b)) >= SAME_TITLE_SCORE


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", title.lower())


def _assign_ids(events: list[Candidate]) -> None:
    """Give each event an id that holds as sources start and stop listing it, since calendar
    apps take a new id for a new event. Each listing remembers the id it was last published
    under; an event takes the one its longest-standing listing has, or if none has one, an
    id derived from its leading listing. Should a merged event split up, the part with the
    oldest listing keeps the id and the others get new ones."""
    taken: set[str] = set()

    def age(event: Candidate) -> tuple[str, int, str]:
        oldest = min(c.first_seen for c in (event, *event.merged))
        return oldest, event.priority, event.scraped.uid

    for event in sorted(events, key=age):
        listings = sorted((event, *event.merged), key=lambda c: c.first_seen)
        published = (c.published_id for c in listings if c.published_id)
        key = f"{event.source.id}|{event.scraped.uid}"
        derived = (_hash(key if n == 0 else f"{key}|{n}") for n in itertools.count())
        event.id = next(i for i in itertools.chain(published, derived) if i not in taken)
        taken.add(event.id)


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def _presenter(c: Candidate, venue: VenueConfig) -> str | None:
    """Who presents the show, by any of its listings; never just the venue again."""
    for m in (c, *c.merged):
        credit = m.source.credit if m.source.presents else None
        name = m.scraped.presenter or (credit.name if credit else None)
        if name and name.casefold() != venue.name.casefold():
            return name
    return None


def _publish(c: Candidate, registry: Registry) -> Event:
    s = c.scraped
    others = [m.scraped for m in c.merged]

    def first(attr: str) -> str | None:
        return next((v for e in (s, *others) if (v := getattr(e, attr))), None)

    venue = registry.venues[c.venue]
    return Event(
        id=c.id,
        title=s.title,
        start=s.start,
        end=s.end,
        all_day=s.all_day,
        venue=c.venue,
        url=first("url") or venue.url or c.source.url,
        ticket_url=first("ticket_url"),
        price=first("price"),
        artists=s.artists or next((e.artists for e in others if e.artists), []),
        # A jazz-only source listing the same show outranks a mixed one's guess.
        relevance="jazz"
        if "jazz" in (c.ruling.relevance, *(m.ruling.relevance for m in c.merged))
        else "adjacent",
        tags=list(dict.fromkeys(t for e in (s, *others) for t in tags(e))),
        presenter=_presenter(c, venue),
        cancelled=s.cancelled,
        sources=c.sources,
    )
