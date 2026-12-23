from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import NewType

Role = NewType("Role", str)


class RevisionTrust(StrEnum):
    """How far a provider's revision information can be believed."""

    PROVIDER_REVISION = "provider_revision"
    MODIFIED_TIME = "modified_time"
    NONE = "none"


class Cadence(StrEnum):
    """A Dataset's time axis: one Step per UTC day or per calendar month."""

    DAILY = "daily"
    MONTHLY = "monthly"


def _is_utc(value: datetime) -> bool:
    return value.utcoffset() == timedelta(0)


@dataclass(frozen=True, order=True)
class GranuleKey:
    """A Granule's identity across revisions."""

    provider: str
    collection: str
    id: str


@dataclass(frozen=True)
class Granule:
    """One file a provider serves, at one revision."""

    provider: str
    collection: str
    id: str
    revision: str
    revision_trust: RevisionTrust
    coverage_start: datetime
    coverage_end: datetime
    url: str
    checksum: str | None

    def __post_init__(self) -> None:
        if not (_is_utc(self.coverage_start) and _is_utc(self.coverage_end)):
            raise ValueError(f"Granule {self.id}: coverage must be UTC")
        if self.coverage_end < self.coverage_start:
            raise ValueError(f"Granule {self.id}: coverage ends before it starts")

    @property
    def key(self) -> GranuleKey:
        """Identity without the revision."""
        return GranuleKey(self.provider, self.collection, self.id)


@dataclass(frozen=True, order=True)
class Step:
    """One position on a Dataset's time axis, identified by its cadence and first day."""

    cadence: Cadence
    first_day: date

    def __post_init__(self) -> None:
        if self.cadence is Cadence.MONTHLY and self.first_day.day != 1:
            raise ValueError(f"a monthly Step starts on the first day, not {self.first_day}")

    @classmethod
    def day(cls, value: date) -> Step:
        """Return the daily Step for one UTC calendar day."""
        return cls(Cadence.DAILY, value)

    @classmethod
    def month(cls, year: int, month: int) -> Step:
        """Return the monthly Step for one calendar month."""
        return cls(Cadence.MONTHLY, date(year, month, 1))

    @property
    def start(self) -> datetime:
        """Inclusive UTC start."""
        return datetime.combine(self.first_day, time(), UTC)

    @property
    def end(self) -> datetime:
        """Exclusive UTC end, which is the next Step's start."""
        return self.next().start

    @property
    def center(self) -> datetime:
        """Midpoint of the bounds: noon for a day, mid-month for a month."""
        return self.start + (self.end - self.start) / 2

    def next(self) -> Step:
        """Return the following Step on the same axis."""
        if self.cadence is Cadence.DAILY:
            return Step.day(self.first_day + timedelta(days=1))
        year, month = divmod(self.first_day.year * 12 + self.first_day.month, 12)
        return Step.month(year, month + 1)


@dataclass(frozen=True)
class Selector:
    """Which part of a Granule belongs to a Step; all None means the whole file."""

    group: str | None = None
    time_index: int | None = None


@dataclass(frozen=True)
class StepInputsEntry:
    """One Granule, the part of it used, and what it is for."""

    granule: Granule
    selector: Selector
    role: Role


@dataclass(frozen=True)
class StepInputs:
    """Everything one Step of one Dataset is built from, shared by every Field and Grid."""

    step: Step
    entries: frozenset[StepInputsEntry]


@dataclass(frozen=True, order=True)
class RecordKey:
    """One Dataset's data on one Grid for one Step."""

    dataset: str
    step: Step
    grid: str


class FailureClass(StrEnum):
    """Why a build failed, which decides how it is retried and reported."""

    PROVIDER = "provider"
    DATA = "data"
    CODE = "code"


class ProviderError(Exception):
    """A provider could not be reached or refused us: timeouts, server errors, credentials."""


class DataError(Exception):
    """A Granule that will not open or fails a hard check."""
