import json
import math
import random
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ecco_obs.fingerprint import Fingerprint, Json, canonical, step_inputs_component
from ecco_obs.model import (
    Granule,
    RevisionTrust,
    Role,
    Selector,
    Step,
    StepInputs,
    StepInputsEntry,
)

scalars = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text()
)
json_values: st.SearchStrategy[Json] = st.recursive(
    scalars,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(), inner, max_size=4),
    max_leaves=12,
)
components = st.dictionaries(st.text(min_size=1), json_values, min_size=1, max_size=5)


def shuffled(value: Json, rng: random.Random) -> Json:
    """Rebuild every dict with its keys in a random insertion order; lists keep their order."""
    if isinstance(value, dict):
        keys = list(value)
        rng.shuffle(keys)
        return {k: shuffled(value[k], rng) for k in keys}
    if isinstance(value, list):
        return [shuffled(v, rng) for v in value]
    return value


@given(components, st.randoms())
def test_dict_key_order_never_changes_the_digest(
    parts: dict[str, Json], rng: random.Random
) -> None:
    reordered = shuffled(parts, rng)
    assert isinstance(reordered, dict)
    assert Fingerprint.of(reordered).digest == Fingerprint.of(parts).digest


@given(components, st.data())
def test_changing_one_component_changes_the_digest_and_diff_names_it(
    parts: dict[str, Json], data: st.DataObject
) -> None:
    name = data.draw(st.sampled_from(sorted(parts)))
    new_value = data.draw(json_values.filter(lambda v: canonical(v) != canonical(parts[name])))
    changed = {**parts, name: new_value}
    old, new = Fingerprint.of(parts), Fingerprint.of(changed)
    assert old.digest != new.digest
    assert old.diff(new) == [name]


@given(components, st.text(min_size=1))
def test_diff_names_added_and_removed_components(parts: dict[str, Json], extra: str) -> None:
    if extra in parts:
        return
    old, new = Fingerprint.of(parts), Fingerprint.of({**parts, extra: None})
    assert old.diff(new) == [extra]
    assert new.diff(old) == [extra]


def test_diff_of_equal_fingerprints_is_empty() -> None:
    fp = Fingerprint.of({"a": 1, "b": [1, 2]})
    assert fp.diff(Fingerprint.of({"b": [1, 2], "a": 1})) == []


def test_list_order_is_significant() -> None:
    assert Fingerprint.of({"a": [1, 2]}).digest != Fingerprint.of({"a": [2, 1]}).digest


def test_types_are_not_conflated() -> None:
    digests = {Fingerprint.of({"a": v}).digest for v in (1, 1.0, "1", True)}
    assert len(digests) == 4


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_floats_are_refused(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        canonical({"a": value})


def test_values_outside_json_are_refused() -> None:
    with pytest.raises(TypeError):
        canonical({"a": {1, 2}})  # type: ignore[dict-item]  # the case under test


def test_round_trips_through_its_stored_form() -> None:
    fp = Fingerprint.of({"inputs": [1], "grid": "abc"})
    assert Fingerprint.from_json(fp.to_json()) == fp
    assert json.loads(fp.to_json()) == {"components": fp.components}


def granule(id_: str, revision: str = "1") -> Granule:
    return Granule(
        provider="podaac",
        collection="C1",
        id=id_,
        revision=revision,
        revision_trust=RevisionTrust.PROVIDER_REVISION,
        coverage_start=datetime(2024, 3, 5, tzinfo=UTC),
        coverage_end=datetime(2024, 3, 6, tzinfo=UTC),
        url=f"https://example.org/{id_}.nc",
        checksum=None,
    )


entries = st.lists(
    st.builds(
        StepInputsEntry,
        granule=st.builds(granule, st.sampled_from("abcd"), st.sampled_from("123")),
        selector=st.builds(
            Selector, st.none() | st.sampled_from(["g1", "g2"]), st.none() | st.integers(0, 3)
        ),
        role=st.sampled_from([Role("main"), Role("north"), Role("south")]),
    ),
    min_size=1,
    max_size=6,
    unique=True,
)


@given(entries, st.randoms())
def test_step_inputs_entry_order_never_changes_the_component(
    items: list[StepInputsEntry], rng: random.Random
) -> None:
    step = Step.day(date(2024, 3, 5))
    reordered = items[:]
    rng.shuffle(reordered)
    a = step_inputs_component(StepInputs(step, frozenset(items)))
    b = step_inputs_component(StepInputs(step, frozenset(reordered)))
    assert canonical(a) == canonical(b)


def test_step_inputs_component_ignores_url_and_coverage() -> None:
    """A Granule's identity is its id and revision; a moved URL is not new data."""
    step = Step.day(date(2024, 3, 5))
    g = granule("a")
    moved = replace(g, url="https://mirror.example.org/a.nc")
    entry = StepInputsEntry(g, Selector(), Role("main"))
    moved_entry = StepInputsEntry(moved, Selector(), Role("main"))
    assert canonical(step_inputs_component(StepInputs(step, frozenset([entry])))) == canonical(
        step_inputs_component(StepInputs(step, frozenset([moved_entry])))
    )


@pytest.mark.parametrize(
    "change",
    [
        {"revision": "2"},
        {"id": "b"},
        {"collection": "C2"},
        {"provider": "nsidc"},
    ],
)
def test_step_inputs_component_tracks_granule_identity(change: dict[str, str]) -> None:
    step = Step.day(date(2024, 3, 5))
    g = granule("a")
    other = replace(g, **change)  # type: ignore[arg-type]  # str values for str fields
    a = StepInputs(step, frozenset([StepInputsEntry(g, Selector(), Role("main"))]))
    b = StepInputs(step, frozenset([StepInputsEntry(other, Selector(), Role("main"))]))
    assert canonical(step_inputs_component(a)) != canonical(step_inputs_component(b))


def test_step_inputs_component_tracks_selector_role_and_step() -> None:
    g = granule("a")
    day = Step.day(date(2024, 3, 5))
    base = StepInputs(day, frozenset([StepInputsEntry(g, Selector(), Role("main"))]))
    variants = [
        StepInputs(day, frozenset([StepInputsEntry(g, Selector(time_index=0), Role("main"))])),
        StepInputs(day, frozenset([StepInputsEntry(g, Selector(), Role("north"))])),
        StepInputs(day.next(), frozenset([StepInputsEntry(g, Selector(), Role("main"))])),
    ]
    for v in variants:
        assert canonical(step_inputs_component(v)) != canonical(step_inputs_component(base))
