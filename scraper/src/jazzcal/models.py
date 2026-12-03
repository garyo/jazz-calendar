"""Data models: the venue and source registries, scraped events, and the published feed.

`EventsFile` is the contract with the site; `jazzcal schema` writes its JSON Schema to
schema/events.schema.json. Change it compatibly, or bump `FEED_VERSION`.
"""

import logging
import re
from datetime import date
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainValidator,
    model_validator,
)

log = logging.getLogger(__name__)

FEED_VERSION = 1

JazzLevel = Literal["dedicated", "regular", "occasional"]
"""How much of a venue's calendar is jazz."""

Listed = Literal["jazz", "adjacent"]
"""Jazz, or jazz-adjacent: soul, funk, latin, blues, swing..."""

Relevance = Literal["jazz", "adjacent", "other"]

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class Venue(Model):
    id: str = Field(description="Stable slug, e.g. 'lilypad'")
    name: str
    address: str | None = None
    town: str = Field(description="Municipality, e.g. 'Cambridge'")
    neighborhood: str | None = Field(None, description="e.g. 'Inman Square', 'South End'")
    url: str | None = Field(None, description="Venue home page")
    jazz_level: JazzLevel
    lat: float | None = None
    lng: float | None = None


class Credit(Model):
    """How the site credits a source, with its listings and in the list of sources."""

    name: str = Field(min_length=1, description="For people, e.g. 'MIT Events Calendar'")
    url: str = Field(
        pattern=r"^https://\S+$", description="A public page for people, never an API or feed"
    )
    via: bool = Field(
        False,
        description="A third party to the venue, such as a ticket seller; listings say 'via' it",
    )


def _compile(pattern: object) -> re.Pattern[str]:
    if isinstance(pattern, re.Pattern):
        return pattern
    if not isinstance(pattern, str):
        raise ValueError(f"expected a regular expression, not {pattern!r}")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ValueError(f"bad regular expression {pattern!r}: {e}") from e


Regex = Annotated[re.Pattern[str], PlainValidator(_compile)]
"""A regular expression, written as a string and matched ignoring case."""


class TitleReplace(Model):
    pattern: Regex
    with_: str = Field(alias="with", description=r"The replacement; \1 for the first group")


class Source(Model):
    """One place we harvest events from, handled by a named adapter.

    Besides the adapter's own `options`, these settings apply to any source: `relevance` and
    the patterns and fallbacks that steer classification (see classify.py), and the rewrites
    applied to every title it lists.
    """

    id: str
    adapter: str = Field(description="Adapter name, see jazzcal.adapters")
    fallback: str | None = Field(
        None,
        description="An adapter taking no options (llmtext) tried on the same page when the "
        "source's own finds nothing",
    )
    url: str
    venue: str | None = Field(None, description="Venue id for single-venue sources")
    credit: Credit | None = Field(None, description="Required for enabled sources")
    presents: bool = Field(
        False,
        description="A presenter booking shows at others' venues: its listings credit it as "
        "their presenter, by its credit's name",
    )
    enabled: bool = True
    exact: bool = Field(
        False,
        description="Lists exactly what's current, like our own API: listing nothing is real "
        "and a listing it drops is gone at once, with no allowance for a flaky page",
    )
    relevance: Relevance | None = Field(
        None, description="Relevance of every event from this source; None means classify each"
    )
    include: Regex | None = Field(
        None, description="Keep only listings whose title or categories match"
    )
    exclude: Regex | None = Field(None, description="Drop listings whose title or categories match")
    trust_text: bool = Field(False, description="A description mentioning jazz counts anywhere")
    trust_categories: bool = Field(
        True,
        description="A jazz genre in the categories settles a listing; false when the source's "
        "tags are often wrong, so the classifier's model checks them",
    )
    unknown: Relevance = Field("other", description="The ruling when nothing else settles one")
    title_strip: Regex | None = Field(None, description="Removed from every title")
    title_replace: list[TitleReplace] = Field(
        default_factory=list, description="Substitutions on every title, after title_strip"
    )
    options: dict[str, Any] = Field(
        default_factory=dict, description="The adapter's own options, checked against its model"
    )
    notes: str | None = None

    def retitle(self, title: str) -> str:
        """The title after title_strip and title_replace, with whitespace collapsed."""
        if self.title_strip:
            title = self.title_strip.sub("", title)
        for r in self.title_replace:
            title = r.pattern.sub(r.with_, title)
        return re.sub(r"\s+", " ", title).strip()


def _is_web_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


_dropped_schemes: set[str] = set()


def _web_url_or_none(url: str | None) -> str | None:
    """The URL if it's http(s); anything else (javascript:, mailto:...) becomes None, logged
    once per scheme, so one odd link doesn't sink a whole source."""
    if url is None or _is_web_url(url):
        return url
    scheme = urlsplit(url).scheme.lower()
    if scheme not in _dropped_schemes:
        _dropped_schemes.add(scheme)
        log.warning(
            "dropping non-http(s) link %.80r (further %r links dropped quietly)", url, scheme
        )
    return None


def _web_url(url: str) -> str:
    if not _is_web_url(url):
        raise ValueError(f"not an http(s) URL: {url!r}")
    return url


WebUrl = Annotated[str, AfterValidator(_web_url)]
OptionalWebUrl = Annotated[str | None, AfterValidator(_web_url_or_none)]


class ScrapedEvent(Model):
    """An event as one adapter found it, before venue resolution, classification and dedup."""

    uid: str = Field(description="Identifier unique within the source")
    title: str
    start: AwareDatetime
    end: AwareDatetime | None = None
    all_day: bool = False
    venue: str | None = Field(None, description="Venue id, when the adapter knows it")
    venue_name: str | None = Field(None, description="Venue as the source gives it")
    url: OptionalWebUrl = Field(None, description="Event page at the source")
    ticket_url: OptionalWebUrl = None
    price: str | None = None
    artists: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list, description="Source's own tags")
    text: str | None = Field(None, description="Description, used only for classification")
    cancelled: bool = False
    presenter: str | None = Field(None, description="Who presents it, such as a concert series")
    relevance: Listed | None = Field(
        None, description="A ruling the source makes per event, e.g. an editor's review"
    )

    @model_validator(mode="after")
    def _drop_meaningless_end(self) -> Self:
        """An end at or before the start, or on an all-day listing, is dropped."""
        if self.end is not None and (self.all_day or self.end <= self.start):
            self.end = None
        return self


class Event(Model):
    """A published event."""

    id: str
    title: str
    start: AwareDatetime = Field(description="ISO 8601 with UTC offset, Boston local time")
    end: AwareDatetime | None = None
    all_day: bool = Field(False, description="True when no start time is known")
    venue: str = Field(description="Venue id; see EventsFile.venues")
    url: WebUrl = Field(description="Where to read about the event: the venue's or source's page")
    ticket_url: OptionalWebUrl = None
    price: str | None = Field(None, description="Free text, e.g. '$20', 'Free', '$15-25'")
    artists: list[str] = Field(default_factory=list)
    relevance: Listed
    tags: list[str] = Field(default_factory=list, description="e.g. 'jam', 'brunch', 'big band'")
    presenter: str | None = Field(
        None, description="Who presents it, when not the venue, e.g. 'Global Arts Live'"
    )
    cancelled: bool = False
    sources: list[str] = Field(description="Ids of the sources that list this event")


class Regular(Model):
    """A standing weekly series with no dated listings: shown apart from the calendar, since a
    standing schedule doesn't promise any particular night."""

    venue: str = Field(description="Venue id")
    title: str
    when: str = Field(description="The schedule as the venue states it, for people")
    days: list[Weekday] = Field(min_length=1, description="The weekdays it runs")
    nth: list[Literal[1, 2, 3, 4, 5, -1]] = Field(
        default_factory=list,
        description="Which of those weekdays in a month it runs (-1 for the last); "
        "empty for every week",
    )
    relevance: Listed
    url: str = Field(description="Where the venue or organizer publishes the schedule")
    checked: date = Field(description="When we last confirmed the schedule there")


class SourceCredit(Credit):
    """A source of the published listings, credited."""

    id: str = Field(description="Source id, as in Event.sources")


class EventsFile(Model):
    """The published feed, served as /data/events.json."""

    version: int = FEED_VERSION
    generated_at: AwareDatetime
    venues: list[Venue]
    events: list[Event] = Field(description="Sorted by start")
    regulars: list[Regular] = Field(default_factory=list)
    sources: list[SourceCredit] = Field(
        default_factory=list,
        description="Every source some event lists, in priority order",
    )


def feed_schema() -> dict[str, Any]:
    """The JSON Schema of the published feed, as schema/events.schema.json holds it."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **EventsFile.model_json_schema(mode="serialization"),
    }


class SourceStatus(Model):
    id: str
    ok: bool
    events: int
    last_success: AwareDatetime | None
    error: str | None = None


class StatusFile(Model):
    """Scraper health, served as /data/status.json."""

    generated_at: AwareDatetime
    sources: list[SourceStatus]


class ReviewAct(Model):
    """An act at a venue the classifier was unsure of. The owner's call on it, made on the site's
    review page, comes back through /api/registry as a ruling."""

    venue: str = Field(description="Venue id")
    venue_name: str
    title: str
    nights: list[date] = Field(description="The upcoming nights it's listed under")
    url: str | None
    verdict: Relevance | Literal["unknown"] = Field(description="The classifier's answer")
    confidence: float
    reason: str
    listed: Listed | None = Field(description="How the feed lists it now; null when left out")


class ReviewFile(Model):
    """The acts awaiting the owner's review, uploaded as review.json and shown only on the
    site's review page."""

    generated_at: AwareDatetime
    acts: list[ReviewAct]
