import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.dialects import sqlite

from ecco_obs import state
from ecco_obs.fingerprint import Fingerprint
from ecco_obs.model import (
    FailureClass,
    Granule,
    GranuleKey,
    RecordKey,
    RevisionTrust,
    Step,
)
from ecco_obs.state import Db, EventKind, RecordStatus

T0 = datetime(2026, 1, 5, 6, 17, tzinfo=UTC)
KEY = RecordKey("NASA_SSH", Step.day(date(2024, 3, 5)), "ECCO_llc90")
FP_A = Fingerprint.of({"inputs": "a"})
FP_B = Fingerprint.of({"inputs": "b"})


def ticking_clock() -> Callable[[], datetime]:
    """Each call is one minute after the last, so event times are distinct and ordered."""
    ticks = iter(range(10**9))
    return lambda: T0 + timedelta(minutes=next(ticks))


def granule(
    id_: str = "g1", revision: str = "1", url: str = "https://example.org/g1.nc"
) -> Granule:
    return Granule(
        provider="podaac",
        collection="C1",
        id=id_,
        revision=revision,
        revision_trust=RevisionTrust.PROVIDER_REVISION,
        coverage_start=datetime(2024, 3, 5, tzinfo=UTC),
        coverage_end=datetime(2024, 3, 6, tzinfo=UTC),
        url=url,
        checksum=None,
    )


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One migrated database, copied per test, so Alembic runs once per module."""
    path = tmp_path_factory.mktemp("template") / "state.db"
    state.upgrade(path)
    return path


@pytest.fixture
def db(template: Path, tmp_path: Path) -> Iterator[Db]:
    path = tmp_path / "state.db"
    shutil.copy(template, path)
    db = state.connect(path, clock=ticking_clock())
    yield db
    db.close()


@pytest.fixture
def run(db: Db) -> str:
    return state.start_run(db)


class TestConnect:
    def test_refuses_an_unmigrated_database(self, tmp_path: Path) -> None:
        with pytest.raises(state.SchemaError, match="upgrade it first"):
            state.connect(tmp_path / "missing.db")

    def test_refuses_a_database_behind_head(self, tmp_path: Path) -> None:
        path = tmp_path / "state.db"
        state.upgrade(path)
        state.downgrade(path, "base")
        with pytest.raises(state.SchemaError, match="upgrade it first"):
            state.connect(path)


def test_naive_datetimes_are_refused(template: Path, tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    shutil.copy(template, path)
    db = state.connect(path, clock=lambda: datetime(2026, 1, 5))  # noqa: DTZ001  # the case under test
    with pytest.raises(state.StatementError, match="naive"):
        state.start_run(db)
    db.close()


def test_default_clock_is_utc(template: Path, tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    shutil.copy(template, path)
    db = state.connect(path)
    assert state.get_run(db, state.start_run(db)).started_at.utcoffset() == timedelta(0)
    db.close()


class TestRuns:
    def test_a_run_is_open_until_finished(self, db: Db) -> None:
        run_id = state.start_run(db)
        assert state.get_run(db, run_id) == state.Run(run_id, T0, None, None)
        state.finish_run(db, run_id, "ok")
        assert state.get_run(db, run_id) == state.Run(run_id, T0, T0 + timedelta(minutes=1), "ok")

    def test_latest_runs_first(self, db: Db) -> None:
        first, second = state.start_run(db), state.start_run(db)
        assert [r.id for r in state.runs(db)] == [second, first]
        assert [r.id for r in state.runs(db, limit=1)] == [second]

    def test_unknown_run(self, db: Db) -> None:
        with pytest.raises(KeyError):
            state.get_run(db, "nope")
        with pytest.raises(KeyError):
            state.finish_run(db, "nope", "ok")

    def test_events_need_a_known_run(self, db: Db) -> None:
        with pytest.raises(state.IntegrityError):
            state.record_built(db, "nope", KEY, FP_A)


class TestGranules:
    def test_first_listing_is_seen(self, db: Db, run: str) -> None:
        assert state.granule_listed(db, run, granule()) is EventKind.SEEN
        assert state.granules(db) == {
            granule().key: state.GranuleState(granule(), False, state.Listed("g1"))
        }

    def test_identical_listing_records_nothing(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule())
        assert state.granule_listed(db, run, granule()) is None
        assert len(state.events_for(db, granule().key)) == 1

    def test_new_revision_is_revised(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule(revision="1"))
        assert state.granule_listed(db, run, granule(revision="2")) is EventKind.REVISED
        assert state.granules(db)[granule().key].granule.revision == "2"

    def test_metadata_change_at_the_same_revision_is_seen_again(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule())
        moved = granule(url="https://mirror.example.org/g1.nc")
        assert state.granule_listed(db, run, moved) is EventKind.SEEN
        assert state.granules(db)[moved.key].granule == moved

    def test_withdrawn_then_listed_again(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule())
        state.granule_withdrawn(db, run, granule().key, "missing from a complete listing")
        assert state.granules(db)[granule().key].withdrawn
        assert state.granule_listed(db, run, granule()) is EventKind.SEEN
        assert not state.granules(db)[granule().key].withdrawn

    def test_withdrawing_an_unknown_granule_is_refused(self, db: Db, run: str) -> None:
        with pytest.raises(KeyError):
            state.granule_withdrawn(db, run, GranuleKey("p", "c", "x"), "gone")

    def test_events_for_a_granule_in_order(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule(revision="1"))
        state.granule_listed(db, run, granule(revision="2"))
        state.granule_withdrawn(db, run, granule().key, "gone")
        events = state.events_for(db, granule().key)
        assert [e.kind for e in events] == [EventKind.SEEN, EventKind.REVISED, EventKind.WITHDRAWN]
        assert [e.reason for e in events][-1] == "gone"
        assert all(e.run_id == run and e.subject == granule().key for e in events)
        assert [e.at for e in events] == sorted(e.at for e in events)


class TestMoves:
    def test_a_move_keeps_the_identity_under_a_new_name(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule())
        moved = granule(url="https://example.org/g1_v2.nc")
        state.granule_moved(db, run, moved, state.Listed("g1_v2.nc"))
        current = state.granules(db)[moved.key]
        assert (current.granule, current.listed.name) == (moved, "g1_v2.nc")
        assert state.events_for(db, moved.key)[-1].kind is EventKind.MOVED

    def test_moving_an_unknown_or_withdrawn_granule_is_refused(self, db: Db, run: str) -> None:
        with pytest.raises(KeyError):
            state.granule_moved(db, run, granule(), state.Listed("x.nc"))
        state.granule_listed(db, run, granule())
        state.granule_withdrawn(db, run, granule().key, "gone")
        with pytest.raises(KeyError):
            state.granule_moved(db, run, granule(), state.Listed("x.nc"))

    def test_a_move_to_new_content_is_refused(self, db: Db, run: str) -> None:
        state.granule_listed(db, run, granule(revision="1"))
        with pytest.raises(ValueError, match="not a move"):
            state.granule_moved(db, run, granule(revision="2"), state.Listed("x.nc"))


class TestRecords:
    def test_built(self, db: Db, run: str) -> None:
        state.record_built(db, run, KEY, FP_A)
        rec = state.records(db)[KEY]
        assert (rec.status, rec.fingerprint, rec.built, rec.failures) == (
            RecordStatus.BUILT,
            FP_A,
            FP_A,
            0,
        )

    def test_a_failed_rebuild_keeps_what_the_store_holds(self, db: Db, run: str) -> None:
        state.record_built(db, run, KEY, FP_A)
        state.record_failed(db, run, KEY, FP_B, FailureClass.DATA, "won't open")
        rec = state.records(db)[KEY]
        assert rec.status is RecordStatus.FAILED
        assert rec.fingerprint == FP_B
        assert rec.built == FP_A
        assert rec.failure_class is FailureClass.DATA
        assert rec.reason == "won't open"

    def test_failures_count_while_the_fingerprint_holds(self, db: Db, run: str) -> None:
        for _ in range(3):
            state.record_failed(db, run, KEY, FP_A, FailureClass.PROVIDER, "timeout")
        assert state.records(db)[KEY].failures == 3

    def test_a_new_fingerprint_restarts_the_count(self, db: Db, run: str) -> None:
        state.record_failed(db, run, KEY, FP_A, FailureClass.PROVIDER, "timeout")
        state.record_failed(db, run, KEY, FP_A, FailureClass.PROVIDER, "timeout")
        state.record_failed(db, run, KEY, FP_B, FailureClass.PROVIDER, "timeout")
        assert state.records(db)[KEY].failures == 1

    def test_a_build_clears_failures(self, db: Db, run: str) -> None:
        state.record_failed(db, run, KEY, FP_A, FailureClass.CODE, "bug")
        state.record_built(db, run, KEY, FP_A)
        rec = state.records(db)[KEY]
        assert (rec.failures, rec.failure_class, rec.reason) == (0, None, "")

    def test_quarantine_keeps_the_count_and_a_further_failure_adds_to_it(
        self, db: Db, run: str
    ) -> None:
        state.record_failed(db, run, KEY, FP_A, FailureClass.DATA, "bad file")
        state.record_quarantined(db, run, KEY, "failed 1 times")
        rec = state.records(db)[KEY]
        assert (rec.status, rec.failures, rec.fingerprint) == (RecordStatus.QUARANTINED, 1, FP_A)
        state.record_failed(db, run, KEY, FP_A, FailureClass.DATA, "bad file")
        assert state.records(db)[KEY].failures == 2

    def test_only_a_failed_record_can_be_quarantined(self, db: Db, run: str) -> None:
        with pytest.raises(ValueError, match="not failed"):
            state.record_quarantined(db, run, KEY, "x")
        state.record_built(db, run, KEY, FP_A)
        with pytest.raises(ValueError, match="not failed"):
            state.record_quarantined(db, run, KEY, "x")

    @pytest.mark.parametrize(
        ("write", "status"),
        [
            (state.record_waiting, RecordStatus.WAITING),
            (state.record_no_data, RecordStatus.NO_DATA),
        ],
    )
    def test_waiting_and_no_data_keep_what_the_store_holds(
        self, db: Db, run: str, write: Callable[..., None], status: RecordStatus
    ) -> None:
        state.record_built(db, run, KEY, FP_A)
        write(db, run, KEY, FP_B, "south Granule not yet published")
        rec = state.records(db)[KEY]
        assert (rec.status, rec.fingerprint, rec.built) == (status, FP_B, FP_A)
        assert rec.reason == "south Granule not yet published"

    def test_records_filtered_by_dataset(self, db: Db, run: str) -> None:
        other = replace(KEY, dataset="G02202")
        state.record_built(db, run, KEY, FP_A)
        state.record_built(db, run, other, FP_A)
        assert set(state.records(db, dataset="G02202")) == {other}
        assert set(state.records(db)) == {KEY, other}

    def test_monthly_and_daily_records_are_distinct(self, db: Db, run: str) -> None:
        monthly = replace(KEY, step=Step.month(2024, 3))
        daily = replace(KEY, step=Step.day(date(2024, 3, 1)))
        state.record_built(db, run, monthly, FP_A)
        state.record_built(db, run, daily, FP_B)
        assert state.records(db)[monthly].fingerprint == FP_A
        assert state.records(db)[daily].fingerprint == FP_B

    def test_started_withdraws_the_promise_but_keeps_what_was_built(self, db: Db, run: str) -> None:
        state.record_built(db, run, KEY, FP_A)
        state.record_started(db, run, KEY, FP_B)
        rec = state.records(db)[KEY]
        assert (rec.status, rec.fingerprint, rec.built) == (RecordStatus.BUILDING, FP_B, FP_A)
        state.record_built(db, run, KEY, FP_B)
        assert state.records(db)[KEY].built == FP_B

    def test_one_record_by_key(self, db: Db, run: str) -> None:
        assert state.record(db, KEY) is None
        state.record_built(db, run, KEY, FP_A)
        rec = state.record(db, KEY)
        assert rec == state.records(db)[KEY]
        assert rec is not None
        assert rec.updated_at == T0 + timedelta(minutes=1)

    def test_counts_by_dataset_grid_and_status(self, db: Db, run: str) -> None:
        other_day = replace(KEY, step=Step.day(date(2024, 3, 6)))
        state.record_built(db, run, KEY, FP_A)
        state.record_failed(db, run, other_day, FP_A, FailureClass.DATA, "x")
        state.record_built(db, run, replace(KEY, grid="TPOSE"), FP_A)
        assert state.record_counts(db) == {
            ("NASA_SSH", "ECCO_llc90"): {RecordStatus.BUILT: 1, RecordStatus.FAILED: 1},
            ("NASA_SSH", "TPOSE"): {RecordStatus.BUILT: 1},
        }

    def test_events_for_a_record(self, db: Db, run: str) -> None:
        state.record_failed(db, run, KEY, FP_A, FailureClass.CODE, "bug")
        state.record_built(db, run, KEY, FP_A)
        state.record_built(db, run, replace(KEY, grid="TPOSE"), FP_A)
        events = state.events_for(db, KEY)
        assert [e.kind for e in events] == [EventKind.FAILED, EventKind.BUILT]
        assert events[0].detail["failure_class"] == "code"
        assert events[1].detail["fingerprint"] == FP_A.components


class TestDatasets:
    def test_stopped_is_logged_and_changes_no_record(self, db: Db, run: str) -> None:
        state.record_built(db, run, KEY, FP_A)
        before = state.records(db)
        state.dataset_stopped(db, run, "NASA_SSH", "20 of 20 tasks failed", {"failed": 20})
        (event,) = state.events_for(db, "NASA_SSH")
        assert (event.kind, event.subject, event.reason) == (
            EventKind.STOPPED,
            "NASA_SSH",
            "20 of 20 tasks failed",
        )
        assert event.detail == {"failed": 20}
        assert state.records(db) == before


# Replay: the current-state tables must be a function of the event log alone (ADR 0002).

record_keys = st.builds(
    RecordKey,
    st.sampled_from(["A", "B"]),
    st.sampled_from([Step.day(date(2024, 1, 1)), Step.day(date(2024, 1, 2)), Step.month(2024, 1)]),
    st.sampled_from(["ECCO_llc90", "TPOSE"]),
)
fingerprints = st.sampled_from([FP_A, FP_B])
granules = st.builds(
    granule,
    st.sampled_from(["g1", "g2"]),
    st.sampled_from(["1", "2"]),
    st.sampled_from(["https://example.org/x.nc", "https://mirror.example.org/x.nc"]),
)
operations = st.lists(
    st.one_of(
        st.tuples(st.just("listed"), granules),
        st.tuples(st.just("withdrawn"), granules),
        st.tuples(st.just("moved"), granules),
        st.tuples(st.just("probe_failed"), granules),
        st.tuples(st.just("built"), record_keys, fingerprints),
        st.tuples(st.just("started"), record_keys, fingerprints),
        st.tuples(st.just("failed"), record_keys, fingerprints, st.sampled_from(FailureClass)),
        st.tuples(st.just("waiting"), record_keys, fingerprints),
        st.tuples(st.just("no_data"), record_keys, fingerprints),
        st.tuples(st.just("quarantined"), record_keys),
        st.tuples(st.just("stopped"), st.sampled_from(["A", "B"])),
    ),
    max_size=40,
)


def apply_operation(db: Db, run: str, op: tuple[object, ...]) -> None:
    match op:
        case ("listed", Granule() as g):
            state.granule_listed(db, run, g)
        case ("withdrawn", Granule() as g):
            if g.key in state.granules(db):
                state.granule_withdrawn(db, run, g.key, "gone")
        case ("moved", Granule() as g):
            known = state.granules(db).get(g.key)
            if known is not None and not known.withdrawn:
                moved = replace(g, revision=known.granule.revision)
                state.granule_moved(db, run, moved, state.Listed(f"{g.id}_moved.nc"))
        case ("probe_failed", Granule() as g):
            state.granule_probe_failed(db, run, g.key, "x", {"url": g.url})
        case ("built", RecordKey() as k, Fingerprint() as fp):
            state.record_built(db, run, k, fp)
        case ("started", RecordKey() as k, Fingerprint() as fp):
            state.record_started(db, run, k, fp)
        case ("failed", RecordKey() as k, Fingerprint() as fp, FailureClass() as fc):
            state.record_failed(db, run, k, fp, fc, "x")
        case ("waiting", RecordKey() as k, Fingerprint() as fp):
            state.record_waiting(db, run, k, fp, "x")
        case ("no_data", RecordKey() as k, Fingerprint() as fp):
            state.record_no_data(db, run, k, fp, "x")
        case ("quarantined", RecordKey() as k):
            current = state.records(db).get(k)
            if current is not None and current.status is RecordStatus.FAILED:
                state.record_quarantined(db, run, k, "x")
        case ("stopped", str() as dataset):
            state.dataset_stopped(db, run, dataset, "x", {})
        case _:  # pragma: no cover  # every generated operation matches a case above
            raise AssertionError(op)


def dump(path: Path) -> dict[str, list[tuple[object, ...]]]:
    with sqlite3.connect(path) as conn:
        return {
            "granule": conn.execute("SELECT * FROM granule ORDER BY 1, 2, 3").fetchall(),
            "record": conn.execute("SELECT * FROM record ORDER BY 1, 2, 3, 4").fetchall(),
        }


@settings(max_examples=50, deadline=None)
@given(operations)
def test_replaying_the_log_reproduces_current_state(
    template: Path, ops: list[tuple[object, ...]]
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.db"
        shutil.copy(template, path)
        db = state.connect(path, clock=ticking_clock())
        run = state.start_run(db)
        for op in ops:
            apply_operation(db, run, op)
        before = dump(path)
        state.rebuild_current_state(db)
        db.close()
        assert dump(path) == before


def test_null_datetimes_pass_through() -> None:
    column = state.UtcDateTime()
    dialect = sqlite.dialect()
    assert column.process_bind_param(None, dialect) is None
    assert column.process_result_value(None, dialect) is None
