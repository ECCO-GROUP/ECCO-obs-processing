"""Pipeline state: an append-only event log plus current-state tables (ADR 0002).

Every write appends one event and updates the current-state tables from that event alone, in
one transaction, so replaying the log from empty reproduces them. This is the only module that
imports SQLAlchemy.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from ecco_obs.fingerprint import Fingerprint, Json, canonical
from ecco_obs.model import (
    Cadence,
    FailureClass,
    Granule,
    GranuleKey,
    RecordKey,
    RevisionTrust,
    Step,
)

IntegrityError = sa.exc.IntegrityError
StatementError = sa.exc.StatementError


class SchemaError(Exception):
    """The database is missing or not at the current migration."""


class EventKind(StrEnum):
    """What happened to a Granule or Record."""

    SEEN = "seen"
    REVISED = "revised"
    MOVED = "moved"
    WITHDRAWN = "withdrawn"
    INCOMPLETE = "incomplete"
    BUILT = "built"
    FAILED = "failed"
    WAITING = "waiting"
    NO_DATA = "no_data"
    QUARANTINED = "quarantined"
    STARTED = "started"
    STOPPED = "stopped"


class RecordStatus(StrEnum):
    """A Record's current status."""

    BUILT = "built"
    BUILDING = "building"
    FAILED = "failed"
    WAITING = "waiting"
    NO_DATA = "no_data"
    QUARANTINED = "quarantined"


_STATUS_AFTER = {
    EventKind.BUILT: RecordStatus.BUILT,
    EventKind.STARTED: RecordStatus.BUILDING,
    EventKind.FAILED: RecordStatus.FAILED,
    EventKind.WAITING: RecordStatus.WAITING,
    EventKind.NO_DATA: RecordStatus.NO_DATA,
}


class UtcDateTime(sa.TypeDecorator[datetime]):
    """Aware UTC datetimes stored as ISO 8601 text, since SQLite has no timezone type."""

    impl = sa.String
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: sa.Dialect) -> str | None:
        """Refuse naive datetimes; store aware ones as UTC text."""
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError(f"naive datetime {value} written to the database")
        return value.astimezone(UTC).isoformat()

    def process_result_value(self, value: str | None, dialect: sa.Dialect) -> datetime | None:
        """Parse stored text back to an aware datetime."""
        return None if value is None else datetime.fromisoformat(value)


metadata = sa.MetaData()

run_table = sa.Table(
    "run",
    metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("started_at", UtcDateTime, nullable=False),
    sa.Column("finished_at", UtcDateTime),
    sa.Column("outcome", sa.String),
)

event_table = sa.Table(
    "event",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("at", UtcDateTime, nullable=False),
    sa.Column("run_id", sa.String, sa.ForeignKey("run.id"), nullable=False),
    sa.Column("kind", sa.String, nullable=False),
    sa.Column("subject_type", sa.String, nullable=False),
    sa.Column("subject", sa.String, nullable=False),
    sa.Column("reason", sa.String, nullable=False),
    sa.Column("detail", sa.String, nullable=False),
    sa.Index("ix_event_subject", "subject_type", "subject"),
)

granule_table = sa.Table(
    "granule",
    metadata,
    sa.Column("provider", sa.String, primary_key=True),
    sa.Column("collection", sa.String, primary_key=True),
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("revision", sa.String, nullable=False),
    sa.Column("revision_trust", sa.String, nullable=False),
    sa.Column("coverage_start", UtcDateTime, nullable=False),
    sa.Column("coverage_end", UtcDateTime, nullable=False),
    sa.Column("url", sa.String, nullable=False),
    sa.Column("checksum", sa.String),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("modified", UtcDateTime),
    sa.Column("size", sa.Integer),
    sa.Column("withdrawn", sa.Boolean, nullable=False),
    sa.Column("updated_at", UtcDateTime, nullable=False),
)

record_table = sa.Table(
    "record",
    metadata,
    sa.Column("dataset", sa.String, primary_key=True),
    sa.Column("cadence", sa.String, primary_key=True),
    sa.Column("first_day", sa.String, primary_key=True),
    sa.Column("grid", sa.String, primary_key=True),
    sa.Column("status", sa.String, nullable=False),
    sa.Column("fingerprint", sa.String, nullable=False),
    sa.Column("built", sa.String),
    sa.Column("failures", sa.Integer, nullable=False),
    sa.Column("failure_class", sa.String),
    sa.Column("reason", sa.String, nullable=False),
    sa.Column("updated_at", UtcDateTime, nullable=False),
)


# Migrations


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return cfg


def _engine(path: Path) -> sa.Engine:
    engine = sa.create_engine(f"sqlite:///{path}")

    @sa.event.listens_for(engine, "connect")
    def _foreign_keys(dbapi_conn: Any, _record: Any) -> None:
        dbapi_conn.execute("PRAGMA foreign_keys = ON")

    return engine


def upgrade(path: Path, revision: str = "head") -> None:
    """Create or migrate the database at path."""
    engine = _engine(path)
    with engine.connect() as conn:
        # WAL lets status and the dashboard read during a run without blocking its writes.
        conn.exec_driver_sql("PRAGMA journal_mode = WAL")
    _migrate(engine, command.upgrade, revision)


def downgrade(path: Path, revision: str) -> None:
    """Migrate the database at path down to revision ("base" for empty)."""
    _migrate(_engine(path), command.downgrade, revision)


def _migrate(engine: sa.Engine, step: Callable[[Config, str], None], revision: str) -> None:
    cfg = _alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        step(cfg, revision)
    engine.dispose()


def schema_drift(path: Path) -> list[Any]:
    """Differences between the migrated database and the table definitions here."""
    engine = _engine(path)
    with engine.connect() as conn:
        drift = compare_metadata(MigrationContext.configure(conn), metadata)
    engine.dispose()
    return list(drift)


# Connection


class Db:
    """An open state database and the clock its events are stamped with."""

    def __init__(self, engine: sa.Engine, clock: Callable[[], datetime]) -> None:
        self.engine = engine
        self.clock = clock

    def close(self) -> None:
        """Release the connection pool."""
        self.engine.dispose()


def _now() -> datetime:
    return datetime.now(UTC)


def connect(path: Path, clock: Callable[[], datetime] = _now) -> Db:
    """Open a database that is already at the current migration."""
    if not path.exists():
        raise SchemaError(f"{path} does not exist; upgrade it first (ecco-obs db upgrade)")
    engine = _engine(path)
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    if current != head:
        engine.dispose()
        raise SchemaError(
            f"{path} is at migration {current}, not {head}; upgrade it first (ecco-obs db upgrade)"
        )
    return Db(engine, clock)


# Runs


@dataclass(frozen=True)
class Run:
    """One plan-and-apply run."""

    id: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None


def start_run(db: Db) -> str:
    """Open a run and return its ID, which sorts by start time."""
    now = db.clock()
    run_id = f"{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    with db.engine.begin() as conn:
        conn.execute(run_table.insert().values(id=run_id, started_at=now))
    return run_id


def finish_run(db: Db, run_id: str, outcome: str) -> None:
    """Close a run with its outcome."""
    with db.engine.begin() as conn:
        result = conn.execute(
            run_table.update()
            .where(run_table.c.id == run_id)
            .values(finished_at=db.clock(), outcome=outcome)
        )
    if result.rowcount == 0:
        raise KeyError(run_id)


def get_run(db: Db, run_id: str) -> Run:
    """Look up one run."""
    with db.engine.connect() as conn:
        row = conn.execute(sa.select(run_table).where(run_table.c.id == run_id)).one_or_none()
    if row is None:
        raise KeyError(run_id)
    return Run(row.id, row.started_at, row.finished_at, row.outcome)


def runs(db: Db, limit: int | None = None) -> list[Run]:
    """Return runs, latest first."""
    query = sa.select(run_table).order_by(run_table.c.started_at.desc(), run_table.c.id.desc())
    with db.engine.connect() as conn:
        rows = conn.execute(query.limit(limit)).all()
    return [Run(r.id, r.started_at, r.finished_at, r.outcome) for r in rows]


# Events


# A bare string is a Dataset name.
type Subject = GranuleKey | RecordKey | str


@dataclass(frozen=True)
class Event:
    """One entry of the event log."""

    id: int
    at: datetime
    run_id: str
    kind: EventKind
    subject: Subject
    reason: str
    detail: dict[str, Json]


def _encode_subject(subject: Subject) -> tuple[str, str]:
    if isinstance(subject, str):
        return "dataset", canonical(subject)
    if isinstance(subject, GranuleKey):
        return "granule", canonical([subject.provider, subject.collection, subject.id])
    step = subject.step
    return "record", canonical(
        [subject.dataset, step.cadence.value, step.first_day.isoformat(), subject.grid]
    )


def _decode_subject(subject_type: str, subject: str) -> Subject:
    parts = json.loads(subject)
    if subject_type == "dataset":
        return cast(str, parts)
    if subject_type == "granule":
        return GranuleKey(*parts)
    dataset, cadence, first_day, grid = parts
    return RecordKey(dataset, Step(Cadence(cadence), date.fromisoformat(first_day)), grid)


def events_for(db: Db, subject: Subject) -> list[Event]:
    """Every event for one Granule or Record, oldest first."""
    subject_type, encoded = _encode_subject(subject)
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(event_table)
            .where(event_table.c.subject_type == subject_type, event_table.c.subject == encoded)
            .order_by(event_table.c.id)
        ).all()
    return [
        Event(
            r.id,
            r.at,
            r.run_id,
            EventKind(r.kind),
            subject,
            r.reason,
            json.loads(r.detail),
        )
        for r in rows
    ]


def _append(
    conn: sa.Connection,
    db: Db,
    run_id: str,
    kind: EventKind,
    subject: Subject,
    reason: str = "",
    detail: Mapping[str, Json] | None = None,
) -> None:
    subject_type, encoded = _encode_subject(subject)
    values = {
        "at": db.clock(),
        "run_id": run_id,
        "kind": kind.value,
        "subject_type": subject_type,
        "subject": encoded,
        "reason": reason,
        "detail": canonical(dict(detail or {})),
    }
    conn.execute(event_table.insert().values(**values))
    _apply(conn, values)


def _apply(conn: sa.Connection, event: Mapping[Any, Any]) -> None:
    """Update the current-state tables from one event and the state before it."""
    subject = _decode_subject(event["subject_type"], event["subject"])
    kind = EventKind(event["kind"])
    detail = json.loads(event["detail"])
    if isinstance(subject, str):
        return  # Dataset events are log-only; no current-state table holds Datasets yet.
    if isinstance(subject, GranuleKey):
        _apply_granule(conn, subject, kind, detail, event["at"])
    else:
        _apply_record(conn, subject, kind, detail, event["reason"], event["at"])


def rebuild_current_state(db: Db) -> None:
    """Empty the current-state tables and replay the whole event log into them."""
    with db.engine.begin() as conn:
        conn.execute(granule_table.delete())
        conn.execute(record_table.delete())
        for row in conn.execute(sa.select(event_table).order_by(event_table.c.id)).mappings():
            _apply(conn, row)


# Granules


@dataclass(frozen=True)
class Listed:
    """How a Granule was last listed: its name there, and the modified time and size given.

    The name is the Granule's id until a rename is recorded as a move. A change to the modified
    time or size is what sends a Granule without a published checksum to be probed again.
    """

    name: str
    modified: datetime | None = None
    size: int | None = None


@dataclass(frozen=True)
class GranuleState:
    """The latest listing of a Granule, and whether a complete listing has since lost it."""

    granule: Granule
    withdrawn: bool
    listed: Listed


def _granule_detail(g: Granule, listed: Listed) -> dict[str, Json]:
    return {
        "revision": g.revision,
        "revision_trust": g.revision_trust.value,
        "coverage_start": g.coverage_start.isoformat(),
        "coverage_end": g.coverage_end.isoformat(),
        "url": g.url,
        "checksum": g.checksum,
        "name": listed.name,
        "modified": None if listed.modified is None else listed.modified.isoformat(),
        "size": listed.size,
    }


def _granule_where(key: GranuleKey) -> sa.ColumnElement[bool]:
    return sa.and_(
        granule_table.c.provider == key.provider,
        granule_table.c.collection == key.collection,
        granule_table.c.id == key.id,
    )


def _apply_granule(
    conn: sa.Connection,
    key: GranuleKey,
    kind: EventKind,
    detail: dict[str, Any],
    at: datetime,
) -> None:
    if kind is EventKind.FAILED:
        return  # A failed probe changes nothing known about the Granule; it is probed again.
    if kind is EventKind.WITHDRAWN:
        conn.execute(
            granule_table.update().where(_granule_where(key)).values(withdrawn=True, updated_at=at)
        )
        return
    modified = detail.get("modified")
    values = {
        **detail,
        "coverage_start": datetime.fromisoformat(detail["coverage_start"]),
        "coverage_end": datetime.fromisoformat(detail["coverage_end"]),
        # Events written before migration 0002 carry no listing details.
        "name": detail.get("name", key.id),
        "modified": None if modified is None else datetime.fromisoformat(modified),
        "size": detail.get("size"),
        "withdrawn": False,
        "updated_at": at,
    }
    conn.execute(granule_table.delete().where(_granule_where(key)))
    conn.execute(
        granule_table.insert().values(
            provider=key.provider, collection=key.collection, id=key.id, **values
        )
    )


def _granule_from_row(row: sa.Row[Any]) -> Granule:
    return Granule(
        provider=row.provider,
        collection=row.collection,
        id=row.id,
        revision=row.revision,
        revision_trust=RevisionTrust(row.revision_trust),
        coverage_start=row.coverage_start,
        coverage_end=row.coverage_end,
        url=row.url,
        checksum=row.checksum,
    )


def granules(db: Db) -> dict[GranuleKey, GranuleState]:
    """Every Granule ever listed, by identity."""
    with db.engine.connect() as conn:
        rows = conn.execute(sa.select(granule_table)).all()
    return {
        g.key: GranuleState(g, row.withdrawn, _listed_from_row(row))
        for row in rows
        for g in (_granule_from_row(row),)
    }


def _listed_from_row(row: sa.Row[Any]) -> Listed:
    return Listed(row.name, row.modified, row.size)


def granule_listed(
    db: Db, run_id: str, g: Granule, listed: Listed | None = None
) -> EventKind | None:
    """Record a Granule from a complete listing; returns the event written, if any.

    A new revision is REVISED. A Granule never seen, previously withdrawn, or listed again with
    changed metadata at the same revision is SEEN. An identical listing writes nothing.
    `listed` defaults to the Granule's id as its name, with no modified time or size.
    """
    listed = listed or Listed(g.id)
    with db.engine.begin() as conn:
        row = conn.execute(sa.select(granule_table).where(_granule_where(g.key))).one_or_none()
        kind = EventKind.SEEN
        if row is not None and not row.withdrawn:
            if (_granule_from_row(row), _listed_from_row(row)) == (g, listed):
                return None
            if row.revision != g.revision:
                kind = EventKind.REVISED
        _append(conn, db, run_id, kind, g.key, detail=_granule_detail(g, listed))
    return kind


def granule_moved(db: Db, run_id: str, g: Granule, listed: Listed) -> None:
    """Record that a Granule is now listed under another name, with its content unchanged."""
    with db.engine.begin() as conn:
        row = conn.execute(sa.select(granule_table).where(_granule_where(g.key))).one_or_none()
        if row is None or row.withdrawn:
            raise KeyError(g.key)
        if row.revision != g.revision:
            raise ValueError(f"{g.key} moved to a new revision; that is a withdrawal, not a move")
        _append(conn, db, run_id, EventKind.MOVED, g.key, detail=_granule_detail(g, listed))


def granule_probe_failed(
    db: Db, run_id: str, key: GranuleKey, reason: str, detail: Mapping[str, Json]
) -> None:
    """Record that a listed file could not be probed. What is known about it is unchanged."""
    with db.engine.begin() as conn:
        _append(conn, db, run_id, EventKind.FAILED, key, reason, detail)


def granule_withdrawn(db: Db, run_id: str, key: GranuleKey, reason: str) -> None:
    """Record that a complete listing no longer has this Granule."""
    with db.engine.begin() as conn:
        exists = conn.execute(sa.select(granule_table.c.id).where(_granule_where(key))).first()
        if exists is None:
            raise KeyError(key)
        _append(conn, db, run_id, EventKind.WITHDRAWN, key, reason)


# Records


@dataclass(frozen=True)
class RecordState:
    """A Record's status, the fingerprint it was last planned with, and what the store holds.

    `built` is the fingerprint of the last chunk recorded built. Only a BUILT Record promises
    that the store holds that chunk: a rebuild is STARTED before its worker can replace the
    chunk, so a crash between the rename and the BUILT event never leaves a BUILT Record
    pointing at the wrong one. `failures` counts consecutive failures at the current
    fingerprint. `updated_at` is the time of the latest event, which for a failed Record is
    when it last failed.
    """

    status: RecordStatus
    fingerprint: Fingerprint
    built: Fingerprint | None
    failures: int
    failure_class: FailureClass | None
    reason: str
    updated_at: datetime


def _record_where(key: RecordKey) -> sa.ColumnElement[bool]:
    return sa.and_(
        record_table.c.dataset == key.dataset,
        record_table.c.cadence == key.step.cadence.value,
        record_table.c.first_day == key.step.first_day.isoformat(),
        record_table.c.grid == key.grid,
    )


def _apply_record(
    conn: sa.Connection,
    key: RecordKey,
    kind: EventKind,
    detail: dict[str, Any],
    reason: str,
    at: datetime,
) -> None:
    prev = conn.execute(sa.select(record_table).where(_record_where(key))).one_or_none()
    if kind is EventKind.QUARANTINED:
        conn.execute(
            record_table.update()
            .where(_record_where(key))
            .values(status=RecordStatus.QUARANTINED.value, reason=reason, updated_at=at)
        )
        return
    fingerprint = Fingerprint.of(detail["fingerprint"]).to_json()
    built = prev.built if prev is not None else None
    failures = 0
    failure_class = None
    if kind is EventKind.BUILT:
        built = fingerprint
    elif kind is EventKind.FAILED:
        failure_class = detail["failure_class"]
        repeating = (
            prev is not None
            and prev.status in (RecordStatus.FAILED, RecordStatus.QUARANTINED)
            and prev.fingerprint == fingerprint
        )
        failures = prev.failures + 1 if repeating and prev is not None else 1
    conn.execute(record_table.delete().where(_record_where(key)))
    conn.execute(
        record_table.insert().values(
            dataset=key.dataset,
            cadence=key.step.cadence.value,
            first_day=key.step.first_day.isoformat(),
            grid=key.grid,
            status=_STATUS_AFTER[kind].value,
            fingerprint=fingerprint,
            built=built,
            failures=failures,
            failure_class=failure_class,
            reason=reason,
            updated_at=at,
        )
    )


def _record_from_row(r: sa.Row[Any]) -> RecordState:
    return RecordState(
        RecordStatus(r.status),
        Fingerprint.from_json(r.fingerprint),
        None if r.built is None else Fingerprint.from_json(r.built),
        r.failures,
        None if r.failure_class is None else FailureClass(r.failure_class),
        r.reason,
        r.updated_at,
    )


def records(db: Db, dataset: str | None = None) -> dict[RecordKey, RecordState]:
    """Return the current state of every Record, or of one Dataset's."""
    query = sa.select(record_table)
    if dataset is not None:
        query = query.where(record_table.c.dataset == dataset)
    with db.engine.connect() as conn:
        rows = conn.execute(query).all()
    return {
        RecordKey(
            r.dataset, Step(Cadence(r.cadence), date.fromisoformat(r.first_day)), r.grid
        ): _record_from_row(r)
        for r in rows
    }


def record(db: Db, key: RecordKey) -> RecordState | None:
    """Return one Record's current state, or None if it has never been planned."""
    with db.engine.connect() as conn:
        row = conn.execute(sa.select(record_table).where(_record_where(key))).one_or_none()
    return None if row is None else _record_from_row(row)


def record_counts(db: Db) -> dict[tuple[str, str], dict[RecordStatus, int]]:
    """Count Records in each status, by (Dataset, Grid)."""
    t = record_table
    query = sa.select(t.c.dataset, t.c.grid, t.c.status, sa.func.count()).group_by(
        t.c.dataset, t.c.grid, t.c.status
    )
    counts: dict[tuple[str, str], dict[RecordStatus, int]] = {}
    with db.engine.connect() as conn:
        for dataset, grid, status, n in conn.execute(query):
            counts.setdefault((dataset, grid), {})[RecordStatus(status)] = n
    return counts


def _record_event(
    db: Db,
    run_id: str,
    kind: EventKind,
    key: RecordKey,
    fingerprint: Fingerprint,
    reason: str = "",
    **extra: Json,
) -> None:
    detail: dict[str, Json] = {"fingerprint": fingerprint.components, **extra}
    with db.engine.begin() as conn:
        _append(conn, db, run_id, kind, key, reason, detail)


def record_built(db: Db, run_id: str, key: RecordKey, fingerprint: Fingerprint) -> None:
    """Record that the store now holds this Record's chunk, built at fingerprint."""
    _record_event(db, run_id, EventKind.BUILT, key, fingerprint)


def record_started(db: Db, run_id: str, key: RecordKey, fingerprint: Fingerprint) -> None:
    """Record that a rebuild of a BUILT Record is about to replace its chunk."""
    _record_event(db, run_id, EventKind.STARTED, key, fingerprint)


def record_failed(
    db: Db,
    run_id: str,
    key: RecordKey,
    fingerprint: Fingerprint,
    failure_class: FailureClass,
    reason: str,
) -> None:
    """Record a failed build.

    The store holds the old chunk unless a timeout or kill landed between a worker's renames,
    which is why only a BUILT Record makes a promise about the store.
    """
    _record_event(
        db, run_id, EventKind.FAILED, key, fingerprint, reason, failure_class=failure_class.value
    )


def record_waiting(
    db: Db, run_id: str, key: RecordKey, fingerprint: Fingerprint, reason: str
) -> None:
    """Record that this Record's Step inputs are not yet complete."""
    _record_event(db, run_id, EventKind.WAITING, key, fingerprint, reason)


def record_no_data(
    db: Db, run_id: str, key: RecordKey, fingerprint: Fingerprint, reason: str
) -> None:
    """Record that the provider has nothing for this Step."""
    _record_event(db, run_id, EventKind.NO_DATA, key, fingerprint, reason)


def record_quarantined(db: Db, run_id: str, key: RecordKey, reason: str) -> None:
    """Stop retrying a failed Record until its fingerprint changes."""
    with db.engine.begin() as conn:
        row = conn.execute(sa.select(record_table.c.status).where(_record_where(key))).one_or_none()
        if row is None or row.status != RecordStatus.FAILED.value:
            raise ValueError(f"{key} is not failed, so it cannot be quarantined")
        _append(conn, db, run_id, EventKind.QUARANTINED, key, reason)


def built_from_withdrawn(db: Db) -> dict[RecordKey, list[GranuleKey]]:
    """Find Records whose stored chunk was built from a withdrawn Granule, with those Granules.

    Worked out from the built fingerprint's Step inputs rather than flagged on withdrawal, so
    nothing has to be kept in step when a Granule returns.
    """
    with db.engine.connect() as conn:
        withdrawn = {
            GranuleKey(r.provider, r.collection, r.id)
            for r in conn.execute(sa.select(granule_table).where(granule_table.c.withdrawn))
        }
        rows = conn.execute(sa.select(record_table).where(record_table.c.built.is_not(None))).all()
    found: dict[RecordKey, list[GranuleKey]] = {}
    for r in rows:
        used = _granules_in(Fingerprint.from_json(r.built))
        if lost := sorted(used & withdrawn):
            step = Step(Cadence(r.cadence), date.fromisoformat(r.first_day))
            found[RecordKey(r.dataset, step, r.grid)] = lost
    return found


def _granules_in(fp: Fingerprint) -> set[GranuleKey]:
    # The inputs component as fingerprint.step_inputs_component writes it.
    inputs = cast(dict[str, list[dict[str, str]]], fp.components["inputs"])
    return {GranuleKey(e["provider"], e["collection"], e["granule"]) for e in inputs["entries"]}


# Datasets


def dataset_stopped(
    db: Db, run_id: str, dataset: str, reason: str, detail: Mapping[str, Json]
) -> None:
    """Record that a run stopped building a Dataset, with one reason for all of it."""
    with db.engine.begin() as conn:
        _append(conn, db, run_id, EventKind.STOPPED, dataset, reason, detail)


def dataset_incomplete(
    db: Db, run_id: str, dataset: str, reason: str, detail: Mapping[str, Json]
) -> None:
    """Record that a collection this Dataset reads could not be listed in full."""
    with db.engine.begin() as conn:
        _append(conn, db, run_id, EventKind.INCOMPLETE, dataset, reason, detail)
