import io
from datetime import date, datetime
from pathlib import Path

from PIL import Image

from jazzcal import card
from jazzcal.config import TZ
from jazzcal.models import Event, EventsFile, Venue

NIGHT = date(2030, 5, 10)
CLUB = Venue(id="club", name="The Example Club", town="Cambridge", jazz_level="dedicated")


def event(title: str, day: int = 10, hour: int = 20, minute: int = 0, **kw: object) -> Event:
    start = datetime(2030, 5, day, hour, minute, tzinfo=TZ)
    fields = {"relevance": "jazz", "venue": "club", "url": "https://club.example/", **kw}
    return Event.model_validate(
        {"id": title, "title": title, "start": start, "sources": ["club"], **fields}
    )


def feed(*events: Event) -> EventsFile:
    return EventsFile(
        generated_at=datetime(2030, 5, 10, 5, 30, tzinfo=TZ), venues=[CLUB], events=list(events)
    )


def test_a_night_prefers_jazz_and_lists_by_time() -> None:
    night = card.night(
        feed(
            event("Late Jazz", hour=22),
            event("Early Folk", hour=18, relevance="adjacent"),
            event("Early Jazz", hour=19, minute=30),
            event("Called Off", hour=21, cancelled=True),
            event("After Midnight", day=11, hour=1),
            event("Next Night", day=11, hour=20),
        ),
        NIGHT,
        limit=3,
    )
    # Short of room, the jazz-adjacent show gives way; the set after midnight is tonight's.
    assert night.shows == [
        card.Show("7:30p", "Early Jazz", "The Example Club"),
        card.Show("10p", "Late Jazz", "The Example Club"),
        card.Show("1a", "After Midnight", "The Example Club"),
    ]
    assert night.total == 4
    roomy = card.night(feed(event("Folk", hour=18, relevance="adjacent"), event("Jazz")), NIGHT, 3)
    assert [s.title for s in roomy.shows] == ["Folk", "Jazz"]


def test_a_card_goes_on_to_later_nights_with_shows() -> None:
    listed = list(card.nights(feed(event("Tonight"), event("Days Later", day=13)), NIGHT))
    assert [(n.day, [s.title for s in n.shows]) for n in listed] == [
        (NIGHT, ["Tonight"]),
        (date(2030, 5, 13), ["Days Later"]),
    ]


def test_clean_drops_what_the_fonts_cannot_draw() -> None:
    assert card.clean("Café  Jazz 🎷 Night ★") == "Café Jazz Night"


def test_write_renders_tonight_and_tomorrow_and_drops_older_cards(tmp_path: Path) -> None:
    (tmp_path / "2030-05-01.png").write_bytes(b"old")
    shows = [event(f"Show {i}", hour=12 + i) for i in range(8)]
    paths = card.write(tmp_path, feed(*shows, event("Tomorrow", day=11)), NIGHT)
    assert [p.name for p in paths] == ["2030-05-10.png", "2030-05-11.png"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2030-05-10.png", "2030-05-11.png"]
    image = Image.open(io.BytesIO(paths[0].read_bytes()))
    assert (image.format, image.size) == ("PNG", (card.WIDTH, card.HEIGHT))
