"""`jazzcal submit`: queue gigs for review on /admin, as the site's "Submit a gig" form does,
with $JAZZCAL_SUBMIT_TOKEN standing in for the form's Turnstile check.

The batch is a JSON file, `{"defaults": {...}, "gigs": [{...}, ...]}`. Each gig has the
form's fields (`POST /api/submissions` in site/README.md), and the defaults fill in what a
gig leaves out, such as the submitter's name and email. Keep batches in private/, since
they hold those.
"""

import json
import os
from pathlib import Path

import httpx

from jazzcal import export


def client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """A client for the site that sends the submit token."""
    token = os.environ.get("JAZZCAL_SUBMIT_TOKEN")
    if not token:
        raise SystemExit("set JAZZCAL_SUBMIT_TOKEN to submit")
    return httpx.Client(
        base_url=export.site_url(),
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
        transport=transport,
    )


def post(site: httpx.Client, gig: dict[str, object]) -> str | None:
    """Queue one gig: None when it's queued, else why it wasn't."""
    resp = site.post("/api/submissions", json=gig)
    if resp.status_code == httpx.codes.CREATED:
        return None
    return f"HTTP {resp.status_code} {resp.text}"


def submit(batch_file: Path, *, transport: httpx.BaseTransport | None = None) -> bool:
    """Send each gig in the batch, printing what became of it; True when all were queued."""
    with client(transport) as site:
        batch = json.loads(batch_file.read_text())
        defaults = batch.get("defaults", {})
        queued = True
        for gig in batch["gigs"]:
            body = defaults | gig
            label = f"{body.get('title')} ({body.get('date', 'series')})"
            if error := post(site, body):
                queued = False
                print(f"FAILED {label}: {error}")
            else:
                print(f"queued {label}")
    return queued
