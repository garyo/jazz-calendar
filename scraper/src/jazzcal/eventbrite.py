"""Eventbrite's API: the events mail links to, and (adapters/eventbrite.py) organizers' events.

Eventbrite's terms forbid scraping its pages, but its API serves any public event, and an
organizer's public events. A message often gives no more than a link (a Facebook event's
ticket link, say), so the facts the API gives on each linked event join the text the model
reads: title, date and time, venue and price, never the description. Needs EVENTBRITE_TOKEN,
a free personal token (Eventbrite's Account Settings, Developer Links, API Keys).
"""

import os
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote

from jazzcal.http import FetchError, Http

API = "https://www.eventbriteapi.com/v3"
EXPAND = "venue,ticket_availability"
LINK = re.compile(r"eventbrite\.[a-z.]{2,8}/e/(?:[\w%-]*?-)?(\d{9,})\b")
"""An event page's address: /e/<slug>-tickets-<id>, or /e/<id>."""
MAX_EVENTS = 10
"""Most events looked up for one message."""
MAX_AGE = timedelta(hours=1)
"""How long a linked event's details are reused before asking again."""


def get(http: Http, path: str, *, max_age: timedelta | None = None) -> dict[str, Any]:
    """An API reply, for a path such as "/events/123/?expand=venue"."""
    token = os.environ.get("EVENTBRITE_TOKEN")
    if not token:
        raise FetchError("EVENTBRITE_TOKEN isn't set")
    headers = {"Authorization": f"Bearer {token}"}
    return http.get(f"{API}{path}", max_age=max_age, headers=headers).json_dict()


def event_ids(text: str) -> list[str]:
    """The Eventbrite events the text links to, in order, through redirects that encode the
    link too (as Facebook's do)."""
    return list(dict.fromkeys(LINK.findall(unquote(text))))


def linked(http: Http, ids: list[str]) -> tuple[str, list[str]]:
    """The facts on each event, as text for the model to read, and why any were left out."""
    found, problems = [], []
    for id in ids[:MAX_EVENTS]:
        try:
            event = get(http, f"/events/{id}/?expand={EXPAND}", max_age=MAX_AGE)
        except FetchError as e:
            problems.append(f"Eventbrite event {id}: {e}")
            continue
        if why := unlisted(event):
            problems.append(f"Eventbrite event {id}: {why}")
            continue
        found.append(describe(event))
    return "\n\n".join(found), problems


def describe(event: dict[str, Any]) -> str:
    """An event's title, when, where and price, one to a line, under its link."""
    start = datetime.fromisoformat(event["start"]["local"])
    when = f"{start:%A, %B %-d, %Y}, {_clock(start)}"
    if end := event.get("end"):
        finish = datetime.fromisoformat(end["local"])
        if finish.date() == start.date() and finish > start:
            when += f" to {_clock(finish)}"
    venue = event.get("venue") or {}
    address = (venue.get("address") or {}).get("localized_address_display")
    cost = price(event)
    lines = [
        f"Eventbrite's listing of {event['url']}",
        event["name"]["text"],
        when,
        ", ".join(filter(None, [venue.get("name"), address])),
        f"Tickets: {cost}" if cost else None,
    ]
    return "\n".join(filter(None, lines))


def unlisted(event: dict[str, Any]) -> str | None:
    """Why an event isn't for the calendar: not on sale, hidden, or online only."""
    if event.get("status") not in ("live", "started"):
        return str(event.get("status"))
    if event.get("listed") is False:
        return "unlisted"
    if event.get("online_event"):
        return "online"
    return None


def price(event: dict[str, Any]) -> str | None:
    """ "Free", "$12.51", or a range such as "Free to $44.52"."""
    if event.get("is_free"):
        return "Free"
    tickets = event.get("ticket_availability") or {}
    low, high = (
        _money(tickets.get(end)) for end in ("minimum_ticket_price", "maximum_ticket_price")
    )
    if low and high and low != high:
        return f"{low} to {high}"
    return low or high


def _clock(t: datetime) -> str:
    return f"{t:%-I:%M %p}"


def _money(amount: dict[str, Any] | None) -> str | None:
    """ "Free", "$12.51" or "$20" for dollars; other currencies as Eventbrite shows them."""
    if not amount:
        return None
    if amount.get("value") == 0:
        return "Free"
    if amount.get("currency") == "USD" and (dollars := amount.get("major_value")):
        return f"${dollars.removesuffix('.00')}"
    return amount.get("display")
