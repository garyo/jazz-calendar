"""Paths and the venue/source registries in data/."""

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import Field, TypeAdapter, ValidationError

from jazzcal.models import Event, Regular, Relevance, ScrapedEvent, Source, Venue
from jazzcal.site_registry import Hidden, SiteRegistry, act_key

log = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")

NIGHT_CUTOFF = timedelta(hours=4)
"""A show starting before 4 am local time belongs to the previous night's lineup."""

ROOT = Path(os.environ.get("JAZZCAL_ROOT", Path(__file__).resolve().parents[3]))
DATA_DIR = ROOT / "data"
VAR_DIR = Path(os.environ.get("JAZZCAL_VAR", ROOT / "scraper" / "var"))


def night_at(moment: datetime) -> date:
    """The night a moment falls in: its local date, or the day before until NIGHT_CUTOFF."""
    # Aware datetime arithmetic is on the wall clock, so DST changes don't shift the cutoff.
    return (moment.astimezone(TZ) - NIGHT_CUTOFF).date()


def night_of(event: ScrapedEvent | Event) -> date:
    """The night a show belongs to: see night_at. All-day listings keep their date."""
    return event.start.astimezone(TZ).date() if event.all_day else night_at(event.start)


class VenueConfig(Venue):
    aliases: list[str] = Field(
        default_factory=list, description="Other names sources use for this venue"
    )
    opted_out: date | None = Field(
        None,
        description="When the venue asked not to be listed. Its listings are dropped from every "
        "source and it leaves the feed, but it stays here so they're still recognized",
    )

    def public(self) -> Venue:
        return Venue.model_validate(self.model_dump(exclude={"aliases", "opted_out"}))


def normalize_name(name: str) -> str:
    name = name.lower().replace("&", " and ")
    name = re.sub(r"[^a-z0-9]+", " ", name)
    return re.sub(r"^the ", "", name.strip())


STREET_ABBREVIATIONS = {"massachusetts": "mass", "commonwealth": "comm", "saint": "st"}


def address_key(address: str) -> str | None:
    """House number, first word of the street, and town: '265 Mass Ave, Cambridge, MA' ->
    '265 mass cambridge'. None when the text doesn't start with a street address."""
    m = re.match(
        r"\s*(?:one|(\d+)[a-z]?(?:-\d+)?)\s+([a-z]+)\b[^,]*,\s*([a-z .]+?)(?:,|$)", address.lower()
    )
    if not m:
        return None
    number = m.group(1) or "1"
    street = STREET_ABBREVIATIONS.get(m.group(2), m.group(2))
    return f"{number} {street} {m.group(3).strip()}"


@dataclass
class Registry:
    venues: dict[str, VenueConfig]
    sources: list[Source]
    regulars: list[Regular] = field(default_factory=list)
    hidden: list[Hidden] = field(default_factory=list)
    rulings: dict[tuple[str, str], Relevance] = field(default_factory=dict)
    """The owner's calls on acts, by act_key."""

    @classmethod
    def load(cls, data_dir: Path = DATA_DIR, added: SiteRegistry | None = None) -> "Registry":
        """The registries in `data_dir`, plus the venues and regulars `added` on the site."""
        venues = TypeAdapter(list[VenueConfig]).validate_python(
            _load_yaml(data_dir / "venues.yaml")
        )
        sources = [_source(item) for item in _load_yaml(data_dir / "sources.yaml")]
        regulars = TypeAdapter(list[Regular]).validate_python(
            _load_yaml(data_dir / "regulars.yaml")
        )
        for ids, kind in (([v.id for v in venues], "venue"), ([s.id for s in sources], "source")):
            if dupes := {i for i in ids if ids.count(i) > 1}:
                raise ValueError(f"duplicate {kind} ids: {sorted(dupes)}")
        registry = cls({v.id: v for v in venues}, sources, regulars)
        for r in regulars:
            if r.venue not in registry.venues:
                raise ValueError(f"regular {r.title!r} refers to unknown venue {r.venue!r}")
        if added:
            registry._add(added)
        for s in sources:
            if s.enabled and not s.credit:
                raise ValueError(f"source {s.id!r} needs a credit: a name and an https url")
            if s.venue and s.venue not in registry.venues:
                raise ValueError(f"source {s.id!r} refers to unknown venue {s.venue!r}")
        return registry

    def _add(self, added: SiteRegistry) -> None:
        opted_out = self._opted_out_keys()
        for v in added.venues:
            if v.id in self.venues:
                log.warning("venue %s is in venues.yaml and on the site; using venues.yaml", v.id)
            elif opted_out & _venue_keys(v):
                # Added again under another id: its listings go unresolved, so they're dropped.
                log.warning("skipping site venue %s: it matches a venue that opted out", v.id)
            else:
                self.venues[v.id] = VenueConfig.model_validate(v.model_dump())
        for r in added.regulars:
            if r.venue in self.venues:
                self.regulars.append(r)
            else:
                log.warning("skipping regular %r: unknown venue %r", r.title, r.venue)
        self.hidden.extend(added.hidden)
        self.rulings |= {act_key(r.venue, r.title): r.relevance for r in added.rulings}

    def _opted_out_keys(self) -> set[str]:
        return {key for v in self.venues.values() if v.opted_out for key in _venue_keys(v)}

    def withheld(self, venue: str, title: str, night: date | None) -> bool:
        """Whether a listing is left out on request: its venue opted out, or it's hidden on the
        site's review page. A weekly regular has no `night`."""
        return bool(self.venues[venue].opted_out) or any(
            h.matches(venue, title, night) for h in self.hidden
        )

    def ruled(self, venue: str, title: str) -> Relevance | None:
        """The owner's call on an act at a venue, if they've made one."""
        return self.rulings.get(act_key(venue, title))

    @cached_property
    def _by_name(self) -> dict[str, str]:
        index = {}
        for v in self.venues.values():
            for name in (v.name, *v.aliases):
                index[normalize_name(name)] = v.id
        return index

    @cached_property
    def _by_address(self) -> dict[str, str]:
        return {
            key: v.id
            for v in self.venues.values()
            if v.address and (key := address_key(f"{v.address}, {v.town}"))
        }

    def resolve_venue(self, name: str) -> str | None:
        """Venue id for a venue as a source gives it: by name, alias, or street address.

        Sources often append a room or address ("Jordan Hall at NEC, 30 Gainsborough St"), so a
        known name at the start of the given one also matches.
        """
        key = normalize_name(name)
        if key in self._by_name:
            return self._by_name[key]
        for known, venue_id in self._by_name.items():
            if key.startswith(known + " "):
                return venue_id
        address = address_key(name)
        return self._by_address.get(address) if address else None

    def venue_for(self, source: Source, scraped: ScrapedEvent) -> str | None:
        """The listed venue an event is at: its source's, its own, or the one its venue name
        resolves to. None when that isn't a venue in the registry."""
        venue = source.venue or scraped.venue or self.resolve_venue(scraped.venue_name or "")
        return venue if venue in self.venues else None

    def source(self, source_id: str) -> Source:
        for s in self.sources:
            if s.id == source_id:
                return s
        raise KeyError(f"no source {source_id!r}")


def _venue_keys(venue: VenueConfig | Venue) -> set[str]:
    """What identifies a venue: its normalized names and street address."""
    names = [venue.name, *getattr(venue, "aliases", [])]
    keys = {normalize_name(name) for name in names}
    if venue.address and (key := address_key(f"{venue.address}, {venue.town}")):
        keys.add(key)
    return keys


def _load_yaml(path: Path) -> list[object]:
    return yaml.safe_load(path.read_text()) or []


def _source(item: object) -> Source:
    """A source from sources.yaml, its settings and its adapter's options checked."""
    from jazzcal.adapters import check_options  # adapters import this module

    name = item.get("id") if isinstance(item, dict) else None
    try:
        source = Source.model_validate(item)
    except ValidationError as e:
        raise ValueError(f"source {name!r} in sources.yaml: {e}") from None
    check_options(source)
    return source
