"""Write the published files, and upload them to the site.

The site builds its /calendar.ics feeds from events.json.
"""

import logging
import os
import time
from collections.abc import Iterable
from pathlib import Path

import httpx

from jazzcal.models import EventsFile, ReviewFile, StatusFile

log = logging.getLogger(__name__)

SITE = "https://bostonjazzcalendar.com"
FILES = {
    "events.json": "application/json",
    "review.json": "application/json",
    "status.json": "application/json",
}
"""Uploaded in this order: status.json last, so it describes a publish that completed.
review.json is for the site's review page only; the site doesn't serve it publicly."""
CARDS = "og"
"""The link-preview cards' directory (card.py), here and at the site: og/<night>.png, uploaded
after any publish of events.json, which they're drawn from."""
PUT_RETRIES = 3
PUT_BACKOFF = 2.0
"""Seconds before the first retry of an upload; doubled for each one after."""


def write(out_dir: Path, feed: EventsFile, status: StatusFile, review: ReviewFile) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "events.json").write_text(feed.model_dump_json(indent=1))
    (out_dir / "review.json").write_text(review.model_dump_json(indent=1))
    (out_dir / "status.json").write_text(status.model_dump_json(indent=1))


def site_url() -> str:
    """The site's origin: $JAZZCAL_SITE, or the production site."""
    return os.environ.get("JAZZCAL_SITE", SITE).rstrip("/")


def publish(
    out_dir: Path,
    names: Iterable[str] = FILES,
    *,
    ping: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Upload the written files (`names`, in FILES order) through the site's publish API, then
    ping the healthcheck when `ping`."""
    site = site_url()
    token = os.environ.get("JAZZCAL_PUBLISH_TOKEN")
    if not token:
        raise SystemExit("set JAZZCAL_PUBLISH_TOKEN to publish")
    auth = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=60, transport=transport) as client:
        for name, content_type in FILES.items():
            if name not in names:
                continue
            _put(
                client,
                f"{site}/api/publish/{name}",
                (out_dir / name).read_bytes(),
                auth | {"Content-Type": content_type},
            )
            log.info("published %s", name)
        if "events.json" in names:
            _publish_cards(client, site, out_dir / CARDS, auth)
        if ping and (healthcheck := os.environ.get("JAZZCAL_HEALTHCHECK_URL")):
            # The publish went through; a monitoring hiccup mustn't fail the run.
            try:
                client.get(healthcheck).raise_for_status()
            except httpx.HTTPError as e:
                log.warning("healthcheck ping failed: %s", e)


def _publish_cards(client: httpx.Client, site: str, cards: Path, auth: dict[str, str]) -> None:
    """Upload the link-preview cards. Without them the site shows its static one, so a failed
    upload only warns."""
    for path in sorted(cards.glob("*.png")):
        name = f"{CARDS}/{path.name}"
        try:
            _put(
                client,
                f"{site}/api/publish/{name}",
                path.read_bytes(),
                auth | {"Content-Type": "image/png"},
            )
        except httpx.HTTPError as e:
            log.warning("couldn't publish %s: %s", name, e)
        else:
            log.info("published %s", name)


def _put(client: httpx.Client, url: str, content: bytes, headers: dict[str, str]) -> None:
    """PUT, retrying server errors and failed connections."""
    for attempt in range(PUT_RETRIES + 1):
        try:
            resp = client.put(url, content=content, headers=headers)
        except httpx.TransportError as e:
            if attempt == PUT_RETRIES:
                raise
            problem = type(e).__name__
        else:
            if resp.status_code < 500 or attempt == PUT_RETRIES:
                resp.raise_for_status()
                return
            problem = f"HTTP {resp.status_code}"
        pause = PUT_BACKOFF * 2**attempt
        log.warning("%s uploading %s; retrying in %.0f s", problem, url, pause)
        time.sleep(pause)
