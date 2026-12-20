import ipaddress
import json
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from jazzcal import eventbrite, mail
from jazzcal import http as http_module
from jazzcal.adapters import eventbrite as organizer
from jazzcal.config import Registry, VenueConfig
from jazzcal.http import Http
from jazzcal.mail import MailListing
from jazzcal.models import Source
from jazzcal.store import Store

ID = "123456789012"
PAGE = f"https://www.eventbrite.com/e/the-fictional-quartet-tickets-{ID}"
EVENT: dict[str, Any] = {
    "id": ID,
    "name": {"text": "The Fictional Quartet", "html": "The Fictional Quartet"},
    "description": {"text": "Never read: venue copy."},
    "url": PAGE,
    "start": {"timezone": "America/New_York", "local": "2027-01-01T15:00:00"},
    "end": {"timezone": "America/New_York", "local": "2027-01-01T17:30:00"},
    "status": "live",
    "online_event": False,
    "is_free": False,
    "venue": {
        "name": "The Example Room",
        "address": {"localized_address_display": "1 Example St, Somerville, MA 02143"},
    },
    "ticket_availability": {
        "minimum_ticket_price": {
            "currency": "USD",
            "value": 1000,
            "major_value": "10.00",
            "display": "10.00 USD",
        },
        "maximum_ticket_price": {
            "currency": "USD",
            "value": 1500,
            "major_value": "15.00",
            "display": "15.00 USD",
        },
    },
}


class Clock:
    """Stands in for the time module, so spaced requests don't wait."""

    now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Http, dict[str, Any]]:
    """An Http answering for Eventbrite's API from `events`: an event by its id, and an
    organizer's pages by their path (organizers/<id>/events); the token's set."""
    monkeypatch.setattr(http_module, "time", Clock())
    monkeypatch.setattr(
        http_module, "resolve", lambda host: [ipaddress.ip_address("93.184.215.14")]
    )
    monkeypatch.setenv("EVENTBRITE_TOKEN", "token")
    events: dict[str, Any] = {}

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        assert request.headers["authorization"] == "Bearer token"
        key = path.removeprefix("/v3/").removeprefix("events/").strip("/")
        if key not in events:
            return httpx.Response(404)
        found = events[key]
        if isinstance(found, list):  # pages: the next one when asked to continue
            found = found["continuation" in request.url.params]
        return httpx.Response(200, json=found)

    http = Http(tmp_path, max_age=timedelta(hours=1), transport=httpx.MockTransport(answer))
    return http, events


def test_event_ids_through_redirects_and_query_strings() -> None:
    facebook = "https://l.facebook.com/l.php?u=" + quote(PAGE + "?aff=fb", safe="")
    text = f"See {facebook}&h=AT0x and {PAGE}?aff=ebdsoporgprofile or eventbrite.co.uk/e/987654321"
    assert eventbrite.event_ids(text) == [ID, "987654321"]
    assert eventbrite.event_ids("https://www.eventbrite.com/o/example-33131380511") == []


def test_describe_gives_facts_and_never_the_description() -> None:
    assert eventbrite.describe(EVENT) == (
        f"Eventbrite's listing of {PAGE}\n"
        "The Fictional Quartet\n"
        "Friday, January 1, 2027, 3:00 PM to 5:30 PM\n"
        "The Example Room, 1 Example St, Somerville, MA 02143\n"
        "Tickets: $10 to $15"
    )
    free = EVENT | {"is_free": True, "end": None, "venue": None}
    assert eventbrite.describe(free).splitlines()[2:] == [
        "Friday, January 1, 2027, 3:00 PM",
        "Tickets: Free",
    ]


def test_linked_reads_live_events_and_says_why_others_are_left(
    api: tuple[Http, dict[str, Any]],
) -> None:
    http, events = api
    events[ID] = EVENT
    events["222222222"] = EVENT | {"status": "canceled"}
    text, problems = eventbrite.linked(http, [ID, "222222222", "333333333"])
    assert text == eventbrite.describe(EVENT)
    assert problems[0] == "Eventbrite event 222222222: canceled"
    assert problems[1].startswith("Eventbrite event 333333333: ")


def test_linked_needs_the_token(
    api: tuple[Http, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    http, events = api
    events[ID] = EVENT
    monkeypatch.delenv("EVENTBRITE_TOKEN")
    assert eventbrite.linked(http, [ID]) == (
        "",
        [f"Eventbrite event {ID}: EVENTBRITE_TOKEN isn't set"],
    )


def test_mail_with_only_a_link_queues_the_event(
    api: tuple[Http, dict[str, Any]], tmp_path: Path
) -> None:
    http, events = api
    events[ID] = EVENT
    message = EmailMessage()
    message["From"] = "owner@example.net"
    message["Subject"] = "Jam"
    message.set_content("https://l.facebook.com/l.php?u=" + quote(PAGE + "?aff=fb", safe=""))
    shown: list[str] = []

    def model(text: str, today: date, hints: str | None) -> list[MailListing]:
        shown.append(text)
        return [
            MailListing(
                title="The Fictional Quartet",
                date="2027-01-01",
                start_time="15:00",
                end_time="17:30",
                date_text="Friday, January 1, 2027",
                time_text="3:00 PM to 5:30 PM",
                venue="The Example Annex",  # by its address
                address="1 Example Street, Somerville, MA 02143",
                price="$10.00",
                url=PAGE,
                relevance="jazz",
                reason="a jazz quartet",
            )
        ]

    room = VenueConfig(
        id="example-room", name="The Example Room", address="1 Example St", town="Somerville",
        url="https://example.com/room", jazz_level="regular",
    )  # fmt: skip
    reader = mail.Reader(
        Registry({room.id: room}, []), [], Store(tmp_path / "db"), [], extract=model,
        today=date(2026, 12, 20), http=http,
    )  # fmt: skip
    outcome, _ = reader.examine(mail.read(bytes(message)), "owner@example.net")
    assert outcome is not None
    [text] = shown
    assert eventbrite.describe(EVENT) in text
    assert outcome.text == text
    assert outcome.log[:2] == ["The model listed 1 show.", "Eventbrite events linked: 1, read 1"]
    [gig] = outcome.gigs
    assert (gig["venue"], gig["url"], gig["end_time"]) == ("example-room", PAGE, "17:30")


FIXTURE = Path(__file__).parent / "fixtures" / "eventbrite-organizer.json"
SOURCE = Source(id="example", adapter="eventbrite", url="https://www.eventbrite.com/o/12345678901")


def test_organizer_events_are_listed_ones_with_their_tags() -> None:
    quartet, family = organizer.parse(json.loads(FIXTURE.read_text()))
    assert (quartet.uid, quartet.title, quartet.venue_name) == (
        "100000000001",
        "The Fictional Quartet",
        "The Example Room",
    )
    assert (f"{quartet.start:%Y-%m-%d %H:%M}", f"{quartet.end:%H:%M}") == (
        "2027-04-02 19:30",
        "21:00",
    )
    assert quartet.categories == ["Music", "Jazz"]
    assert quartet.price == "Free to $44.52"
    assert quartet.text == "Four imaginary players play standards."
    assert str(quartet.url).endswith("-tickets-100000000001")
    # No end given; free. The unlisted and online-only events are left out.
    assert (family.end, family.price, family.categories) == (None, "Free", ["Music", "Other"])


def test_organizer_reads_every_page(api: tuple[Http, dict[str, Any]]) -> None:
    http, events = api
    page = json.loads(FIXTURE.read_text())
    events["organizers/12345678901/events"] = [
        page | {"pagination": {"has_more_items": True, "continuation": "next"}},
        page,
    ]
    found = organizer.scrape(SOURCE, http, organizer.EventbriteOptions(organizer="12345678901"))
    assert len(found) == 4
