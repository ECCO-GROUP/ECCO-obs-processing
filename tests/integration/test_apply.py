import multiprocessing
import shutil
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from ecco_obs import state
from ecco_obs.apply import LockHeld, PlanChanged, apply
from ecco_obs.model import DataError, FailureClass, Granule, ProviderError, RecordKey, Step
from ecco_obs.settings import Settings
from ecco_obs.state import EventKind, RecordStatus
from ecco_obs.store import ChunkStore
from tests import fakes
from tests.fakes import START, FailOn, FakeSpec, daily_granules

SPEC = FakeSpec()
DAY0 = Step.day(START)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "state.db"
    state.upgrade(path)
    return path


@pytest.fixture
def cfg(template: Path, tmp_path: Path) -> Settings:
    c = fakes.settings(tmp_path)
    shutil.copy(template, c.db_path)
    return c


@pytest.fixture
def db(cfg: Settings) -> Iterator[state.Db]:
    db = state.connect(cfg.db_path)
    yield db
    db.close()


def catalog(n: int = 3) -> dict[str, list[Granule]]:
    return {"SSH": daily_granules(n)}


def assert_built_records_match_store(cfg: Settings, db: state.Db) -> None:
    """The first Guarantee: a built Record points to a complete chunk at its fingerprint."""
    store = ChunkStore(cfg.store_dir)
    for key, rec in state.records(db).items():
        if rec.status is RecordStatus.BUILT:
            chunk = store.read(key)
            assert chunk is not None, key
            assert chunk[0] == rec.fingerprint.digest, key
            assert chunk[1].shape == (2, 3)


class TestBuilds:
    def test_builds_every_record_then_has_nothing_to_do(self, cfg: Settings, db: state.Db) -> None:
        result = apply(cfg, [SPEC], catalog(), fakes.build_ok)
        assert result.outcome == "ok"
        assert len(result.built) == 6
        assert_built_records_match_store(cfg, db)
        again = apply(cfg, [SPEC], catalog(), fakes.build_ok)
        assert (again.outcome, again.plan.items, again.built) == ("ok", (), ())

    def test_a_rebuild_is_started_before_its_chunk_is_replaced(
        self, cfg: Settings, db: state.Db
    ) -> None:
        apply(cfg, [SPEC], catalog(1), fakes.build_ok)
        key = RecordKey("SSH", DAY0, "TPOSE")
        old = state.records(db)[key].fingerprint
        apply(cfg, [replace(SPEC, versions={"core": 2})], catalog(1), fakes.build_ok)
        kinds = [e.kind for e in state.events_for(db, key)]
        assert kinds == [EventKind.BUILT, EventKind.STARTED, EventKind.BUILT]
        assert state.records(db)[key].fingerprint != old
        assert_built_records_match_store(cfg, db)

    def test_run_is_recorded(self, cfg: Settings, db: state.Db) -> None:
        result = apply(cfg, [SPEC], catalog(), fakes.build_ok)
        run = state.get_run(db, result.run_id)
        assert run.outcome == "ok"
        assert run.finished_at is not None

    def test_leftover_temporaries_are_removed(self, cfg: Settings) -> None:
        stray = cfg.store_dir / "SSH" / "TPOSE" / "daily" / "x.npz.abc.tmp"
        stray.parent.mkdir(parents=True)
        stray.write_bytes(b"partial")
        apply(cfg, [SPEC], {}, fakes.build_ok)
        assert not stray.exists()


class TestLock:
    def test_a_second_run_is_refused_while_the_first_holds_the_lock(
        self, cfg: Settings, tmp_path: Path
    ) -> None:
        flag = tmp_path / "go"
        ctx = multiprocessing.get_context("spawn")
        first = ctx.Process(target=fakes.run_waiting, args=(cfg, [SPEC], catalog(1), flag))
        first.start()
        try:
            for _ in range(500):
                if cfg.lock_path.exists() and "run" in cfg.lock_path.read_text():
                    break
                first.join(0.02)
            with pytest.raises(LockHeld, match=r"pid \d+ run \d{8}T"):
                apply(cfg, [SPEC], catalog(1), fakes.build_ok)
        finally:
            flag.touch()
            first.join(30)
        assert first.exitcode == 0
        assert apply(cfg, [SPEC], catalog(1), fakes.build_ok).outcome == "ok"

    def test_a_lock_left_by_a_dead_run_does_not_block(self, cfg: Settings) -> None:
        cfg.lock_path.write_text("pid 1 run 20260101T000000Z-dead00\n")
        assert apply(cfg, [SPEC], catalog(1), fakes.build_ok).outcome == "ok"


class TestFailures:
    @pytest.mark.parametrize(
        ("error", "failure_class"),
        [
            (ProviderError, FailureClass.PROVIDER),
            (DataError, FailureClass.DATA),
            (ZeroDivisionError, FailureClass.CODE),
        ],
    )
    def test_each_failure_class(
        self,
        cfg: Settings,
        db: state.Db,
        error: type[Exception],
        failure_class: FailureClass,
    ) -> None:
        result = apply(cfg, [SPEC], catalog(1), FailOn(error))
        assert result.outcome == "failures"
        for rec in state.records(db).values():
            assert (rec.status, rec.failure_class) == (RecordStatus.FAILED, failure_class)
            assert rec.reason == f"{error.__name__}: cannot build {START}"
        assert ChunkStore(cfg.store_dir).chunks() == {}

    def test_a_build_missing_a_grid_is_a_code_failure(self, cfg: Settings, db: state.Db) -> None:
        apply(cfg, [SPEC], catalog(1), fakes.build_missing_grid)
        rec = state.records(db)[RecordKey("SSH", DAY0, "TPOSE")]
        assert rec.failure_class is FailureClass.CODE
        assert "returned nothing" in rec.reason

    def test_a_hang_is_timed_out_and_its_siblings_finish(self, cfg: Settings, db: state.Db) -> None:
        cfg = cfg.model_copy(update={"task_timeout": timedelta(seconds=1)})
        result = apply(cfg, [SPEC], catalog(1), fakes.build_hangs)
        rec = state.records(db)[RecordKey("SSH", DAY0, "TPOSE")]
        assert (rec.status, rec.failure_class) == (RecordStatus.FAILED, FailureClass.CODE)
        assert rec.reason == "timed out after 0:00:01"
        assert result.outcome == "failures"

    def test_sigkill_fails_one_task_and_the_rest_still_build(
        self, cfg: Settings, db: state.Db
    ) -> None:
        result = apply(cfg, [SPEC], catalog(4), fakes.SigkillOn(START))
        assert len(result.built) == 6
        killed = state.records(db)[RecordKey("SSH", DAY0, "ECCO_llc90")]
        assert (killed.status, killed.reason) == (RecordStatus.FAILED, "worker killed by SIGKILL")
        assert_built_records_match_store(cfg, db)

    def test_a_worker_that_exits_without_a_result(self, cfg: Settings, db: state.Db) -> None:
        apply(cfg, [SPEC], catalog(1), fakes.build_exits)
        rec = state.records(db)[RecordKey("SSH", DAY0, "TPOSE")]
        assert rec.reason == "worker exited with code 3 without a result"


class TestRetry:
    def test_a_failure_is_retried_on_the_next_run(self, cfg: Settings) -> None:
        apply(cfg, [SPEC], catalog(1), FailOn(DataError))
        assert len(apply(cfg, [SPEC], catalog(1), fakes.build_ok).built) == 2

    def test_quarantined_after_max_failures_until_the_fingerprint_changes(
        self, cfg: Settings, db: state.Db
    ) -> None:
        cfg = cfg.model_copy(update={"max_failures": 2})
        apply(cfg, [SPEC], catalog(1), FailOn(DataError))
        apply(cfg, [SPEC], catalog(1), FailOn(DataError))
        statuses = {r.status for r in state.records(db).values()}
        assert statuses == {RecordStatus.QUARANTINED}
        idle = apply(cfg, [SPEC], catalog(1), fakes.build_ok)
        assert (idle.plan.items, len(idle.plan.quarantined)) == ((), 2)
        revised = {"SSH": [fakes.granule("g0", START, revision="2")]}
        assert len(apply(cfg, [SPEC], revised, fakes.build_ok).built) == 2

    def test_a_dataset_is_stopped_when_half_its_tasks_fail(
        self, cfg: Settings, db: state.Db
    ) -> None:
        cfg = cfg.model_copy(update={"workers": 1, "stop_min_tasks": 4})
        other = replace(SPEC, name="SST")
        cat = {"SSH": daily_granules(10), "SST": daily_granules(10)}
        failing = FailOn(ProviderError, frozenset(START + timedelta(days=d) for d in (0, 1)))
        result = apply(cfg, [SPEC, other], cat, failing)
        assert result.stopped == ("SSH", "SST")
        assert result.outcome == "stopped"
        (event,) = state.events_for(db, "SSH")
        assert event.kind is EventKind.STOPPED
        assert event.reason == "2 of 4 tasks failed; latest was a provider failure"
        built_days = {k.step for k in result.built if k.dataset == "SSH"}
        assert len(built_days) == 2  # tasks 3 and 4; 5 to 10 were never started

    def test_below_the_minimum_attempts_a_dataset_is_never_stopped(self, cfg: Settings) -> None:
        result = apply(cfg, [SPEC], catalog(3), FailOn(ProviderError))
        assert result.stopped == ()


class TestHold:
    @pytest.fixture
    def cfg(self, cfg: Settings) -> Settings:
        return cfg.model_copy(update={"max_rebuild_share": 0.10})

    def rebuild_everything(self, cfg: Settings) -> list[FakeSpec]:
        apply(cfg, [SPEC], catalog(), fakes.build_ok)
        return [replace(SPEC, versions={"core": 2})]

    def test_a_large_rebuild_is_held_saved_and_leaves_state_untouched(
        self, cfg: Settings, db: state.Db
    ) -> None:
        specs = self.rebuild_everything(cfg)
        before, chunks = state.records(db), ChunkStore(cfg.store_dir).chunks()
        result = apply(cfg, specs, catalog(), fakes.build_ok)
        assert result.outcome == "held"
        assert [str(h) for h in result.held] == ["SSH: 6 of 6 Records would be rebuilt"]
        assert state.records(db) == before
        assert ChunkStore(cfg.store_dir).chunks().keys() == chunks.keys()
        assert (cfg.plans_dir / f"{result.run_id}.json").exists()
        assert state.get_run(db, result.run_id).outcome == "held"

    def test_an_approved_plan_is_applied(self, cfg: Settings, db: state.Db) -> None:
        specs = self.rebuild_everything(cfg)
        held = apply(cfg, specs, catalog(), fakes.build_ok)
        result = apply(cfg, specs, catalog(), fakes.build_ok, approve=held.run_id)
        assert (result.outcome, len(result.built)) == ("ok", 6)
        assert_built_records_match_store(cfg, db)

    def test_first_builds_listed_since_the_hold_do_not_void_the_approval(
        self, cfg: Settings, db: state.Db
    ) -> None:
        specs = self.rebuild_everything(cfg)
        held = apply(cfg, specs, catalog(), fakes.build_ok)
        result = apply(cfg, specs, catalog(4), fakes.build_ok, approve=held.run_id)
        assert (result.outcome, len(result.built)) == ("ok", 8)
        assert_built_records_match_store(cfg, db)

    def test_an_approved_plan_whose_rebuilds_have_since_changed_is_refused(
        self, cfg: Settings, db: state.Db
    ) -> None:
        specs = self.rebuild_everything(cfg)
        held = apply(cfg, specs, catalog(), fakes.build_ok)
        before = state.records(db)
        revised = {"SSH": [fakes.granule("g0", START, revision="2"), *daily_granules(3)[1:]]}
        with pytest.raises(PlanChanged, match=held.run_id):
            apply(cfg, specs, revised, fakes.build_ok, approve=held.run_id)
        assert state.records(db) == before
        assert state.runs(db)[0].outcome == "refused"


def test_chunks_hold_the_array_the_build_returned(cfg: Settings, db: state.Db) -> None:
    apply(cfg, [SPEC], catalog(1), fakes.build_ok)
    key = RecordKey("SSH", DAY0, "TPOSE")
    chunk = ChunkStore(cfg.store_dir).read(key)
    assert chunk is not None
    digest = state.records(db)[key].fingerprint.digest
    np.testing.assert_array_equal(chunk[1], np.full((2, 3), int(digest[:6], 16), np.float32))


def test_events_are_written_after_the_worker_reports(cfg: Settings) -> None:
    recorder = fakes.Recorder()
    apply(cfg, [FakeSpec(grids={"TPOSE": "h"})], catalog(1), fakes.build_ok, checkpoint=recorder)
    key = RecordKey("SSH", DAY0, "TPOSE")
    assert recorder.seen == [("before_event", key), ("after_event", key)]
