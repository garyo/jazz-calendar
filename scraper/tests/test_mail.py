import json
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path

import httpx
import pytest

from jazzcal import mail
from jazzcal.config import TZ, Registry, VenueConfig
from jazzcal.mail import Mailer, MailListing
from jazzcal.models import Event
from jazzcal.store import Store

SITE = "https://site.example"
TODAY = date(2026, 12, 9)
OWNER = "owner@example.net"
NEWSLETTER = """\
COMING UP

The Fictional Quartet
FRI FEB 12 8PM  THE EXAMPLE ROOM
Straight-ahead jazz from four imaginary players
BUY TICKETS
https://click.example.org/c?sid=SUBSCRIBER123&l=1

An Invented Pianist
SUN FEB 14 3PM  SOMEWHERE NEW HALL
Schubert, alone
"""

ROOM = VenueConfig(
    id="example-room",
    name="The Example Room",
    town="Somerville",
    url="https://example.com/room",
    jazz_level="regular",
)
SERIES = Mailer(
    id="series",
    senders=["news@example.org"],
    name="The Example Series",
    presenter="The Example Series",
    url="https://example.org/",
    hints="One show per block.",
)
SECRET = Mailer(id="secret", senders=["@private.example"], name="A Private Room", private=True)


def message(
    text: str = NEWSLETTER, sender: str = "news@example.org", subject: str = "Feb"
) -> bytes:
    m = EmailMessage()
    m["From"] = f"Somebody <{sender}>"
    m["Subject"] = subject
    m.set_content(text)
    return bytes(m)


def listing(**kw: object) -> MailListing:
    fields: dict[str, object] = {
        "title": "The Fictional Quartet",
        "date": "2027-02-12",
        "start_time": "20:00",
        "date_text": "FRI FEB 12",
        "time_text": "8PM",
        "venue": "The Example Room",
        "relevance": "jazz",
        "reason": "a jazz quartet",
    }
    return MailListing.model_validate(fields | kw)


QUARTET = listing()
PIANIST = listing(
    title="An Invented Pianist",
    date="2027-02-14",
    start_time="15:00",
    date_text="SUN FEB 14",
    time_text="3PM",
    venue="Somewhere New Hall",
    relevance="other",
)


class Model:
    """Answers with the listings given, noting what it was shown."""

    def __init__(self, listings: list[MailListing]) -> None:
        self.listings = listings
        self.asked: list[tuple[str, str | None]] = []

    def __call__(self, text: str, today: date, hints: str | None) -> list[MailListing]:
        assert today == TODAY
        self.asked.append((text, hints))
        return self.listings


def reader(tmp_path: Path, extract: mail.Extract) -> mail.Reader:
    return mail.Reader(
        registry=Registry({ROOM.id: ROOM}, []),
        mailers=[SERIES, SECRET],
        store=Store(tmp_path / "jazzcal.db"),
        listed=[],
        forwarders={OWNER},
        extract=extract,
        today=TODAY,
    )


def test_read_drops_tracked_links_and_finds_forwarded_senders() -> None:
    forwarded = (
        "Thought you'd like this.\n\n---------- Forwarded message ---------\n"
        "From: The Example Series <News@Example.org>\n\n" + NEWSLETTER
    )
    m = mail.read(message(forwarded, sender=OWNER, subject="Fwd: Feb"))
    assert m.sender == OWNER
    assert m.subject == "Fwd: Feb"
    assert m.senders == {OWNER, "news@example.org"}
    assert "SUBSCRIBER123" not in m.text
    assert "FRI FEB 12 8PM" in m.text


def test_read_takes_html_when_there_is_no_plain_text() -> None:
    m = EmailMessage()
    m["From"] = "news@example.org"
    m.set_content("<p>The Fictional Quartet</p><script>x()</script>", subtype="html")
    text = mail.read(bytes(m)).text
    assert "The Fictional Quartet" in text
    assert "x()" not in text


def test_read_finds_the_sender_of_an_attached_message() -> None:
    outer = EmailMessage()
    outer["From"] = OWNER
    outer.set_content("See attached.")
    inner = EmailMessage()
    inner["From"] = "someone@private.example"
    inner.set_content("Gigs!")
    outer.add_attachment(inner)
    assert "someone@private.example" in mail.read(bytes(outer)).senders


def test_mailer_sends_from_its_addresses_and_domains() -> None:
    assert SERIES.sends("NEWS@example.org")
    assert not SERIES.sends("other@example.org")
    assert SECRET.sends("anyone@private.example")
    assert not SECRET.sends("anyone@notprivate.example.com")


def test_gigs_keeps_jazz_the_email_bears_out() -> None:
    m = mail.read(message(NEWSLETTER + "\nLast week: The Fictional Quartet, TUE DEC 1 8PM\n"))
    unsupported = listing(title="A Made-Up Band", date="2027-02-13", date_text="SAT FEB 13")
    past = listing(date="2026-12-01", date_text="TUE DEC 1")
    outcome = mail.gigs(
        [QUARTET, PIANIST, unsupported, past],
        m,
        sender="news@example.org",
        mailer=SERIES,
        registry=Registry({ROOM.id: ROOM}, []),
        listed=[],
        today=TODAY,
    )
    assert outcome.gigs == [
        {
            "title": "The Fictional Quartet",
            "date": "2027-02-12",
            "start_time": "20:00",
            "url": "https://example.org/",
            "presenter": "The Example Series",
            "repeats": "once",
            "submitter_name": "Mail from The Example Series",
            "submitter_email": "news@example.org",
            "notes": "From the email “Feb”. Looks jazz: a jazz quartet",
            "venue": "example-room",
        }
    ]
    # The other-music show and the one already past go unremarked.
    [why] = outcome.skipped
    assert why.startswith("A Made-Up Band (2027-02-13): title")


def test_gigs_at_unlisted_venues_and_without_a_mailer() -> None:
    text = NEWSLETTER + "\nhttps://example.net/pianist\n"
    m = mail.read(message(text, sender=OWNER))
    adjacent = PIANIST.model_copy(
        update={
            "relevance": "adjacent",
            "town": "Cambridge",
            "address": "1 Made-Up Way",
            "url": "https://example.net/pianist",
        }
    )
    outcome = mail.gigs(
        [adjacent, QUARTET.model_copy(update={"venue": None})],
        m,
        sender=OWNER,
        mailer=None,
        registry=Registry({ROOM.id: ROOM}, []),
        listed=[],
        today=TODAY,
    )
    [gig] = outcome.gigs
    assert gig["venue"] == "other"
    assert gig["venue_name"] == "Somewhere New Hall"
    assert gig["url"] == "https://example.net/pianist"
    assert gig["submitter_name"] == f"Mail from {OWNER}"
    assert "presenter" not in gig
    assert outcome.skipped == ["The Fictional Quartet (2027-02-12): no link to give it"]


def test_gigs_leaves_out_what_the_feed_lists() -> None:
    listed = Event(
        id="e1",
        title="Fictional Quartet",
        start=datetime(2027, 2, 12, 20, tzinfo=TZ),
        venue="example-room",
        url="https://example.com/room",
        relevance="jazz",
        sources=["example-room"],
    )
    outcome = mail.gigs(
        [QUARTET],
        mail.read(message()),
        sender="news@example.org",
        mailer=SERIES,
        registry=Registry({ROOM.id: ROOM}, []),
        listed=[listed],
        today=TODAY,
    )
    assert outcome.gigs == []
    assert outcome.skipped == ["The Fictional Quartet (2027-02-12): listed already"]


class Site:
    """The site's mail and submission APIs, as far as the reader uses them."""

    def __init__(self, inbox: dict[str, tuple[str, bytes]]) -> None:
        self.inbox = inbox
        self.fetched: list[str] = []
        self.reports: dict[str, dict[str, str]] = {}
        self.submitted: list[dict[str, object]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/submissions":
            assert request.headers["authorization"] == "Bearer submit"
            self.submitted.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "x"})
        assert request.headers["authorization"] == "Bearer publish"
        if path == "/api/mail":
            mail = [{"id": i, "sender": s, "subject": "Feb"} for i, (s, _) in self.inbox.items()]
            return httpx.Response(200, json={"mail": mail})
        id = path.removeprefix("/api/mail/")
        if request.method == "GET":
            self.fetched.append(id)
            return httpx.Response(200, content=self.inbox[id][1])
        self.reports[id] = json.loads(request.content)
        return httpx.Response(200, json={})


@pytest.fixture(autouse=True)
def tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JAZZCAL_SITE", SITE)
    monkeypatch.setenv("JAZZCAL_PUBLISH_TOKEN", "publish")
    monkeypatch.setenv("JAZZCAL_SUBMIT_TOKEN", "submit")


def test_process_queues_a_newsletters_gigs_once(tmp_path: Path) -> None:
    site = Site({"a": ("news@example.org", message())})
    model = Model([QUARTET, PIANIST])
    r = reader(tmp_path, model)
    r.process(httpx.MockTransport(site))
    assert [g["title"] for g in site.submitted] == ["The Fictional Quartet"]
    assert site.reports["a"] == {
        "status": "done",
        "note": "queued 1: The Fictional Quartet (2027-02-12)",
    }
    [(_, hints)] = model.asked
    assert hints == "One show per block."

    # Next month's email lists it again.
    site = Site({"b": ("news@example.org", message())})
    r.process(httpx.MockTransport(site))
    assert site.submitted == []
    assert site.reports["b"]["note"] == (
        "queued nothing. Left out The Fictional Quartet (2027-02-12): queued before"
    )


def test_process_reads_a_forward_as_from_its_original_sender(tmp_path: Path) -> None:
    forwarded = "---------- Forwarded message ---------\nFrom: news@example.org\n\n" + NEWSLETTER
    site = Site({"a": (OWNER, message(forwarded, sender=OWNER))})
    reader(tmp_path, Model([QUARTET])).process(httpx.MockTransport(site))
    [gig] = site.submitted
    assert gig["presenter"] == "The Example Series"
    assert gig["submitter_email"] == OWNER


def test_process_deletes_strangers_mail_unread(tmp_path: Path) -> None:
    site = Site({"a": ("stranger@example.com", message(sender="stranger@example.com"))})
    model = Model([QUARTET])
    reader(tmp_path, model).process(httpx.MockTransport(site))
    assert site.fetched == []
    assert site.reports["a"]["status"] == "ignored"
    assert model.asked == []


def test_process_never_shows_a_model_private_mail(tmp_path: Path) -> None:
    forwarded = "---------- Forwarded message ---------\nFrom: <info@private.example>\n\nGigs!"
    site = Site(
        {
            "direct": ("info@private.example", message(sender="info@private.example")),
            "forward": (OWNER, message(forwarded, sender=OWNER)),
        }
    )
    model = Model([QUARTET])
    reader(tmp_path, model).process(httpx.MockTransport(site))
    assert site.fetched == ["forward"]
    assert {i: rep["status"] for i, rep in site.reports.items()} == {
        "direct": "ignored",
        "forward": "ignored",
    }
    assert "A Private Room" in site.reports["forward"]["note"]
    assert model.asked == []


def test_process_records_a_failure_and_goes_on(tmp_path: Path) -> None:
    site = Site(
        {
            "bad": ("news@example.org", message()),
            "good": ("news@example.org", message()),
        }
    )
    calls = 0

    def extract(_text: str, _today: date, _hints: str | None) -> list[MailListing]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("model stopped with max_tokens")
        return [QUARTET]

    reader(tmp_path, extract).process(httpx.MockTransport(site))
    assert site.reports["bad"] == {
        "status": "failed",
        "note": "RuntimeError: model stopped with max_tokens",
    }
    assert site.reports["good"]["status"] == "done"


def test_load_mailers_checks_venues(tmp_path: Path) -> None:
    path = tmp_path / "mailers.yaml"
    path.write_text("- {id: x, senders: [a@example.org], name: X, venue: nowhere}\n")
    with pytest.raises(ValueError, match="unknown venue 'nowhere'"):
        mail.load_mailers(Registry({ROOM.id: ROOM}, []), path)


def test_the_real_mailers_load() -> None:
    mailers = mail.load_mailers(Registry.load())
    assert all(m.private or m.url or m.venue for m in mailers if not m.private)
