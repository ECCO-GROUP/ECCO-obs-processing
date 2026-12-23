"""Fake Datasets, Granules, and build functions shared by the tests.

Build functions and checkpoints run in spawned worker processes, so they live here at module
level where a child can import them by name.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
from pydantic import Field

from ecco_obs import apply as apply_mod
from ecco_obs.apply import BuildTask
from ecco_obs.discovery import CollectionRef
from ecco_obs.fingerprint import Json
from ecco_obs.model import (
    Granule,
    RecordKey,
    RevisionTrust,
    Role,
    Selector,
    Step,
    StepInputs,
    StepInputsEntry,
)
from ecco_obs.settings import Settings
from ecco_obs.spec import DESCRIPTIVE, NUMERIC, Spec, numeric_part

START = date(2024, 1, 1)


def granule(id_: str, first_day: date, revision: str = "1", days: int = 1) -> Granule:
    start = datetime.combine(first_day, datetime.min.time(), UTC)
    return Granule(
        provider="podaac",
        collection="C1",
        id=id_,
        revision=revision,
        revision_trust=RevisionTrust.PROVIDER_REVISION,
        coverage_start=start,
        coverage_end=start + timedelta(days=days),
        url=f"https://example.org/{id_}.nc",
        checksum=None,
    )


def daily_granules(n: int, start: date = START) -> list[Granule]:
    return [granule(f"g{i}", start + timedelta(days=i)) for i in range(n)]


class Config(Spec):
    scale: float = Field(default=1.0, json_schema_extra=NUMERIC)
    long_name: str = Field(default="Sea level", json_schema_extra=DESCRIPTIVE)


@dataclass(frozen=True)
class FakeSpec:
    """A daily Dataset whose Steps are the UTC days each Granule covers."""

    name: str = "SSH"
    grids: Mapping[str, str] = field(
        default_factory=lambda: {"ECCO_llc90": "h90", "TPOSE": "htpose"}
    )
    config: Config = field(default_factory=Config)
    versions: Mapping[str, Json] = field(default_factory=lambda: {"core": 1})
    collections: Sequence[CollectionRef] = (CollectionRef("podaac", "C1"),)

    @property
    def numeric(self) -> dict[str, Json]:
        return numeric_part(self.config)

    def step_inputs(self, granules: Sequence[Granule]) -> Iterable[StepInputs]:
        by_step: defaultdict[Step, set[StepInputsEntry]] = defaultdict(set)
        for g in granules:
            days = (g.coverage_end - g.coverage_start).days
            for i in range(days):
                step = Step.day((g.coverage_start + timedelta(days=i)).date())
                selector = Selector(time_index=i) if days > 1 else Selector()
                by_step[step].add(StepInputsEntry(g, selector, Role("main")))
        return [StepInputs(step, frozenset(entries)) for step, entries in by_step.items()]


def settings(tmp: Path, **changes: object) -> Settings:
    values: dict[str, object] = {
        "db_path": tmp / "state.db",
        "store_dir": tmp / "store",
        "plans_dir": tmp / "plans",
        "cache_dir": tmp / "cache",
        "workers": 2,
        "task_timeout": timedelta(seconds=30),
        # Fake Datasets are a few Records, so any rebuild is a large share; tests of the
        # hold set the limit themselves.
        "max_rebuild_share": 1.0,
    }
    return Settings.model_validate(values | changes)


# Build functions


def value_of(task: BuildTask, grid: str) -> np.ndarray:
    """A small array that differs whenever the Record's fingerprint does."""
    fp = dict(task.records)[grid]
    return np.full((2, 3), int(fp.digest[:6], 16), dtype=np.float32)


def build_ok(task: BuildTask) -> dict[str, np.ndarray]:
    return {grid: value_of(task, grid) for grid, _ in task.records}


def build_missing_grid(task: BuildTask) -> dict[str, np.ndarray]:
    return {}


def build_hangs(task: BuildTask) -> dict[str, np.ndarray]:
    time.sleep(60)
    return build_ok(task)  # pragma: no cover  # killed at its deadline first


def build_exits(task: BuildTask) -> dict[str, np.ndarray]:
    sys.exit(3)


@dataclass(frozen=True)
class FailOn:
    """Raise for the listed days (or every day if none are listed), build the rest."""

    error: type[BaseException]
    days: frozenset[date] | None = None

    def __call__(self, task: BuildTask) -> dict[str, np.ndarray]:
        if self.days is None or task.step.first_day in self.days:
            raise self.error(f"cannot build {task.step.first_day}")
        return build_ok(task)


@dataclass(frozen=True)
class SigkillOn:
    """Kill the worker on one day, as the kernel's OOM killer would."""

    day: date

    def __call__(self, task: BuildTask) -> dict[str, np.ndarray]:
        if task.step.first_day == self.day:
            os.kill(os.getpid(), signal.SIGKILL)
        return build_ok(task)


def build_leaves_a_thread(task: BuildTask) -> dict[str, np.ndarray]:
    """Build, but leave a non-daemon thread that keeps the worker from exiting."""
    threading.Thread(target=time.sleep, args=(60,)).start()
    return build_ok(task)


@dataclass(frozen=True)
class WaitFor:
    """Block until a file exists, so a test can hold a run open."""

    path: Path

    def __call__(self, task: BuildTask) -> dict[str, np.ndarray]:
        deadline = time.monotonic() + 30
        while not self.path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return build_ok(task)


# Crash harness


@dataclass(frozen=True)
class KillAt:
    """Checkpoint that kills the whole run, apply process and workers, at one named point.

    The apply process makes itself a process group leader, so the group ID is its PID.
    `outside` is the test process's group, which must never be the one killed.
    """

    name: str
    key: RecordKey
    outside: int

    def __call__(self, name: str, key: RecordKey) -> None:
        if (name, key) != (self.name, self.key):
            return
        leader = os.getpgrp()
        if leader == self.outside:  # pragma: no cover  # a harness bug; never kill pytest
            raise RuntimeError("refusing to kill the test runner's process group")
        # On macOS a killpg sent from a worker does not reach the leader, so kill it by PID
        # first; the group kill then takes the caller and any other workers.
        os.kill(leader, signal.SIGKILL)
        os.killpg(leader, signal.SIGKILL)


def run_killed(
    cfg: Settings, specs: list[FakeSpec], catalog: dict[str, list[Granule]], kill: KillAt
) -> None:
    """Target of the crash harness's apply process."""
    os.setpgrp()
    apply_mod.apply(cfg, specs, catalog, build_ok, checkpoint=kill)


def run_waiting(
    cfg: Settings, specs: list[FakeSpec], catalog: dict[str, list[Granule]], flag: Path
) -> None:
    """Target that holds the lock until flag exists."""
    apply_mod.apply(cfg, specs, catalog, WaitFor(flag))


@dataclass
class Recorder:
    """Checkpoint that records the points it passes. Calls made in a worker are not seen."""

    seen: list[tuple[str, RecordKey]] = field(default_factory=list)

    def __call__(self, name: str, key: RecordKey) -> None:
        self.seen.append((name, key))


def interrupt_before_event(name: str, key: RecordKey) -> None:
    """Checkpoint that acts as Ctrl-C in the apply process once a worker has reported."""
    if name == "before_event":
        raise KeyboardInterrupt


@dataclass
class Clock:
    """A settable clock."""

    now: datetime = datetime(2026, 1, 5, 6, 17, tzinfo=UTC)
    calls: list[datetime] = field(default_factory=list)

    def __call__(self) -> datetime:
        self.calls.append(self.now)
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by
