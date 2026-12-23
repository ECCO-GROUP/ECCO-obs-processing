"""What a provider says about a collection's files, before anything is downloaded.

Built for the weakest provider: an HTML or THREDDS listing gives a URL, a modified time, and
perhaps a size. Anything else an entry carries is a bonus that saves a probe (ADR 0007).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from ecco_obs.model import FailureClass, RevisionTrust

# An algorithm name and lowercase hex digest, so a provider switching algorithm cannot collide
# with an old revision.
_CHECKSUM = re.compile(r"[a-z0-9]+:[0-9a-f]+")


def _is_utc(value: datetime) -> bool:
    return value.utcoffset() == timedelta(0)


@dataclass(frozen=True)
class ListingEntry:
    """One file as a provider lists it.

    `id` is the provider's stable name for the file: the `GranuleUR` in CMR, the basename in a
    scraped listing. Coverage is given as both ends or neither.
    """

    id: str
    url: str
    modified: datetime | None = None
    size: int | None = None
    checksum: str | None = None
    coverage_start: datetime | None = None
    coverage_end: datetime | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError(f"listing entry {self.url}: empty id")
        if self.checksum is None and self.modified is None and self.size is None:
            raise ValueError(
                f"listing entry {self.id}: no checksum, modified time, or size, "
                "so a change could never be seen"
            )
        if self.checksum is not None and not _CHECKSUM.fullmatch(self.checksum):
            raise ValueError(
                f"listing entry {self.id}: checksum {self.checksum!r} is not 'algorithm:hex'"
            )
        if self.modified is not None and not _is_utc(self.modified):
            raise ValueError(f"listing entry {self.id}: modified time must be UTC")
        if self.size is not None and self.size < 0:
            raise ValueError(f"listing entry {self.id}: negative size {self.size}")
        self._check_coverage()

    def _check_coverage(self) -> None:
        start, end = self.coverage_start, self.coverage_end
        if start is None and end is None:
            return
        if start is None or end is None:
            raise ValueError(f"listing entry {self.id}: coverage needs both ends or neither")
        if not (_is_utc(start) and _is_utc(end)):
            raise ValueError(f"listing entry {self.id}: coverage must be UTC")
        if end < start:
            raise ValueError(f"listing entry {self.id}: coverage ends before it starts")

    @property
    def revision_trust(self) -> RevisionTrust:
        """How a change to this file is seen: by its published checksum, or by re-probing."""
        if self.checksum is not None:
            return RevisionTrust.PROVIDER_REVISION
        return RevisionTrust.MODIFIED_TIME


@dataclass(frozen=True)
class CompleteListing:
    """Every file in a collection, each id once. Anything known and absent is withdrawn."""

    entries: tuple[ListingEntry, ...]

    def __post_init__(self) -> None:
        if reason := _duplicates(self.entries):
            raise ValueError(reason)


@dataclass(frozen=True)
class IncompleteListing:
    """A listing that may be missing files, so nothing can be withdrawn from it.

    `failure` says whether the provider failed to answer in full, or answered with records that
    cannot be used.
    """

    reason: str
    failure: FailureClass = FailureClass.PROVIDER

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("an incomplete listing needs a reason")


Listing = CompleteListing | IncompleteListing


class Adapter(Protocol):
    """Lists one provider's collections. There is no partial success."""

    def list(self, collection: str) -> Listing:
        """Return every file in the collection, or why that could not be done."""


def listing_of(entries: Iterable[ListingEntry]) -> Listing:
    """Return the entries as a complete listing, or incomplete if any id repeats.

    A repeated id means two files the provider names alike, and which one is the Granule
    cannot be told, so neither is trusted and nothing is withdrawn.
    """
    collected = tuple(entries)
    if reason := _duplicates(collected):
        return IncompleteListing(reason)
    return CompleteListing(collected)


def _duplicates(entries: tuple[ListingEntry, ...]) -> str:
    urls: defaultdict[str, list[str]] = defaultdict(list)
    for e in entries:
        urls[e.id].append(e.url)
    repeated = {id_: u for id_, u in urls.items() if len(u) > 1}
    return "; ".join(
        f"id {id_} listed {len(u)} times: {', '.join(u)}" for id_, u in sorted(repeated.items())
    )
