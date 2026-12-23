"""A run killed at any point, then rerun, ends in the same state as a run never killed.

Each case kills the apply process and its workers together at one named checkpoint, checks
that every Record marked built still has its chunk, reruns, and compares the database and
store with a clean run from the same starting state. Starting from built Records as well as
from empty exercises the rebuild path, where a chunk is replaced while the database still has
the old one recorded.

The kill lands on the second Grid of the middle task: the task before it has finished, the
one after has not started, and the same task's first Grid is already renamed or recorded.
"""

import multiprocessing
import os
import shutil
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from ecco_obs import state
from ecco_obs.apply import apply
from ecco_obs.model import RecordKey, Step
from ecco_obs.settings import Settings
from ecco_obs.store import ChunkStore
from tests import fakes
from tests.fakes import START, FakeSpec, KillAt, daily_granules

V1 = FakeSpec()
V2 = replace(V1, versions={"core": 2})
CATALOG = {"SSH": daily_granules(3)}
MID = RecordKey("SSH", Step.day(START + timedelta(days=1)), "TPOSE")

CHECKPOINTS = ["before_rename", "after_rename", "before_event", "after_event"]
STARTS = ["from-empty", "rebuild"]

type Snapshot = tuple[dict[RecordKey, object], dict[Path, tuple[str, object]]]


def settings(root: Path) -> Settings:
    # One worker, so the order of tasks and therefore of checkpoints is fixed.
    return fakes.settings(root, workers=1)


@pytest.fixture(scope="module")
def starts(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Each starting state, built once and copied per case."""
    roots = {}
    for name in STARTS:
        root = tmp_path_factory.mktemp(name)
        state.upgrade(settings(root).db_path)
        if name == "rebuild":
            apply(settings(root), [V1], CATALOG, fakes.build_ok)
        roots[name] = root
    return roots


@pytest.fixture(scope="module")
def clean(starts: dict[str, Path], tmp_path_factory: pytest.TempPathFactory) -> dict[str, Snapshot]:
    """The state a run never killed ends in, from each start."""
    snapshots = {}
    for name, start in starts.items():
        root = tmp_path_factory.mktemp(f"clean-{name}") / "run"
        shutil.copytree(start, root)
        apply(settings(root), [V2], CATALOG, fakes.build_ok)
        snapshots[name] = snapshot(settings(root))
    return snapshots


def snapshot(cfg: Settings) -> Snapshot:
    db = state.connect(cfg.db_path)
    try:
        records: dict[RecordKey, object] = {
            k: (r.status, r.fingerprint, r.built, r.failures, r.failure_class, r.reason)
            for k, r in state.records(db).items()
        }
    finally:
        db.close()
    store = ChunkStore(cfg.store_dir)
    chunks: dict[Path, tuple[str, object]] = {
        p: (d, np.asarray(a).tolist()) for p, (d, a) in store.chunks().items()
    }
    leftovers = list(cfg.store_dir.rglob("*.tmp"))
    assert leftovers == [], leftovers
    return records, chunks


def assert_built_records_have_their_chunks(cfg: Settings) -> None:
    db = state.connect(cfg.db_path)
    try:
        built = {
            k: r.fingerprint.digest
            for k, r in state.records(db).items()
            if r.status is state.RecordStatus.BUILT
        }
    finally:
        db.close()
    store = ChunkStore(cfg.store_dir)
    for key, digest in built.items():
        chunk = store.read(key)
        assert chunk is not None, key
        assert chunk[0] == digest, key


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_killed_then_rerun_matches_a_clean_run(
    starts: dict[str, Path],
    clean: dict[str, Snapshot],
    tmp_path: Path,
    checkpoint: str,
    start: str,
) -> None:
    root = tmp_path / "run"
    shutil.copytree(starts[start], root)
    cfg = settings(root)

    ctx = multiprocessing.get_context("spawn")
    kill = KillAt(checkpoint, MID, os.getpgrp())
    p = ctx.Process(target=fakes.run_killed, args=(cfg, [V2], CATALOG, kill))
    p.start()
    p.join(60)
    assert p.exitcode == -9, "the checkpoint was never reached"

    assert_built_records_have_their_chunks(cfg)
    apply(cfg, [V2], CATALOG, fakes.build_ok)
    assert snapshot(cfg) == clean[start]
