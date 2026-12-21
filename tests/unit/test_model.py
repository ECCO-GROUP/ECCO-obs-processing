import random
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from ecco_obs.model import (
    Cadence,
    Granule,
    GranuleKey,
    RevisionTrust,
    Role,
    Selector,
    Step,
    StepInputs,
    StepInputsEntry,
)


def utc(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


def granule(id_: str = "g1", revision: str = "1") -> Granule:
    return Granule(
        provider="podaac",
        collection="C1",
        id=id_,
        revision=revision,
        revision_trust=RevisionTrust.PROVIDER_REVISION,
        coverage_start=utc(2024, 3, 5),
        coverage_end=utc(2024, 3, 6),
        url=f"https://example.org/{id_}.nc",
        checksum=None,
    )


class TestDailyStep:
    def test_bounds_are_the_utc_day(self) -> None:
        step = Step.day(date(2024, 3, 5))
        assert step.start == utc(2024, 3, 5)
        assert step.end == utc(2024, 3, 6)

    def test_center_is_noon(self) -> None:
        assert Step.day(date(2024, 3, 5)).center == utc(2024, 3, 5, 12)

    def test_next_crosses_leap_day(self) -> None:
        assert Step.day(date(2024, 2, 28)).next() == Step.day(date(2024, 2, 29))
        assert Step.day(date(2024, 2, 29)).next() == Step.day(date(2024, 3, 1))
        assert Step.day(date(2023, 2, 28)).next() == Step.day(date(2023, 3, 1))

    def test_next_crosses_year(self) -> None:
        assert Step.day(date(2024, 12, 31)).next() == Step.day(date(2025, 1, 1))


class TestMonthlyStep:
    def test_bounds_are_the_calendar_month(self) -> None:
        step = Step.month(2024, 4)
        assert step.start == utc(2024, 4, 1)
        assert step.end == utc(2024, 5, 1)

    def test_december_ends_at_new_year(self) -> None:
        assert Step.month(2024, 12).end == utc(2025, 1, 1)

    def test_center_of_february_in_a_common_year(self) -> None:
        assert Step.month(2023, 2).center == utc(2023, 2, 15)

    def test_center_of_february_in_a_leap_year(self) -> None:
        assert Step.month(2024, 2).center == utc(2024, 2, 15, 12)

    def test_center_of_a_31_day_month(self) -> None:
        assert Step.month(2024, 1).center == utc(2024, 1, 16, 12)

    def test_next_crosses_year(self) -> None:
        assert Step.month(2024, 12).next() == Step.month(2025, 1)

    def test_start_must_be_first_of_month(self) -> None:
        with pytest.raises(ValueError, match="first day"):
            Step(Cadence.MONTHLY, date(2024, 4, 2))


def test_day_and_month_steps_on_the_same_date_differ() -> None:
    assert Step.day(date(2024, 4, 1)) != Step.month(2024, 4)


class TestGranule:
    def test_coverage_must_be_timezone_aware(self) -> None:
        with pytest.raises(ValueError, match="UTC"):
            Granule(
                provider="p",
                collection="c",
                id="g",
                revision="1",
                revision_trust=RevisionTrust.NONE,
                coverage_start=datetime(2024, 1, 1),  # noqa: DTZ001  # the case under test
                coverage_end=utc(2024, 1, 2),
                url="u",
                checksum=None,
            )

    def test_coverage_must_be_utc(self) -> None:
        with pytest.raises(ValueError, match="UTC"):
            Granule(
                provider="p",
                collection="c",
                id="g",
                revision="1",
                revision_trust=RevisionTrust.NONE,
                coverage_start=utc(2024, 1, 1),
                coverage_end=datetime(2024, 1, 2, tzinfo=timezone(timedelta(hours=1))),
                url="u",
                checksum=None,
            )

    def test_coverage_must_not_end_before_it_starts(self) -> None:
        with pytest.raises(ValueError, match="ends before"):
            Granule(
                provider="p",
                collection="c",
                id="g",
                revision="1",
                revision_trust=RevisionTrust.NONE,
                coverage_start=utc(2024, 1, 2),
                coverage_end=utc(2024, 1, 1),
                url="u",
                checksum=None,
            )

    def test_instant_coverage_is_allowed(self) -> None:
        g = granule()
        assert replace(g, coverage_end=g.coverage_start).coverage_end == g.coverage_start


class TestStepInputs:
    def entries(self) -> list[StepInputsEntry]:
        return [
            StepInputsEntry(granule("n"), Selector(), Role("north")),
            StepInputsEntry(granule("s"), Selector(), Role("south")),
            StepInputsEntry(granule("m"), Selector(group="g", time_index=4), Role("main")),
        ]

    def test_equality_and_hash_ignore_entry_order(self) -> None:
        step = Step.day(date(2024, 3, 5))
        entries = self.entries()
        shuffled = entries[:]
        random.Random(0).shuffle(shuffled)
        a = StepInputs(step, frozenset(entries))
        b = StepInputs(step, frozenset(reversed(shuffled)))
        assert a == b
        assert hash(a) == hash(b)

    def test_a_revised_granule_changes_the_inputs(self) -> None:
        step = Step.day(date(2024, 3, 5))
        entry = StepInputsEntry(granule(revision="1"), Selector(), Role("main"))
        revised = StepInputsEntry(granule(revision="2"), Selector(), Role("main"))
        assert StepInputs(step, frozenset([entry])) != StepInputs(step, frozenset([revised]))


def test_granule_key_ignores_revision() -> None:
    assert (
        granule(revision="1").key == granule(revision="2").key == GranuleKey("podaac", "C1", "g1")
    )
