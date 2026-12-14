"""Link-preview cards: a night's shows on a 1200x630 image, so a link to the calendar shared
on social media shows what's on. The site serves them as /og/<night>.png and points the home
page's og:image at the one for the night a link asks for (its ?day=), or tonight's.

Each build writes cards for tonight and tomorrow night; tomorrow's stands in after midnight,
until the next daily run. The list is cut off at the bottom, faded out, to invite a click. The
look is the site's static card, site/art/og-image.html, in its Liner Notes colors and fonts.
"""

import io
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from jazzcal.config import ROOT, TZ, night_of
from jazzcal.models import Event, EventsFile

WIDTH, HEIGHT = 1200, 630
MARGIN = 72

BG = "#fbf7ef"
SURFACE = "#f2eadb"
INK = "#241d17"
MUTED = "#655a4d"
RULE = "#e3d9c7"
ACCENT = "#7c2231"

FONTS = Path(__file__).parent / "fonts"
ICON = ROOT / "site" / "public" / "apple-touch-icon.png"
ICON_SIZE = 96
ICON_RADIUS = 21
"""The favicon's corner radius (14 of 64), at ICON_SIZE."""

LIST_TOP = 194
ROW_HEIGHT = 64
HEADING_HEIGHT = 54
BASELINE = 42
"""From a row's top to its text's baseline."""
TIME_WIDTH = 124
VENUE_GAP = 18
FOOTER_HEIGHT = 72
FOOTER_TOP = HEIGHT - FOOTER_HEIGHT
FADE = 110
"""Pixels above the footer over which the list fades out."""
MIN_TITLE_SHARE = 0.55
"""Of a row's width, the least a long title keeps before its venue is shortened too."""
LOOKAHEAD = 7
"""Nights after the card's to look through for shows to fill it."""


@cache
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS / f"{name}.ttf", size)


def serif(size: int) -> ImageFont.FreeTypeFont:
    return font("SourceSerif4-Semibold", size)


def sans(size: int, *, medium: bool = False) -> ImageFont.FreeTypeFont:
    return font("IBMPlexSans-Medium" if medium else "IBMPlexSans-Regular", size)


def mono(size: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexMono-Medium", size)


@dataclass(frozen=True)
class Show:
    time: str
    title: str
    venue: str


@dataclass(frozen=True)
class Night:
    day: date
    shows: list[Show]
    total: int


def clean(text: str) -> str:
    """The text without what the fonts can't draw (emoji, symbols, CJK), spaces collapsed."""
    kept = (
        c
        for c in unicodedata.normalize("NFC", text)
        if ord(c) < 0x2500 and unicodedata.category(c) not in {"So", "Sk", "Cc", "Cf", "Co"}
    )
    return " ".join("".join(kept).split())


def clock(event: Event) -> str:
    """The site's short clock, such as "7p" or "7:30p"; "all day" without a time."""
    if event.all_day:
        return "all day"
    local = event.start.astimezone(TZ)
    hour = local.hour % 12 or 12
    minutes = f":{local.minute:02}" if local.minute else ""
    return f"{hour}{minutes}{'a' if local.hour < 12 else 'p'}"


def night(feed: EventsFile, day: date, limit: int) -> Night:
    """Up to `limit` of the night's shows, jazz before jazz-adjacent, listed by time."""
    events = [e for e in feed.events if not e.cancelled and night_of(e) == day]
    jazz = [e for e in events if e.relevance == "jazz"]
    adjacent = [e for e in events if e.relevance != "jazz"]
    picked = sorted((jazz + adjacent)[:limit], key=lambda e: e.start)
    venues = {v.id: v.name for v in feed.venues}
    shows = [Show(clock(e), clean(e.title), clean(venues.get(e.venue, e.venue))) for e in picked]
    return Night(day, shows, len(events))


def show_word(count: int) -> str:
    return "show" if count == 1 else "shows"


def long_date(day: date) -> str:
    return f"{day:%A, %B} {day.day}"


def rows_fitting(top: int) -> int:
    """Rows that start above the footer, the last one partly hidden."""
    return max(0, -(-(FOOTER_TOP - top) // ROW_HEIGHT))


def nights(feed: EventsFile, day: date) -> Iterator[Night]:
    """The night's shows, then the following nights' with shows, as many as fit below them."""
    first = night(feed, day, rows_fitting(LIST_TOP))
    yield first
    top = LIST_TOP + len(first.shows) * ROW_HEIGHT
    for ahead in range(1, LOOKAHEAD + 1):
        # A heading over a single, mostly hidden row isn't worth it.
        if (room := rows_fitting(top + HEADING_HEIGHT)) < 2:
            return
        if (later := night(feed, day + timedelta(days=ahead), room)).shows:
            yield later
            top += HEADING_HEIGHT + len(later.shows) * ROW_HEIGHT


def ellipsized(text: str, face: ImageFont.FreeTypeFont, width: float) -> str:
    if face.getlength(text) <= width:
        return text
    while text and face.getlength(f"{text}…") > width:
        text = text[:-1]
    return f"{text.rstrip(' ,:-\N{EN DASH}')}…"


def icon() -> Image.Image:
    """The site's icon with the favicon's rounded corners."""
    size = (ICON_SIZE, ICON_SIZE)
    # Drawn large and shrunk, for smooth corners.
    large = ICON_SIZE * 4
    mask = Image.new("L", (large, large), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, large - 1, large - 1), ICON_RADIUS * 4, fill=255)
    image = Image.open(ICON).convert("RGB").resize(size, Image.Resampling.LANCZOS)
    image.putalpha(mask.resize(size, Image.Resampling.LANCZOS))
    return image


def draw_header(card: Image.Image, draw: ImageDraw.ImageDraw, first: Night) -> None:
    top = 46
    badge = icon()
    card.paste(badge, (MARGIN, top), badge)
    text_x = MARGIN + ICON_SIZE + 30
    draw.text((text_x, top + 50), "Boston Jazz Calendar", font=serif(58), fill=INK, anchor="ls")
    count = f"{first.total} {show_word(first.total)}" if first.total else "nothing listed"
    subline = f"{long_date(first.day)}: {count}"
    draw.text((text_x, top + 92), subline, font=sans(30), fill=MUTED, anchor="ls")
    for y in (LIST_TOP - 22, LIST_TOP - 16):
        draw.line((0, y, WIDTH, y), fill=INK, width=2)


def draw_show(draw: ImageDraw.ImageDraw, show: Show, top: int) -> None:
    baseline = top + BASELINE
    draw.text((MARGIN, baseline), show.time, font=mono(28), fill=ACCENT, anchor="ls")
    x = MARGIN + TIME_WIDTH
    width = WIDTH - MARGIN - x
    title_face, venue_face = serif(34), sans(26)
    venue = ellipsized(show.venue, venue_face, width * (1 - MIN_TITLE_SHARE) - VENUE_GAP)
    room = width - VENUE_GAP - venue_face.getlength(venue)
    title = ellipsized(show.title, title_face, room)
    draw.text((x, baseline), title, font=title_face, fill=INK, anchor="ls")
    venue_x = x + title_face.getlength(title) + VENUE_GAP
    draw.text((venue_x, baseline), venue, font=venue_face, fill=MUTED, anchor="ls")
    draw.line((MARGIN, top + ROW_HEIGHT - 1, WIDTH - MARGIN, top + ROW_HEIGHT - 1), fill=RULE)


def draw_heading(draw: ImageDraw.ImageDraw, day: date, top: int) -> None:
    baseline = top + HEADING_HEIGHT - 16
    draw.text(
        (MARGIN, baseline), long_date(day), font=sans(26, medium=True), fill=ACCENT, anchor="ls"
    )


def fade(card: Image.Image) -> None:
    """Fade the list out into the background just above the footer."""
    ramp = Image.linear_gradient("L").resize((WIDTH, FADE))
    overlay = Image.new("RGB", (WIDTH, FADE), BG)
    top = FOOTER_TOP - FADE
    card.paste(overlay, (0, top), ramp)


def draw_footer(draw: ImageDraw.ImageDraw, more: int) -> None:
    draw.rectangle((0, FOOTER_TOP, WIDTH, HEIGHT), fill=SURFACE)
    middle = FOOTER_TOP + FOOTER_HEIGHT // 2
    draw.text((MARGIN, middle), "bostonjazzcalendar.com", font=mono(28), fill=ACCENT, anchor="lm")
    if more:
        text = f"{more} more {show_word(more)} →"
        draw.text((WIDTH - MARGIN, middle), text, font=sans(28), fill=MUTED, anchor="rm")


def render(feed: EventsFile, day: date) -> bytes:
    """The card for the night of `day`, as PNG."""
    card = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(card)
    listed = list(nights(feed, day))
    draw_header(card, draw, listed[0])
    top = LIST_TOP
    for i, part in enumerate(listed):
        if i:
            draw_heading(draw, part.day, top)
            top += HEADING_HEIGHT
        for show in part.shows:
            draw_show(draw, show, top)
            top += ROW_HEIGHT
    fade(card)
    # Rows hidden by the fade count as more: the last one shown is mostly hidden.
    shown = sum(len(part.shows) for part in listed) - (top > FOOTER_TOP)
    draw_footer(draw, sum(part.total for part in listed) - shown)
    out = io.BytesIO()
    card.save(out, "PNG", optimize=True)
    return out.getvalue()


def write(out_dir: Path, feed: EventsFile, tonight: date) -> list[Path]:
    """Write the cards for tonight and tomorrow night as <night>.png, replacing older ones."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.png"):
        old.unlink()
    paths = []
    for day in (tonight, tonight + timedelta(days=1)):
        path = out_dir / f"{day.isoformat()}.png"
        path.write_bytes(render(feed, day))
        paths.append(path)
    return paths
