"""An Eventbrite organizer's public events, through Eventbrite's API.

A source reads one organizer: `organizer` is the number that ends its page's address,
eventbrite.com/o/<name>-<id>. Eventbrite's terms forbid scraping its pages, so this is the
sanctioned route; it needs EVENTBRITE_TOKEN (see jazzcal/eventbrite.py). The site links each
show to its Eventbrite page; a source's credit gives the organizer and its Eventbrite page.
Eventbrite's category and subcategory ("Music", "Jazz") are the source's tags, and the
event's summary is used only for classification.
"""

from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from pydantic import Field

from jazzcal import eventbrite
from jazzcal.adapters import Options, adapter, clean, to_local
from jazzcal.http import Http
from jazzcal.models import ScrapedEvent, Source

MAX_PAGES = 4
"""Pages of 50 events read per organizer."""


class EventbriteOptions(Options):
    organizer: str = Field(
        pattern=r"^\d+$",
        description="Organizer id: the number that ends eventbrite.com/o/<name>-<id>",
    )


@adapter("eventbrite", options=EventbriteOptions)
def scrape(source: Source, http: Http, options: EventbriteOptions) -> list[ScrapedEvent]:
    events: list[ScrapedEvent] = []
    params = {
        "status": "live",
        "order_by": "start_asc",
        "expand": f"{eventbrite.EXPAND},category,subcategory",
    }
    for _ in range(MAX_PAGES):
        data = eventbrite.get(http, f"/organizers/{options.organizer}/events/?{urlencode(params)}")
        events += parse(data)
        pages = data.get("pagination") or {}
        if not (pages.get("has_more_items") and pages.get("continuation")):
            break
        params["continuation"] = pages["continuation"]
    return events


def parse(data: dict[str, Any]) -> list[ScrapedEvent]:
    events = []
    for item in data.get("events", []):
        title = clean((item.get("name") or {}).get("text"))
        start = (item.get("start") or {}).get("utc")
        if not title or not start or eventbrite.unlisted(item):
            continue
        end = (item.get("end") or {}).get("utc")
        venue = item.get("venue") or {}
        events.append(
            ScrapedEvent(
                uid=item["id"],
                title=title,
                start=_local(start),
                end=_local(end) if end else None,
                venue_name=venue.get("name"),
                url=item.get("url"),
                price=eventbrite.price(item),
                categories=[
                    name
                    for kind in ("category", "subcategory")
                    if (name := (item.get(kind) or {}).get("name"))
                ],
                text=item.get("summary"),
            )
        )
    return events


def _local(utc: str) -> datetime:
    return to_local(datetime.fromisoformat(utc))[0]
