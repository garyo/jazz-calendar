"""SQLite state: every event each source has listed, and each source's run history.

An event a source stops listing isn't dropped at once (pages flicker); after MAX_MISSES
consecutive successful runs without it, it counts as removed.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from jazzcal.llm import Verdict
from jazzcal.models import ScrapedEvent, SourceStatus

MAX_MISSES = 2

SCHEMA = """
create table if not exists listing (
    source text not null,
    uid text not null,
    data text not null,
    first_seen text not null,
    last_seen text not null,
    misses integer not null default 0,
    event_id text,  -- the id the event was last published under
    primary key (source, uid)
);
create table if not exists verdict (
    key text primary key,
    data text not null,
    created text not null
);
create table if not exists run (
    source text primary key,
    last_attempt text not null,
    last_success text,
    ok integer not null,
    events integer not null,
    error text,
    failures integer not null default 0,  -- consecutive failed runs
    notified text  -- when we last sent word of those failures
);
create table if not exists labeled (  -- listings with a label, kept for jazzcal eval
    source text not null,
    venue text not null,
    title text not null,
    data text not null,
    saved text not null,
    primary key (source, title)
);
create table if not exists reminder (
    name text primary key,
    sent text not null
);
create table if not exists mailed (  -- gigs queued from mail, so later mail doesn't repeat them
    key text primary key,
    queued text not null
);
"""
ADDED_COLUMNS = {
    "listing": {"event_id": "text"},
    "run": {"failures": "integer not null default 0", "notified": "text"},
}
"""Columns added to SCHEMA since its first release, to add to older databases."""


@dataclass
class Failing:
    source: str
    runs: int
    error: str
    notified: datetime | None


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        with self.db:
            for table, columns in ADDED_COLUMNS.items():
                have = {row[1] for row in self.db.execute(f"pragma table_info({table})")}
                for name, declaration in columns.items():
                    if name not in have:
                        self.db.execute(f"alter table {table} add column {name} {declaration}")

    def close(self) -> None:
        self.db.close()

    def record_success(
        self, source: str, events: list[ScrapedEvent], problem: str | None = None
    ) -> None:
        """Store what a run found. A problem (its own adapter found nothing, so a fallback's
        events are stored) still counts the run as failed, so it shows and alerts."""
        now = _now()
        with self.db:
            # Count a miss against everything, then clear it for what this run found.
            self.db.execute("update listing set misses = misses + 1 where source = ?", (source,))
            self.db.executemany(
                """insert into listing (source, uid, data, first_seen, last_seen, misses)
                   values (?, ?, ?, ?, ?, 0)
                   on conflict (source, uid) do update
                   set data = excluded.data, last_seen = excluded.last_seen, misses = 0""",
                [(source, e.uid, e.model_dump_json(), now, now) for e in events],
            )
            self.db.execute(
                """insert into run (source, last_attempt, last_success, ok, events, error, failures)
                   values (?, ?, ?, ?, ?, ?, ?)
                   on conflict (source) do update
                   set last_attempt = excluded.last_attempt, last_success = excluded.last_success,
                       ok = excluded.ok, events = excluded.events, error = excluded.error,
                       failures = iif(excluded.ok, 0, failures + 1),
                       notified = iif(excluded.ok, null, notified)""",
                (source, now, now, problem is None, len(events), problem, int(problem is not None)),
            )

    def record_failure(self, source: str, error: str) -> None:
        now = _now()
        with self.db:
            self.db.execute(
                """insert into run (source, last_attempt, ok, events, error, failures)
                   values (?, ?, 0, 0, ?, 1)
                   on conflict (source) do update
                   set last_attempt = excluded.last_attempt, ok = 0, events = 0,
                       error = excluded.error, failures = failures + 1""",
                (source, now, error),
            )

    def failing(self, min_runs: int) -> list[Failing]:
        """Sources whose last `min_runs` or more runs all failed."""
        rows = self.db.execute(
            """select source, failures, error, notified from run
               where failures >= ? order by source""",
            (min_runs,),
        )
        return [
            Failing(source, runs, error, datetime.fromisoformat(notified) if notified else None)
            for source, runs, error, notified in rows
        ]

    def mark_notified(self, sources: list[str], when: datetime) -> None:
        with self.db:
            self.db.executemany(
                "update run set notified = ? where source = ?",
                [(when.isoformat(timespec="seconds"), source) for source in sources],
            )

    def save_labeled(self, source: str, venue: str, event: ScrapedEvent) -> None:
        """Keep a copy of a labeled listing, so `jazzcal eval` can score its label after the
        listing itself is pruned."""
        with self.db:
            self.db.execute(
                "insert or replace into labeled values (?, ?, ?, ?, ?)",
                (source, venue, event.title, event.model_dump_json(), _now()),
            )

    def labeled(self) -> list[tuple[str, str, ScrapedEvent]]:
        """The labeled listings kept: (source, venue, listing)."""
        rows = self.db.execute("select source, venue, data from labeled order by source, title")
        return [(s, v, ScrapedEvent.model_validate_json(d)) for s, v, d in rows]

    def reminded(self, name: str) -> datetime | None:
        """When the reminder `name` was last sent."""
        row = self.db.execute("select sent from reminder where name = ?", (name,)).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def mailed(self, key: str) -> bool:
        """Whether a gig was queued from mail before."""
        return self.db.execute("select 1 from mailed where key = ?", (key,)).fetchone() is not None

    def mark_mailed(self, key: str) -> None:
        with self.db:
            self.db.execute(
                "insert or ignore into mailed (key, queued) values (?, ?)", (key, _now())
            )

    def mark_reminded(self, name: str, when: datetime) -> None:
        with self.db:
            self.db.execute(
                "insert or replace into reminder values (?, ?)",
                (name, when.isoformat(timespec="seconds")),
            )

    def current(self, source: str, max_misses: int = MAX_MISSES) -> list[ScrapedEvent]:
        """Events the source still lists: missing from fewer than `max_misses` runs."""
        return self._listed(source, max_misses)

    def last_found(self, source: str) -> list[ScrapedEvent]:
        """Events the source's last successful run found."""
        return self._listed(source, 1)

    def _listed(self, source: str, max_misses: int) -> list[ScrapedEvent]:
        rows = self.db.execute(
            "select data from listing where source = ? and misses < ?", (source, max_misses)
        )
        return [ScrapedEvent.model_validate_json(data) for (data,) in rows]

    def published_ids(self, source: str) -> dict[str, tuple[str, str | None]]:
        """For each of the source's listings by uid: when the source first listed it, and the
        id its event was last published under."""
        rows = self.db.execute(
            "select uid, first_seen, event_id from listing where source = ?", (source,)
        )
        return {uid: (first_seen, event_id) for uid, first_seen, event_id in rows}

    def save_event_ids(self, ids: list[tuple[str, str, str]]) -> None:
        """Record (source, uid, event id) for listings just published."""
        with self.db:
            self.db.executemany(
                "update listing set event_id = ? where source = ? and uid = ?",
                [(event_id, source, uid) for source, uid, event_id in ids],
            )

    def prune(self, before: datetime) -> int:
        """Forget listings that their source has dropped, of events over before `before`.
        Returns how many."""
        dropped = self.db.execute(
            "select source, uid, data from listing where misses >= ?", (MAX_MISSES,)
        ).fetchall()
        old = []
        for source, uid, data in dropped:
            event = ScrapedEvent.model_validate_json(data)
            if (event.end or event.start) < before:
                old.append((source, uid))
        with self.db:
            self.db.executemany("delete from listing where source = ? and uid = ?", old)
        return len(old)

    def status(self, source: str) -> SourceStatus | None:
        row = self.db.execute(
            "select ok, events, last_success, error from run where source = ?", (source,)
        ).fetchone()
        if row is None:
            return None
        ok, events, last_success, error = row
        return SourceStatus(
            id=source,
            ok=bool(ok),
            events=events,
            last_success=datetime.fromisoformat(last_success) if last_success else None,
            error=error,
        )

    def verdicts(self, keys: list[str]) -> dict[str, Verdict]:
        """Cached classifier verdicts for these keys (see llm.Question.cache_key)."""
        found = {}
        for key in keys:
            row = self.db.execute("select data from verdict where key = ?", (key,)).fetchone()
            if row:
                found[key] = Verdict.model_validate_json(row[0])
        return found

    def save_verdicts(self, verdicts: dict[str, Verdict]) -> None:
        with self.db:
            self.db.executemany(
                "insert or replace into verdict values (?, ?, ?)",
                [(key, v.model_dump_json(), _now()) for key, v in verdicts.items()],
            )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
