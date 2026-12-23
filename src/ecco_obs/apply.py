"""Apply a plan: build each (Dataset, Step) in its own process, record results in this one.

Workers never touch the database (ADR 0002). Each writes its chunks via temporary file and
rename and reports back; this process records an event only after the rename, so a Record
marked built always has its chunk in place.
"""

from __future__ import annotations

import fcntl
import multiprocessing
import os
import signal
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from multiprocessing.connection import Connection, wait
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import IO, Any

import numpy.typing as npt

from ecco_obs import state
from ecco_obs.fingerprint import Fingerprint
from ecco_obs.model import (
    DataError,
    FailureClass,
    Granule,
    ProviderError,
    RecordKey,
    Step,
    StepInputs,
)
from ecco_obs.planner import DatasetSpec, Hold, Plan, PlanItem, holds, plan
from ecco_obs.settings import Settings
from ecco_obs.state import Db, RecordStatus
from ecco_obs.store import ChunkStore


@dataclass(frozen=True)
class BuildTask:
    """One Dataset's Step, to be built on each of the listed Grids at its fingerprint."""

    dataset: str
    step: Step
    inputs: StepInputs
    records: tuple[tuple[str, Fingerprint], ...]


type Build = Callable[[BuildTask], Mapping[str, npt.ArrayLike]]

# Called with a point's name and the Record it concerns. Tests use it to kill a run at that
# point; production passes nothing. Names: before_rename and after_rename in the worker,
# before_event and after_event in this process.
type Checkpoint = Callable[[str, RecordKey], None]

# Seconds a worker gets to exit after sending its result.
_EXIT_GRACE = 10.0


class LockHeld(Exception):
    """Another run holds the lock."""


class PlanChanged(Exception):
    """An approved plan no longer matches what the planner would do now."""


@dataclass(frozen=True)
class RunResult:
    """What one apply run did."""

    run_id: str
    outcome: str
    plan: Plan
    held: tuple[Hold, ...] = ()
    built: tuple[RecordKey, ...] = ()
    failed: tuple[RecordKey, ...] = ()
    stopped: tuple[str, ...] = ()


# Lock


class _Lock:
    """An exclusive lock on a file holding the PID and run ID of its holder.

    flock, not the file's existence, is the lock: the kernel releases it when the holder dies,
    however it dies, so a killed run never leaves a lock that needs clearing by hand.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file: IO[str] = path.open("a+")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._file.seek(0)
            holder = self._file.read().strip() or "a starting run"
            self._file.close()
            raise LockHeld(f"{path} is held by {holder}") from None

    def describe(self, run_id: str) -> None:
        self._file.truncate(0)
        self._file.write(f"pid {os.getpid()} run {run_id}\n")
        self._file.flush()

    def release(self) -> None:
        self._file.truncate(0)
        self._file.close()


# Worker


def _classify(exc: Exception) -> FailureClass:
    if isinstance(exc, ProviderError):
        return FailureClass.PROVIDER
    if isinstance(exc, DataError):
        return FailureClass.DATA
    return FailureClass.CODE


def _build_chunks(
    build: Build, task: BuildTask, store: ChunkStore, checkpoint: Checkpoint | None
) -> None:
    arrays = build(task)
    missing = [grid for grid, _ in task.records if grid not in arrays]
    if missing:
        raise RuntimeError(f"build returned nothing for {missing}")
    keys = [(RecordKey(task.dataset, task.step, grid), fp) for grid, fp in task.records]
    temps = [(key, store.write_temp(key, fp.digest, arrays[key.grid])) for key, fp in keys]
    for key, tmp in temps:
        if checkpoint:
            checkpoint("before_rename", key)
        store.commit(key, tmp)
        if checkpoint:
            checkpoint("after_rename", key)


def _work(
    build: Build,
    task: BuildTask,
    store_dir: Path,
    conn: Connection,
    checkpoint: Checkpoint | None,
) -> None:
    """Entry point of a worker process; sends one result and exits."""
    try:
        _build_chunks(build, task, ChunkStore(store_dir), checkpoint)
    except Exception as exc:  # noqa: BLE001  # any build error is a recorded failure, classed code by default
        conn.send(("failed", _classify(exc).value, f"{type(exc).__name__}: {exc}"))
    else:
        conn.send(("built",))
    finally:
        conn.close()


# Parent


@dataclass
class _Running:
    task: BuildTask
    process: BaseProcess
    deadline: float


@dataclass
class _Tally:
    attempted: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))
    failed: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))
    last_failure: dict[str, FailureClass] = field(default_factory=dict)


def _tasks(p: Plan) -> list[BuildTask]:
    grouped: defaultdict[tuple[str, Step], list[PlanItem]] = defaultdict(list)
    for item in p.items:
        grouped[item.key.dataset, item.key.step].append(item)
    return [
        BuildTask(
            dataset, step, p.inputs[dataset, step], tuple((i.key.grid, i.expected) for i in items)
        )
        for (dataset, step), items in sorted(grouped.items())
    ]


class _Applier:
    def __init__(
        self,
        cfg: Settings,
        db: Db,
        run_id: str,
        build: Build,
        checkpoint: Checkpoint | None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.run_id = run_id
        self.build = build
        self.checkpoint = checkpoint
        self.ctx = multiprocessing.get_context("spawn")
        self.running: dict[Connection, _Running] = {}
        self.tally = _Tally()
        self.stopped: list[str] = []
        self.built: list[RecordKey] = []
        self.failed: list[RecordKey] = []

    def run(self, queue: list[BuildTask]) -> None:
        queue = list(reversed(queue))
        try:
            while queue or self.running:
                while queue and len(self.running) < self.cfg.workers:
                    task = queue.pop()
                    if task.dataset not in self.stopped:
                        self._start(task)
                if self.running:
                    self._collect()
        finally:
            for r in self.running.values():  # pragma: no cover  # only on an exception above
                r.process.kill()
                r.process.join()

    def _start(self, task: BuildTask) -> None:
        for grid, fp in task.records:
            key = RecordKey(task.dataset, task.step, grid)
            rec = state.record(self.db, key)
            if rec is not None and rec.status is RecordStatus.BUILT:
                state.record_started(self.db, self.run_id, key, fp)
        recv, send = self.ctx.Pipe(duplex=False)
        process = self.ctx.Process(
            target=_work,
            args=(self.build, task, self.cfg.store_dir, send, self.checkpoint),
            daemon=True,
        )
        process.start()
        send.close()
        deadline = time.monotonic() + self.cfg.task_timeout.total_seconds()
        self.running[recv] = _Running(task, process, deadline)

    def _collect(self) -> None:
        nearest = min(r.deadline for r in self.running.values())
        ready = wait(list(self.running), timeout=max(0.0, nearest - time.monotonic()))
        for conn in ready:
            assert isinstance(conn, Connection)
            r = self.running.pop(conn)
            try:
                message: tuple[Any, ...] = conn.recv()
            except EOFError:
                _reap(r.process)
                message = ("failed", FailureClass.CODE.value, _death(r.process.exitcode))
            else:
                _reap(r.process)
            conn.close()
            self._finish(r.task, message)
        now = time.monotonic()
        for conn, r in list(self.running.items()):
            if now >= r.deadline:
                del self.running[conn]
                r.process.kill()
                r.process.join()
                conn.close()
                reason = f"timed out after {self.cfg.task_timeout}"
                self._finish(r.task, ("failed", FailureClass.CODE.value, reason))

    def _finish(self, task: BuildTask, message: tuple[Any, ...]) -> None:
        self.tally.attempted[task.dataset] += 1
        keys = [(RecordKey(task.dataset, task.step, grid), fp) for grid, fp in task.records]
        if message[0] == "built":
            for key, fp in keys:
                if self.checkpoint:
                    self.checkpoint("before_event", key)
                state.record_built(self.db, self.run_id, key, fp)
                self.built.append(key)
                if self.checkpoint:
                    self.checkpoint("after_event", key)
        else:
            self._failed(task, keys, FailureClass(message[1]), message[2])
        self._maybe_stop(task.dataset)

    def _failed(
        self,
        task: BuildTask,
        keys: list[tuple[RecordKey, Fingerprint]],
        failure_class: FailureClass,
        reason: str,
    ) -> None:
        self.tally.failed[task.dataset] += 1
        self.tally.last_failure[task.dataset] = failure_class
        for key, fp in keys:
            state.record_failed(self.db, self.run_id, key, fp, failure_class, reason)
            self.failed.append(key)
            rec = state.record(self.db, key)
            if rec is not None and rec.failures >= self.cfg.max_failures:
                state.record_quarantined(
                    self.db, self.run_id, key, f"failed {rec.failures} times at this fingerprint"
                )

    def _maybe_stop(self, dataset: str) -> None:
        attempted, failed = self.tally.attempted[dataset], self.tally.failed[dataset]
        if (
            dataset in self.stopped
            or attempted < self.cfg.stop_min_tasks
            or failed < self.cfg.stop_share * attempted
        ):
            return
        failure_class = self.tally.last_failure[dataset].value
        self.stopped.append(dataset)
        state.dataset_stopped(
            self.db,
            self.run_id,
            dataset,
            f"{failed} of {attempted} tasks failed; latest was a {failure_class} failure",
            {"attempted": attempted, "failed": failed, "failure_class": failure_class},
        )


def _reap(process: BaseProcess) -> None:
    """Wait briefly for a worker that has reported, then kill it.

    Its result is already in, but a build can leave a thread or exit hook that keeps the process
    alive, and an unbounded join would stall every other task behind it.
    """
    process.join(_EXIT_GRACE)
    if process.is_alive():
        process.kill()
        process.join()


def _death(exitcode: int | None) -> str:
    if exitcode is not None and exitcode < 0:
        return f"worker killed by {signal.Signals(-exitcode).name}"
    return f"worker exited with code {exitcode} without a result"


def _saved_plan(cfg: Settings, run_id: str) -> Path:
    return cfg.plans_dir / f"{run_id}.json"


def apply(
    cfg: Settings,
    specs: Sequence[DatasetSpec],
    catalog: Mapping[str, Sequence[Granule]],
    build: Build,
    *,
    approve: str | None = None,
    checkpoint: Checkpoint | None = None,
    clock: Callable[[], datetime] | None = None,
) -> RunResult:
    """Plan, then build every Dataset in the plan that no run-size limit holds.

    Held Datasets are saved as a plan named by this run's ID, and the run's outcome is held.

    approve is the run ID of a held plan to apply. The plan is made again and the run refused
    if the held Datasets' rebuilds differ from the ones saved, since approval was given for
    those rebuilds and not for whatever has changed since. First builds and retries listed
    since the hold go ahead: they are never held, so the approval was not about them.
    """
    lock = _Lock(cfg.lock_path)
    try:
        db = state.connect(cfg.db_path) if clock is None else state.connect(cfg.db_path, clock)
        try:
            return _apply(cfg, db, lock, specs, catalog, build, approve, checkpoint)
        finally:
            db.close()
    finally:
        lock.release()


def _apply(
    cfg: Settings,
    db: Db,
    lock: _Lock,
    specs: Sequence[DatasetSpec],
    catalog: Mapping[str, Sequence[Granule]],
    build: Build,
    approve: str | None,
    checkpoint: Checkpoint | None,
) -> RunResult:
    run_id = state.start_run(db)
    try:
        result = _run(cfg, db, lock, run_id, specs, catalog, build, approve, checkpoint)
    except PlanChanged:
        state.finish_run(db, run_id, "refused")
        raise
    except BaseException:
        # Includes KeyboardInterrupt, so status never shows a dead run as still running.
        state.finish_run(db, run_id, "error")
        raise
    state.finish_run(db, run_id, result.outcome)
    return result


def _run(
    cfg: Settings,
    db: Db,
    lock: _Lock,
    run_id: str,
    specs: Sequence[DatasetSpec],
    catalog: Mapping[str, Sequence[Granule]],
    build: Build,
    approve: str | None,
    checkpoint: Checkpoint | None,
) -> RunResult:
    lock.describe(run_id)
    store = ChunkStore(cfg.store_dir)
    store.remove_temporaries()
    p = plan(specs, catalog, state.records(db))

    approved: set[str] = set()
    if approve is not None:
        saved = Plan.from_json(_saved_plan(cfg, approve).read_text())
        approved = set(saved.totals)
        if saved.rebuilds() != p.only(approved).rebuilds():
            raise PlanChanged(
                f"the plan held by run {approve} has changed since; review the new plan"
            )

    # A hold covers only its own Datasets, so one large rebuild never delays the others.
    unapproved = p.only(set(p.totals) - approved)
    held = holds(unapproved, cfg.max_rebuilds, cfg.max_rebuild_share)
    held_datasets = {h.dataset for h in held}
    if held:
        cfg.plans_dir.mkdir(parents=True, exist_ok=True)
        _saved_plan(cfg, run_id).write_text(p.only(held_datasets).to_json())

    applier = _Applier(cfg, db, run_id, build, checkpoint)
    applier.run(_tasks(p.only(set(p.totals) - held_datasets)))
    if held:
        outcome = "held"
    elif applier.stopped:
        outcome = "stopped"
    elif applier.failed:
        outcome = "failures"
    else:
        outcome = "ok"
    return RunResult(
        run_id,
        outcome,
        p,
        held=tuple(held),
        built=tuple(applier.built),
        failed=tuple(applier.failed),
        stopped=tuple(applier.stopped),
    )
