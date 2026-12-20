"""Command line: `jazzcal run` does a full scrape, build and (with --publish) upload;
`jazzcal refresh` republishes approved submissions when the site has changes and reads any
mail waiting, and `jazzcal requested` carries out a run asked for on the site's review page."""

import argparse
import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from pydantic import ValidationError

from jazzcal import card, evaluate, export, mail, pipeline, runlock, site_registry, submit
from jazzcal.adapters import adapters
from jazzcal.config import ROOT, TZ, VAR_DIR, Registry, night_at
from jazzcal.http import Http
from jazzcal.llm import Classifier, ClaudeClassifier
from jazzcal.models import Event, EventsFile, feed_schema
from jazzcal.site_registry import SiteRegistry
from jazzcal.store import Store

OUT_DIR = VAR_DIR / "out"
DB = VAR_DIR / "jazzcal.db"
SITE_REGISTRY = VAR_DIR / "site-registry.json"
PUBLISHED = VAR_DIR / "published-revision"
"""The site's revision as of the last publish that included its approved submissions."""
LOCK = VAR_DIR / "jazzcal.lock"
MAX_AGE_HOURS = 6.0
"""Reuse pages fetched within this many hours."""
RUN_REQUESTED = 10
"""`jazzcal refresh` exits with this when the review page has asked for a run, so deploy/run.sh
can pull the latest code and then carry it out with `jazzcal requested`."""


def main() -> None:
    parser = argparse.ArgumentParser(prog="jazzcal", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="scrape, build, and optionally publish")
    run.add_argument("--publish", action="store_true", help="upload results to the site")
    scrape = commands.add_parser("scrape", help="scrape sources into the store")
    for p in (run, scrape):
        p.add_argument("--source", action="append", help="only this source (repeatable)")
        p.add_argument("--offline", action="store_true", help="use only cached pages")
        p.add_argument(
            "--max-age",
            type=float,
            default=MAX_AGE_HOURS,
            help="reuse pages fetched within this many hours",
        )
    build = commands.add_parser("build", help="build the published files from the store")
    evaluation = commands.add_parser("eval", help="score classification against eval/labels.yaml")
    republish = commands.add_parser(
        "refresh",
        help="republish approved submissions if the site changed since the last publish; "
        f"exit {RUN_REQUESTED} if the site asked for a run",
    )
    asked = commands.add_parser(
        "requested", help="carry out the run asked for on the site, as the last refresh found it"
    )
    for p in (run, build, evaluation, republish, asked):
        p.add_argument(
            "--classifier",
            default=os.environ.get("JAZZCAL_CLASSIFIER"),
            help="model for listings the rules can't settle, e.g. claude-haiku-5-5 "
            "(default: $JAZZCAL_CLASSIFIER; none if unset)",
        )
        p.add_argument(
            "--lookup",
            default=os.environ.get("JAZZCAL_LOOKUP"),
            help="model that looks up on the web the acts the classifier is unsure of, e.g. "
            "claude-haiku-5-5 (default: $JAZZCAL_LOOKUP; none if unset)",
        )
    commands.add_parser("publish", help="upload the built files")
    show = commands.add_parser("show", help="print what a source yields, without storing it")
    show.add_argument("source")
    show.add_argument("--offline", action="store_true")
    queue = commands.add_parser(
        "submit", help="queue gigs from a JSON batch for review on /admin (see submit.py)"
    )
    queue.add_argument("batch", type=Path)
    mailbox = commands.add_parser(
        "mail", help="queue the gigs in mail to the newsletters address (see mail.py)"
    )
    mailbox.add_argument(
        "--file", type=Path, help="show what a saved message (.eml) yields, queueing nothing"
    )
    commands.add_parser("schema", help="write schema/events.schema.json")
    commands.add_parser("adapters", help="list the adapters and the options each takes")

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    match args.command:
        case "run" | "scrape":
            with runlock.held(LOCK):
                _run(
                    set(args.source or []) or None,
                    offline=args.offline,
                    max_age=args.max_age,
                    classifiers=_classifiers(args) if args.command == "run" else None,
                    publish=args.command == "run" and args.publish,
                )
        case "refresh":
            with runlock.held(LOCK), _http(offline=False, max_age_hours=MAX_AGE_HOURS) as http:
                if refresh(http, *_classifiers(args)):
                    raise SystemExit(RUN_REQUESTED)
        case "requested":
            with runlock.held(LOCK):
                requested(*_classifiers(args))
        case "build":
            with runlock.held(LOCK):
                _build(_registry(), Store(DB), *_classifiers(args))
        case "eval":
            with runlock.held(LOCK):
                print(evaluate.report(_registry(), Store(DB), *_classifiers(args)))
        case "publish":
            with runlock.held(LOCK):
                export.publish(OUT_DIR)
        case "show":
            source = _registry().source(args.source)
            with _http(args.offline, MAX_AGE_HOURS) as http:
                for e in pipeline.scrape_source(source, http)[0]:
                    print(e.model_dump_json(exclude={"text"}, exclude_none=True))
        case "submit":
            if not submit.submit(args.batch):
                raise SystemExit(1)
        case "mail" if args.file:
            with _http(offline=False, max_age_hours=MAX_AGE_HOURS) as http:
                _try_mail(args.file, http)
        case "mail":
            with runlock.held(LOCK), _http(offline=False, max_age_hours=MAX_AGE_HOURS) as http:
                _mail_reader(http).process()
        case "schema":
            schema = json.dumps(feed_schema(), indent=2)
            (ROOT / "schema" / "events.schema.json").write_text(schema + "\n")
        case "adapters":
            print(_describe_adapters())


def _run(
    sources: set[str] | None,
    *,
    offline: bool = False,
    max_age: float = MAX_AGE_HOURS,
    classifiers: tuple[Classifier | None, Classifier | None] | None = None,
    publish: bool = False,
) -> None:
    """Scrape the sources (None: every one) into the store; then, given the classifiers, build,
    and with `publish`, upload."""
    store = Store(DB)
    with _http(offline, max_age) as http:
        added = None if offline else site_registry.sync(http, SITE_REGISTRY)
        registry = _registry()
        pipeline.scrape(registry, store, http, sources)
    if not offline:
        pipeline.alert_failing(registry, store, datetime.now(TZ))
    if classifiers is None:
        return
    built = _build(registry, store, *classifiers)
    if publish:
        export.publish(OUT_DIR)
        # Only a full run is sure to have read the approved submissions.
        if sources is None:
            _record_published(added)
            pipeline.remind_review(built.review, store, datetime.now(TZ))


def refresh(http: Http, classifier: Classifier | None, lookup: Classifier | None) -> bool:
    """Republish when the site's revision has moved on from the last publish (`_republish`).
    When the review page has asked for a run, does nothing and returns True instead, leaving it
    to `jazzcal requested` on the latest code."""
    added = site_registry.sync(http, SITE_REGISTRY)
    if added is None or added.revision is None:
        return False
    if added.mail:
        _mail_reader(http).process()
    if added.run:
        logging.info("the site asked for a run: %s", added.run.kind)
        return True
    if added.revision == _published_revision():
        logging.info("nothing new on the site since the last publish")
        return False
    _republish(http, added, classifier, lookup)
    return False


def requested(classifier: Classifier | None, lookup: Classifier | None) -> None:
    """Carry out the run the review page asked for, as the last refresh saved it, telling the
    site when it starts and how it ends. Its scraping fetches the pages afresh, since the site
    spaces these runs out; a rebuild fetches only the approved submissions."""
    run = site_registry.load(SITE_REGISTRY).run
    if run is None or not site_registry.report(run, "running"):
        logging.info("no run waiting")
        return
    logging.info("carrying out the run the site asked for: %s %s", run.kind, run.source or "")
    try:
        if run.kind == "rebuild":
            with _http(offline=False, max_age_hours=MAX_AGE_HOURS) as http:
                added = site_registry.sync(http, SITE_REGISTRY)
                if added is None:
                    raise RuntimeError("couldn't reach the site")
                _republish(http, added, classifier, lookup)
        else:
            sources = {_registry().source(run.source).id} if run.source else None
            _run(sources, max_age=0, classifiers=(classifier, lookup), publish=True)
    except BaseException as e:
        site_registry.report(run, "failed", f"{type(e).__name__}: {e}")
        raise
    site_registry.report(run, "done")


def _republish(
    http: Http, added: SiteRegistry, classifier: Classifier | None, lookup: Classifier | None
) -> None:
    """Scrape only the approved submissions, rebuild with everything else as last scraped, and
    upload events.json.

    Leaves the rest to the daily run: status.json (the site's dead-man's switch watches it),
    the healthcheck ping, and the feed's generated_at, which stays the last full build's, since
    that's when the listings were last checked.
    """
    registry = _registry()
    submissions = {s.id for s in registry.sources if s.adapter == "submissions" and s.enabled}
    if not submissions:
        logging.warning("no enabled submissions source; nothing to refresh")
        return
    store = Store(DB)
    pipeline.scrape(registry, store, http, submissions)
    _build(registry, store, classifier, lookup, generated_at=_last_generated())
    export.publish(OUT_DIR, ["events.json"], ping=False)
    _record_published(added)


def _published_revision() -> int | None:
    try:
        return int(PUBLISHED.read_text())
    except (OSError, ValueError):
        return None


def _record_published(added: SiteRegistry | None) -> None:
    if added and added.revision is not None:
        PUBLISHED.write_text(f"{added.revision}\n")


def _last_generated() -> datetime | None:
    """When the built feed was generated, or None without one."""
    try:
        return EventsFile.model_validate_json((OUT_DIR / "events.json").read_text()).generated_at
    except (OSError, ValidationError):
        return None


def _mail_reader(http: Http) -> mail.Reader:
    mailers = site_registry.load(SITE_REGISTRY).mailers
    return mail.Reader(_registry(), mailers, Store(DB), _listed(), http=http)


def _try_mail(path: Path, http: Http) -> None:
    """Print the gigs a saved message would queue and the log of what became of each show."""
    message = mail.read(path.read_bytes())
    outcome, mailer = _mail_reader(http).examine(message, message.sender)
    print(f"from {message.sender}, read as {mailer.id if mailer else 'an unlisted sender'}")
    if outcome is None:
        print("private: deleted unread")
        return
    for gig in outcome.gigs:
        print(json.dumps(gig, ensure_ascii=False))
    print("\n".join(outcome.log))


def _listed() -> list[Event]:
    """The events in the last feed built, to leave out of what mail would add."""
    try:
        return EventsFile.model_validate_json((OUT_DIR / "events.json").read_text()).events
    except (OSError, ValidationError):
        return []


def _registry() -> Registry:
    return Registry.load(added=site_registry.load(SITE_REGISTRY))


def _http(offline: bool, max_age_hours: float) -> Http:
    # Our own site may be a local dev server ($JAZZCAL_SITE), so it may be a private address.
    return Http(
        VAR_DIR / "cache",
        offline=offline,
        max_age=timedelta(hours=max_age_hours),
        trusted_hosts={httpx.URL(export.site_url()).host},
    )


def _describe_adapters() -> str:
    lines = []
    for name, options in adapters().items():
        lines.append(name if options.model_fields else f"{name}: no options")
        for field, info in options.model_fields.items():
            default = (
                "" if info.is_required() else f" = {info.get_default(call_default_factory=True)!r}"
            )
            lines.append(f"  {field}{default}: {info.description}")
    return "\n".join(lines)


def _classifiers(args: argparse.Namespace) -> tuple[Classifier | None, Classifier | None]:
    """The classifier, and the one that looks up what it's unsure of (only with a classifier)."""
    first = args.classifier if args.classifier != "none" else None
    lookup = args.lookup if first and args.lookup != "none" else None
    return (
        ClaudeClassifier(first) if first else None,
        ClaudeClassifier(lookup, search=True) if lookup else None,
    )


def _build(
    registry: Registry,
    store: Store,
    classifier: Classifier | None,
    lookup: Classifier | None = None,
    generated_at: datetime | None = None,
) -> pipeline.Built:
    """Build and write the feed; `generated_at` overrides the feed's time, which is now."""
    built = pipeline.build(registry, store, datetime.now(TZ), classifier, lookup)
    feed = built.feed
    if generated_at:
        feed = feed.model_copy(update={"generated_at": generated_at})
    export.write(OUT_DIR, feed, built.status, built.review)
    card.write(OUT_DIR / export.CARDS, feed, night_at(datetime.now(TZ)))
    by_relevance = {r: sum(e.relevance == r for e in feed.events) for r in ("jazz", "adjacent")}
    logging.info("built %d events %s into %s", len(feed.events), by_relevance, OUT_DIR)
    if built.review.acts:
        logging.info("%d acts await review", len(built.review.acts))
    return built
