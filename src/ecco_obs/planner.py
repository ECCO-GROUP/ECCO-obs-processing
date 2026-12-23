"""Compare the fingerprint each Record should have with the one it has.

The planner reads only specs, the catalog, and current Record state, so it is cheap and pure.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Protocol

from ecco_obs.fingerprint import Fingerprint, Json, canonical, step_inputs_component
from ecco_obs.model import Cadence, Granule, RecordKey, Step, StepInputs
from ecco_obs.state import RecordState, RecordStatus


class DatasetSpec(Protocol):
    """What the planner needs from a Dataset's spec."""

    @property
    def name(self) -> str:
        """The Dataset."""

    @property
    def grids(self) -> Mapping[str, str]:
        """Each target Grid's name and the hash of its geometry and wet mask."""

    @property
    def numeric(self) -> dict[str, Json]:
        """The spec fields marked numeric."""

    @property
    def versions(self) -> Mapping[str, Json]:
        """Declared versions of the mapping core and each processing function used."""

    def step_inputs(self, granules: Sequence[Granule]) -> Iterable[StepInputs]:
        """Assemble the listed Granules into Step inputs, one per Step."""


def record_fingerprint(spec: DatasetSpec, inputs: StepInputs, grid_hash: str) -> Fingerprint:
    """Return the fingerprint a Record should have (ADR 0001).

    Dependencies enter with the first Dataset that has one (06), and the source-grid hash
    with mapping (03).
    """
    return Fingerprint.of(
        {
            "inputs": step_inputs_component(inputs),
            "spec": spec.numeric,
            "grid": grid_hash,
            "versions": dict(spec.versions),
        }
    )


class Action(StrEnum):
    """Why a Record is in the plan."""

    BUILD = "build"  # never planned before
    REBUILD = "rebuild"  # its recorded fingerprint no longer matches
    RETRY = "retry"  # fingerprint matches but it is not built: failed, waiting, or interrupted


@dataclass(frozen=True)
class PlanItem:
    """One Record to build, and what changed since it was last planned."""

    key: RecordKey
    action: Action
    expected: Fingerprint
    recorded: Fingerprint | None

    @property
    def diff(self) -> list[str]:
        """Names of the fingerprint components that changed."""
        return [] if self.recorded is None else self.recorded.diff(self.expected)


@dataclass(frozen=True)
class Plan:
    """The Records a run would build, and the count each Dataset should have in all.

    `inputs` holds the Step inputs to build from. It is left out of comparison and of the
    stored form, since the expected fingerprints already identify them.
    """

    items: tuple[PlanItem, ...]
    totals: Mapping[str, int]
    quarantined: tuple[RecordKey, ...] = ()
    inputs: Mapping[tuple[str, Step], StepInputs] = field(default_factory=dict, compare=False)

    def count(self, dataset: str, action: Action) -> int:
        """Count one Dataset's Records planned for one reason."""
        return sum(1 for i in self.items if i.key.dataset == dataset and i.action is action)

    def only(self, datasets: Collection[str]) -> Plan:
        """Return the part of the plan for the listed Datasets."""
        return Plan(
            tuple(i for i in self.items if i.key.dataset in datasets),
            {d: n for d, n in self.totals.items() if d in datasets},
            tuple(k for k in self.quarantined if k.dataset in datasets),
            {k: v for k, v in self.inputs.items() if k[0] in datasets},
        )

    def rebuilds(self) -> tuple[PlanItem, ...]:
        """Return the rebuild items: what a run-size hold is about, and so what approval covers."""
        return tuple(i for i in self.items if i.action is Action.REBUILD)

    def describe(self) -> str:
        """Plain-text summary: per Dataset, what will be built and which components changed."""
        lines = []
        for dataset, total in sorted(self.totals.items()):
            counts = Counter(i.action for i in self.items if i.key.dataset == dataset)
            quarantined = sum(1 for k in self.quarantined if k.dataset == dataset)
            parts = [f"{counts[a]} {a.value}" for a in Action if counts[a]]
            if quarantined:
                parts.append(f"{quarantined} quarantined, not retried")
            lines.append(f"{dataset}: {', '.join(parts) or 'nothing to do'} (of {total} Records)")
            changed = Counter(
                name
                for i in self.items
                if i.key.dataset == dataset and i.action is Action.REBUILD
                for name in i.diff
            )
            lines.extend(
                f"  {n} rebuilt because {name} changed" for name, n in sorted(changed.items())
            )
        return "\n".join(lines)

    def to_json(self) -> str:
        """Return the stored form."""
        items: list[Json] = [
            {
                "dataset": i.key.dataset,
                "cadence": i.key.step.cadence.value,
                "first_day": i.key.step.first_day.isoformat(),
                "grid": i.key.grid,
                "action": i.action.value,
                "expected": i.expected.components,
                "recorded": None if i.recorded is None else i.recorded.components,
                "diff": list(i.diff),
            }
            for i in self.items
        ]
        quarantined: list[Json] = [
            [k.dataset, k.step.cadence.value, k.step.first_day.isoformat(), k.grid]
            for k in self.quarantined
        ]
        return canonical({"items": items, "totals": dict(self.totals), "quarantined": quarantined})

    @classmethod
    def from_json(cls, text: str) -> Plan:
        """Inverse of to_json, without the Step inputs."""
        raw = json.loads(text)
        items = tuple(
            PlanItem(
                RecordKey(
                    i["dataset"],
                    Step(Cadence(i["cadence"]), date.fromisoformat(i["first_day"])),
                    i["grid"],
                ),
                Action(i["action"]),
                Fingerprint.of(i["expected"]),
                None if i["recorded"] is None else Fingerprint.of(i["recorded"]),
            )
            for i in raw["items"]
        )
        quarantined = tuple(
            RecordKey(d, Step(Cadence(c), date.fromisoformat(f)), g)
            for d, c, f, g in raw["quarantined"]
        )
        return cls(items, raw["totals"], quarantined)


def _action(rec: RecordState | None, expected: Fingerprint) -> Action | None:
    if rec is None:
        return Action.BUILD
    if rec.fingerprint != expected:
        # Covers a quarantined Record too: a fingerprint change is what clears a quarantine.
        return Action.REBUILD
    if rec.status in (RecordStatus.BUILT, RecordStatus.QUARANTINED):
        return None
    return Action.RETRY


def plan(
    specs: Sequence[DatasetSpec],
    catalog: Mapping[str, Sequence[Granule]],
    records: Mapping[RecordKey, RecordState],
) -> Plan:
    """Plan every (Dataset, Step, Grid) whose Record is missing, stale, or not yet built.

    `catalog` is each Dataset's current complete listing; a Dataset absent from it has no
    Granules. Records no longer backed by any Step inputs are left alone: withdrawal is
    discovery's to record (02).
    """
    names = [s.name for s in specs]
    if len(set(names)) != len(names):
        raise ValueError(f"Dataset named twice in specs: {sorted(names)}")
    items: list[PlanItem] = []
    quarantined: list[RecordKey] = []
    totals: dict[str, int] = {}
    inputs_by_step: dict[tuple[str, Step], StepInputs] = {}
    for spec in specs:
        totals[spec.name] = 0
        for inputs in spec.step_inputs(catalog.get(spec.name, ())):
            if (spec.name, inputs.step) in inputs_by_step:
                raise ValueError(f"{spec.name}: Step inputs for {inputs.step} assembled twice")
            inputs_by_step[spec.name, inputs.step] = inputs
            for grid, grid_hash in spec.grids.items():
                key = RecordKey(spec.name, inputs.step, grid)
                expected = record_fingerprint(spec, inputs, grid_hash)
                totals[spec.name] += 1
                rec = records.get(key)
                action = _action(rec, expected)
                if action is not None:
                    recorded = None if rec is None else rec.fingerprint
                    items.append(PlanItem(key, action, expected, recorded))
                elif rec is not None and rec.status is RecordStatus.QUARANTINED:
                    quarantined.append(key)
    items.sort(key=lambda i: i.key)
    planned = {(i.key.dataset, i.key.step) for i in items}
    return Plan(
        tuple(items),
        totals,
        tuple(sorted(quarantined)),
        {k: v for k, v in inputs_by_step.items() if k in planned},
    )


# Run-size hold


@dataclass(frozen=True)
class Hold:
    """A Dataset whose rebuilds exceed a run-size limit."""

    dataset: str
    rebuilds: int
    total: int

    def __str__(self) -> str:
        return f"{self.dataset}: {self.rebuilds} of {self.total} Records would be rebuilt"


def holds(plan: Plan, max_rebuilds: int, max_share: float) -> list[Hold]:
    """Datasets whose rebuilds are over either limit.

    Only rebuilds count. A first build or a retry at an unchanged fingerprint cannot come from
    a fingerprint bug, and holding them would stall every new Dataset.
    """
    found = []
    for dataset, total in sorted(plan.totals.items()):
        rebuilds = plan.count(dataset, Action.REBUILD)
        if rebuilds > max_rebuilds or (total and rebuilds / total > max_share):
            found.append(Hold(dataset, rebuilds, total))
    return found
