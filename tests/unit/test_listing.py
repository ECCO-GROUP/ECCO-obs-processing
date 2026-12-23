from datetime import UTC, datetime, timedelta, timezone

import pytest

from ecco_obs.listing import (
    CompleteListing,
    IncompleteListing,
    ListingEntry,
    listing_of,
)
from ecco_obs.model import FailureClass, RevisionTrust

MODIFIED = datetime(2024, 3, 7, 4, 12, tzinfo=UTC)


def entry(
    id_: str = "a.nc",
    *,
    url: str | None = None,
    modified: datetime | None = MODIFIED,
    size: int | None = None,
    checksum: str | None = None,
    coverage_start: datetime | None = None,
    coverage_end: datetime | None = None,
) -> ListingEntry:
    return ListingEntry(
        id=id_,
        url=url or f"https://example.org/2024/{id_}",
        modified=modified,
        size=size,
        checksum=checksum,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
    )


class TestEntry:
    def test_published_checksum_is_provider_revision(self) -> None:
        e = entry(checksum="md5:0123abcd")
        assert e.revision_trust is RevisionTrust.PROVIDER_REVISION

    def test_modified_time_alone_is_modified_time_trust(self) -> None:
        assert entry().revision_trust is RevisionTrust.MODIFIED_TIME

    def test_size_alone_is_modified_time_trust(self) -> None:
        e = entry(modified=None, size=1024)
        assert e.revision_trust is RevisionTrust.MODIFIED_TIME

    def test_nothing_to_show_a_change_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no checksum, modified time, or size"):
            entry(modified=None)

    @pytest.mark.parametrize("checksum", ["0123abcd", "md5:", ":0123", "MD5:0123", "md5:xyz"])
    def test_checksum_names_its_algorithm(self, checksum: str) -> None:
        with pytest.raises(ValueError, match="checksum"):
            entry(checksum=checksum)

    def test_coverage_given_as_a_range_is_kept(self) -> None:
        end = MODIFIED + timedelta(days=1)
        e = entry(coverage_start=MODIFIED, coverage_end=end)
        assert (e.coverage_start, e.coverage_end) == (MODIFIED, end)

    def test_coverage_is_both_or_neither(self) -> None:
        with pytest.raises(ValueError, match="coverage"):
            entry(coverage_start=MODIFIED)
        with pytest.raises(ValueError, match="coverage"):
            entry(coverage_end=MODIFIED)

    def test_coverage_must_be_utc(self) -> None:
        local = timezone(timedelta(hours=-8))
        start = datetime(2024, 3, 5, tzinfo=local)
        with pytest.raises(ValueError, match="UTC"):
            entry(coverage_start=start, coverage_end=start + timedelta(days=1))

    def test_coverage_cannot_end_before_it_starts(self) -> None:
        with pytest.raises(ValueError, match="ends before"):
            entry(coverage_start=MODIFIED, coverage_end=MODIFIED - timedelta(seconds=1))

    def test_modified_time_must_be_utc(self) -> None:
        with pytest.raises(ValueError, match="UTC"):
            entry(modified=datetime(2024, 3, 7))  # noqa: DTZ001  # the naive time under test

    def test_size_cannot_be_negative(self) -> None:
        with pytest.raises(ValueError, match="size"):
            entry(size=-1)

    def test_id_cannot_be_empty(self) -> None:
        with pytest.raises(ValueError, match="id"):
            entry("")


class TestListing:
    def test_distinct_ids_make_a_complete_listing(self) -> None:
        entries = [entry("a.nc"), entry("b.nc")]
        listing = listing_of(entries)
        assert listing == CompleteListing(tuple(entries))

    def test_empty_listing_is_complete(self) -> None:
        assert listing_of([]) == CompleteListing(())

    def test_two_entries_with_one_id_make_the_listing_incomplete(self) -> None:
        listing = listing_of(
            [
                entry("a.nc", url="https://example.org/2024/a.nc"),
                entry("b.nc"),
                entry("a.nc", url="https://example.org/2025/a.nc"),
            ]
        )
        assert isinstance(listing, IncompleteListing)
        assert "a.nc" in listing.reason
        assert "https://example.org/2024/a.nc" in listing.reason
        assert "https://example.org/2025/a.nc" in listing.reason

    def test_a_complete_listing_cannot_hold_duplicate_ids(self) -> None:
        with pytest.raises(ValueError, match=r"a\.nc"):
            CompleteListing((entry("a.nc"), entry("a.nc")))

    def test_incomplete_listing_is_a_provider_failure_unless_said(self) -> None:
        assert IncompleteListing("x").failure is FailureClass.PROVIDER
        duplicated = listing_of([entry("a.nc"), entry("a.nc")])
        assert isinstance(duplicated, IncompleteListing)
        assert duplicated.failure is FailureClass.PROVIDER

    def test_incomplete_listing_needs_a_reason(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            IncompleteListing("")
