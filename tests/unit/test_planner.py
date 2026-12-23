from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ecco_obs.fingerprint import Fingerprint
from ecco_obs.model import Granule, RecordKey, Step
from ecco_obs.planner import Action, Plan, PlanItem, holds, plan, record_fingerprint
from ecco_obs.state import RecordState, RecordStatus
from tests.fakes import START, Config, FakeSpec, daily_granules, granule

T = datetime(2026, 1, 5, tzinfo=UTC)
SPEC = FakeSpec()


def built(fp: Fingerprint, status: RecordStatus = RecordStatus.BUILT) -> RecordState:
    return RecordState(status, fp, fp if status is RecordStatus.BUILT else None, 0, None, "", T)


def apply_all(p: Plan, records: dict[RecordKey, RecordState]) -> dict[RecordKey, RecordState]:
    return records | {i.key: built(i.expected) for i in p.items}


def test_empty_state_plans_every_step_on_every_grid() -> None:
    p = plan([SPEC], {"SSH": daily_granules(3)}, {})
    assert len(p.items) == 6
    assert {i.action for i in p.items} == {Action.BUILD}
    assert p.totals == {"SSH": 6}
    assert set(p.inputs) == {("SSH", Step.day(START + timedelta(days=d))) for d in range(3)}


def test_a_dataset_absent_from_the_catalog_plans_nothing() -> None:
    p = plan([SPEC], {}, {})
    assert p.items == ()
    assert p.totals == {"SSH": 0}


def test_built_records_at_the_expected_fingerprint_are_not_planned() -> None:
    catalog = {"SSH": daily_granules(2)}
    p = plan([SPEC], catalog, {})
    assert plan([SPEC], catalog, apply_all(p, {})).items == ()


def test_a_descriptive_change_plans_nothing() -> None:
    catalog = {"SSH": daily_granules(2)}
    records = apply_all(plan([SPEC], catalog, {}), {})
    relabelled = replace(SPEC, config=Config(long_name="Sea surface height anomaly"))
    assert plan([relabelled], catalog, records).items == ()


def test_a_numeric_change_rebuilds_everything_and_names_the_spec() -> None:
    catalog = {"SSH": daily_granules(2)}
    records = apply_all(plan([SPEC], catalog, {}), {})
    rescaled = replace(SPEC, config=Config(scale=0.01))
    p = plan([rescaled], catalog, records)
    assert len(p.items) == 4
    assert {(i.action, tuple(i.diff)) for i in p.items} == {(Action.REBUILD, ("spec",))}


def test_a_grid_change_rebuilds_only_that_grid() -> None:
    catalog = {"SSH": daily_granules(2)}
    records = apply_all(plan([SPEC], catalog, {}), {})
    moved = replace(SPEC, grids={"ECCO_llc90": "h90-new-mask", "TPOSE": "htpose"})
    p = plan([moved], catalog, records)
    assert {(i.key.grid, tuple(i.diff)) for i in p.items} == {("ECCO_llc90", ("grid",))}


def test_a_version_bump_names_versions() -> None:
    catalog = {"SSH": daily_granules(1)}
    records = apply_all(plan([SPEC], catalog, {}), {})
    bumped = replace(SPEC, versions={"core": 2})
    assert {tuple(i.diff) for i in plan([bumped], catalog, records).items} == {("versions",)}


@pytest.mark.parametrize(
    "status", [RecordStatus.FAILED, RecordStatus.WAITING, RecordStatus.BUILDING]
)
def test_unbuilt_records_at_the_expected_fingerprint_are_retried(status: RecordStatus) -> None:
    catalog = {"SSH": daily_granules(1)}
    first = plan([SPEC], catalog, {})
    records = {i.key: built(i.expected, status) for i in first.items}
    p = plan([SPEC], catalog, records)
    assert {i.action for i in p.items} == {Action.RETRY}
    assert all(i.diff == [] for i in p.items)


def test_quarantined_records_are_listed_not_planned_until_the_fingerprint_changes() -> None:
    catalog = {"SSH": daily_granules(1)}
    first = plan([SPEC], catalog, {})
    records = {i.key: built(i.expected, RecordStatus.QUARANTINED) for i in first.items}
    p = plan([SPEC], catalog, records)
    assert p.items == ()
    assert set(p.quarantined) == set(records)
    revised = {"SSH": [granule("g0", START, revision="2")]}
    assert {i.action for i in plan([SPEC], revised, records).items} == {Action.REBUILD}


def test_dataset_names_must_be_unique() -> None:
    with pytest.raises(ValueError, match="named twice"):
        plan([SPEC, SPEC], {}, {})


def test_a_step_assembled_twice_is_refused() -> None:
    class Twice(FakeSpec):
        def step_inputs(self, granules):  # type: ignore[no-untyped-def]  # overriding a fake
            return [*super().step_inputs(granules)] * 2

    with pytest.raises(ValueError, match="assembled twice"):
        plan([Twice()], {"SSH": daily_granules(1)}, {})


def test_describe_counts_actions_and_changed_components() -> None:
    catalog = {"SSH": daily_granules(2)}
    records = apply_all(plan([SPEC], catalog, {}), {})
    one_more = {"SSH": daily_granules(3)}
    p = plan([replace(SPEC, versions={"core": 2})], one_more, records)
    assert p.describe() == (
        "SSH: 2 build, 4 rebuild (of 6 Records)\n  4 rebuilt because versions changed"
    )
    assert plan([SPEC], catalog, records).describe() == "SSH: nothing to do (of 4 Records)"


def test_describe_shows_quarantined() -> None:
    catalog = {"SSH": daily_granules(1)}
    first = plan([SPEC], catalog, {})
    records = {i.key: built(i.expected, RecordStatus.QUARANTINED) for i in first.items}
    assert "2 quarantined, not retried" in plan([SPEC], catalog, records).describe()


def test_round_trips_through_its_stored_form() -> None:
    catalog = {"SSH": daily_granules(2)}
    records = apply_all(plan([SPEC], {"SSH": daily_granules(1)}, {}), {})
    stale = {k: v for k, v in records.items() if k.grid == "TPOSE"}
    quarantined = {
        k: replace(v, status=RecordStatus.QUARANTINED) for k, v in records.items() if k not in stale
    }
    p = plan([replace(SPEC, versions={"core": 3})], catalog, quarantined | stale)
    assert Plan.from_json(p.to_json()) == p
    assert len({i.action for i in p.items}) == 2


def test_items_have_no_diff_on_a_first_build() -> None:
    item = PlanItem(
        RecordKey("SSH", Step.day(START), "TPOSE"), Action.BUILD, Fingerprint.of({}), None
    )
    assert item.diff == []


# Run-size hold


def plan_with(rebuilds: int, builds: int, total: int) -> Plan:
    key = RecordKey("SSH", Step.day(START), "TPOSE")
    fp, old = Fingerprint.of({"v": 2}), Fingerprint.of({"v": 1})
    items = [PlanItem(key, Action.REBUILD, fp, old)] * rebuilds
    items += [PlanItem(key, Action.BUILD, fp, None)] * builds
    return Plan(tuple(items), {"SSH": total})


@pytest.mark.parametrize(
    ("rebuilds", "total", "held"),
    [
        (500, 100_000, False),  # at the count limit
        (501, 100_000, True),  # one over
        (10, 100, False),  # exactly the share limit
        (11, 100, True),  # one over the share
    ],
)
def test_threshold_boundaries(rebuilds: int, total: int, held: bool) -> None:
    assert bool(holds(plan_with(rebuilds, 0, total), 500, 0.10)) is held


def test_first_builds_are_never_held() -> None:
    assert holds(plan_with(0, 100_000, 100_000), 500, 0.10) == []


def test_a_hold_names_the_dataset_and_counts() -> None:
    (hold,) = holds(plan_with(11, 0, 100), 500, 0.10)
    assert str(hold) == "SSH: 11 of 100 Records would be rebuilt"


def test_an_empty_dataset_is_never_held() -> None:
    assert holds(Plan((), {"SSH": 0}), 0, 0.0) == []


# Properties over generated catalogs and states

day_offsets = st.lists(st.integers(0, 30), min_size=0, max_size=8, unique=True)


@st.composite
def catalogs(draw: st.DrawFn) -> list[Granule]:
    return [
        granule(f"g{d}", START + timedelta(days=d), revision=draw(st.sampled_from("123")))
        for d in draw(day_offsets)
    ]


@st.composite
def states(draw: st.DrawFn, catalog: list[Granule]) -> dict[RecordKey, RecordState]:
    """Some Records built at the current catalog, some at an older revision, some failed."""
    records = {}
    for g in catalog:
        old = replace(g, revision=draw(st.sampled_from(["1", "2", "3", "old"])))
        for inputs in SPEC.step_inputs([old]):
            for grid, h in SPEC.grids.items():
                status = draw(st.sampled_from(RecordStatus))
                if draw(st.booleans()):
                    fp = record_fingerprint(SPEC, inputs, h)
                    records[RecordKey(SPEC.name, inputs.step, grid)] = built(fp, status)
    return records


@settings(max_examples=200)
@given(st.data())
def test_a_plan_applied_then_replanned_is_empty(data: st.DataObject) -> None:
    catalog = data.draw(catalogs())
    records = data.draw(states(catalog))
    p = plan([SPEC], {"SSH": catalog}, records)
    assert plan([SPEC], {"SSH": catalog}, apply_all(p, records)).items == ()


@settings(max_examples=200)
@given(st.data())
def test_no_record_whose_fingerprint_matches_and_is_built_is_planned(data: st.DataObject) -> None:
    catalog = data.draw(catalogs())
    records = data.draw(states(catalog))
    for item in plan([SPEC], {"SSH": catalog}, records).items:
        rec = records.get(item.key)
        assert (
            rec is None
            or rec.fingerprint != item.expected
            or rec.status
            not in (
                RecordStatus.BUILT,
                RecordStatus.QUARANTINED,
            )
        )


@settings(max_examples=200)
@given(st.data())
def test_a_revised_granule_plans_exactly_the_records_whose_inputs_include_it(
    data: st.DataObject,
) -> None:
    days = data.draw(st.lists(st.integers(0, 30), min_size=1, max_size=6, unique=True))
    # Mix daily Granules with multi-day ones, so one Granule can feed several Steps.
    catalog = [
        granule(f"g{d}", START + timedelta(days=d * 3), days=data.draw(st.integers(1, 3)))
        for d in days
    ]
    records = apply_all(plan([SPEC], {"SSH": catalog}, {}), {})
    target = data.draw(st.sampled_from(catalog))
    revised = [replace(g, revision="2") if g == target else g for g in catalog]
    p = plan([SPEC], {"SSH": revised}, records)
    steps_fed = {
        inputs.step
        for inputs in SPEC.step_inputs(catalog)
        if any(e.granule == target for e in inputs.entries)
    }
    assert {i.key for i in p.items} == {
        RecordKey("SSH", step, grid) for step in steps_fed for grid in SPEC.grids
    }
    assert {(i.action, tuple(i.diff)) for i in p.items} == {(Action.REBUILD, ("inputs",))}
