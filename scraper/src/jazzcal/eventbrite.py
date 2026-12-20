"""Eventbrite events that mail links to, read through Eventbrite's API.

Eventbrite's terms forbid scraping its pages, but its API serves any public event by id. A
message often gives no more than a link (a Facebook event's ticket link, say), so the facts
the API gives on each linked event join the text the model reads: title, date and time, venue
and price, never the description. Needs EVENTBRITE_TOKEN, a free personal token (Eventbrite's
Account Settings, Developer Links, API Keys).
"""

import os
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote

from jazzcal.http import FetchError, Http

API = "https://www.eventbriteapi.com/v3/events/{}/?expand=venue,ticket_availability"
LINK = re.compile(r"eventbrite\.[a-z.]{2,8}/e/(?:[\w%-]*?-)?(\d{9,})\b")
"""An event page's address: /e/<slug>-tickets-<id>, or /e/<id>."""
MAX_EVENTS = 10
"""Most events looked up for one message."""
MAX_AGE = timedelta(hours=1)
"""How long an event's details are reused before asking again."""


def event_ids(text: str) -> list[str]:
    """The Eventbrite events the text links to, in order, through redirects that encode the
    link too (as Facebook's do)."""
    return list(dict.fromkeys(LINK.findall(unquote(text))))


def linked(http: Http, ids: list[str]) -> tuple[str, list[str]]:
    """The facts on each event, as text for the model to read, and why any were left out."""
    token = os.environ.get("EVENTBRITE_TOKEN")
    if not token:
        return "", [f"Eventbrite event {id}: EVENTBRITE_TOKEN isn't set" for id in ids]
    found, problems = [], []
    for id in ids[:MAX_EVENTS]:
        try:
            reply = http.get(
                API.format(id), max_age=MAX_AGE, headers={"Authorization": f"Bearer {token}"}
            )
            event = reply.json_dict()
        except FetchError as e:
            problems.append(f"Eventbrite event {id}: {e}")
            continue
        if why := _unlisted(event):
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
    lines = [
        f"Eventbrite's listing of {event['url']}",
        event["name"]["text"],
        when,
        ", ".join(filter(None, [venue.get("name"), address])),
        _price(event),
    ]
    return "\n".join(filter(None, lines))


def _unlisted(event: dict[str, Any]) -> str | None:
    if event.get("status") not in ("live", "started"):
        return str(event.get("status"))
    if event.get("online_event"):
        return "online"
    return None


def _clock(t: datetime) -> str:
    return f"{t:%-I:%M %p}"


def _price(event: dict[str, Any]) -> str | None:
    if event.get("is_free"):
        return "Free"
    tickets = event.get("ticket_availability") or {}
    low, high = (
        _money(tickets.get(end)) for end in ("minimum_ticket_price", "maximum_ticket_price")
    )
    if low and high and low != high:
        return f"Tickets {low} to {high}"
    return f"Tickets {low}" if low else None


def _money(price: dict[str, Any] | None) -> str | None:
    """'$12.51' for dollars; other currencies as Eventbrite shows them ('12.51 EUR')."""
    if not price:
        return None
    if price.get("currency") == "USD" and price.get("major_value"):
        return f"${price['major_value']}"
    return price.get("display")
