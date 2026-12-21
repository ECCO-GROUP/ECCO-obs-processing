from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import cast

from ecco_obs.model import StepInputs

type Json = bool | int | float | str | list[Json] | dict[str, Json] | None


def canonical(value: Json) -> str:
    """Serialise to one fixed string: sorted keys, no whitespace, finite floats only."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except ValueError as exc:
        raise ValueError(f"fingerprint values must be finite: {exc}") from None


@dataclass(frozen=True)
class Fingerprint:
    """Named components of everything that determines an output, and their combined digest.

    Components are stored separately so a changed fingerprint can say which part changed.
    """

    components: dict[str, Json]

    @classmethod
    def of(cls, components: dict[str, Json]) -> Fingerprint:
        """Build from components, copied so later changes to the argument have no effect."""
        return cls(cast(dict[str, Json], json.loads(canonical(components))))

    @property
    def digest(self) -> str:
        """SHA-256 of the canonical form."""
        return hashlib.sha256(canonical(self.components).encode()).hexdigest()

    def diff(self, other: Fingerprint) -> list[str]:
        """Names of the components that differ, including ones only one side has."""
        names = self.components.keys() | other.components.keys()
        return sorted(
            n
            for n in names
            if n not in self.components
            or n not in other.components
            or canonical(self.components[n]) != canonical(other.components[n])
        )

    def to_json(self) -> str:
        """Return the stored form."""
        return canonical({"components": self.components})

    @classmethod
    def from_json(cls, text: str) -> Fingerprint:
        """Inverse of to_json."""
        return cls.of(json.loads(text)["components"])


def step_inputs_component(inputs: StepInputs) -> Json:
    """Return the inputs component: the Step, and each entry's Granule, Selector, and Role.

    A Granule's URL, coverage, and checksum are left out; a moved file or a re-reported extent
    at the same revision is not new data.
    """
    entries: list[Json] = [
        {
            "provider": e.granule.provider,
            "collection": e.granule.collection,
            "granule": e.granule.id,
            "revision": e.granule.revision,
            "group": e.selector.group,
            "time_index": e.selector.time_index,
            "role": e.role,
        }
        for e in inputs.entries
    ]
    entries.sort(key=canonical)
    return {
        "cadence": inputs.step.cadence.value,
        "first_day": inputs.step.first_day.isoformat(),
        "entries": entries,
    }
