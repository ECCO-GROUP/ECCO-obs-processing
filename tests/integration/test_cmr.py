"""The CMR adapter against recorded responses, and error cases edited from them."""

import copy
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from ecco_obs import state
from ecco_obs.cmr import CmrAdapter
from ecco_obs.discovery import CollectionRef, Probed, discover
from ecco_obs.listing import CompleteListing, IncompleteListing, Listing, ListingEntry
from ecco_obs.model import FailureClass, GranuleKey
from ecco_obs.state import Db, EventKind
from tests.cmr_recordings import (
    AVHRR,
    AVHRR_ID,
    GRANULES,
    SSH,
    SSH_ID,
    Page,
    edited,
    items,
    pages,
    replay,
    windows,
)
from tests.fakes import Clock

AVHRR_FIRST = "20240229120000-NCEI-L4_GHRSST-SSTblend-AVHRR_OI-GLOB-v02.0-fv02.1"
SSH_FIRST = "NASA-SSH_alt_ref_simple_grid_v1_1_20240226"


def list_cmr(collection: str, page_size: int = 2000) -> Listing:
    with httpx.Client() as client:
        return CmrAdapter(client, page_size=page_size).list(collection)


def list_avhrr(recorded: list[Page]) -> Listing:
    with respx.mock:
        replay(recorded)
        return list_cmr(AVHRR_ID, page_size=2)


def complete(listing: Listing) -> CompleteListing:
    assert isinstance(listing, CompleteListing), listing
    return listing


def incomplete(listing: Listing) -> str:
    assert isinstance(listing, IncompleteListing), listing
    return listing.reason


def by_id(listing: Listing) -> dict[str, ListingEntry]:
    return {e.id: e for e in complete(listing).entries}


class TestRecordings:
    @pytest.mark.parametrize(("collection", "window"), windows())
    def test_every_recorded_window_lists_completely(self, collection: str, window: str) -> None:
        recorded = pages(collection, window)
        concept_id = recorded[0]["request"]["params"]["collection_concept_id"]
        size = int(recorded[0]["request"]["params"]["page_size"])
        with respx.mock:
            route = replay(recorded)
            listing = complete(list_cmr(concept_id, page_size=size))
        hits = int(recorded[0]["response"]["headers"]["cmr-hits"])
        assert len(listing.entries) == hits
        assert route.call_count == len(recorded)
        assert all(e.size is not None and e.coverage_start is not None for e in listing.entries)
        assert all((e.checksum is not None) == (collection == AVHRR) for e in listing.entries)

    def test_paging_crosses_a_boundary(self) -> None:
        recorded = pages(AVHRR)
        assert len(recorded) == 2
        entries = by_id(list_avhrr(recorded))
        assert len(entries) == 4
        assert {i["umm"]["GranuleUR"] for p in recorded for i in items(p)} == set(entries)

    def test_avhrr_entry(self) -> None:
        e = by_id(list_avhrr(pages(AVHRR)))[AVHRR_FIRST]
        assert e.url == (
            "https://archive.podaac.earthdata.nasa.gov/podaac-ops-cumulus-protected/"
            f"AVHRR_OI-NCEI-L4-GLOB-v2.1/{AVHRR_FIRST}.nc"
        )
        assert e.checksum == "md5:0984b499ac80e1aaf3494940e4a290ce"
        assert e.size == 904360
        assert e.modified == datetime(2024, 8, 1, 3, 25, 12, 770000, tzinfo=UTC)
        assert e.coverage_start == datetime(2024, 2, 29, tzinfo=UTC)
        assert e.coverage_end == datetime(2024, 3, 1, tzinfo=UTC)

    def test_ssh_has_no_checksum_and_its_size_is_the_data_file_not_the_md5(self) -> None:
        with respx.mock:
            replay(pages(SSH))
            e = by_id(list_cmr(SSH_ID))[SSH_FIRST]
        # The .md5 file is listed first in this record.
        assert e.checksum is None
        assert e.size == 1115698
        assert e.url.endswith(f"/{SSH_FIRST}.nc")
        assert e.coverage_start == datetime(2024, 2, 21, tzinfo=UTC)
        assert e.coverage_end == datetime(2024, 3, 2, tzinfo=UTC)


def _avhrr_files(ps: list[Page]) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = items(ps[0])[0]["umm"]["DataGranule"][
        "ArchiveAndDistributionInformation"
    ]
    return files


def _truncate(ps: list[Page]) -> None:
    items(ps[1]).pop()
    del ps[1]["response"]["headers"]["cmr-search-after"]


def _empty_second_page(ps: list[Page]) -> None:
    items(ps[1]).clear()


def _fail_second_page(ps: list[Page]) -> None:
    ps[1]["response"] = {"status": 503, "headers": {}, "body": "Service Unavailable"}


def _hits_change(ps: list[Page]) -> None:
    ps[1]["response"]["headers"]["cmr-hits"] = "5"


def _not_json(ps: list[Page]) -> None:
    ps[0]["response"]["body"] = "<html>maintenance</html>"


def _no_hits(ps: list[Page]) -> None:
    del ps[0]["response"]["headers"]["cmr-hits"]


def _extra_item(ps: list[Page]) -> None:
    items(ps[1]).append(dict(items(ps[1])[0], umm=dict(items(ps[1])[0]["umm"], GranuleUR="x")))


def _duplicate(ps: list[Page]) -> None:
    items(ps[1])[0] = items(ps[0])[0]


def _no_data_url(ps: list[Page]) -> None:
    urls = items(ps[0])[0]["umm"]["RelatedUrls"]
    urls[:] = [u for u in urls if u["Type"] != "GET DATA"]


def _two_data_urls(ps: list[Page]) -> None:
    urls = items(ps[0])[0]["umm"]["RelatedUrls"]
    urls.append(dict(urls[0], URL=urls[0]["URL"] + ".copy"))


def _bad_checksum(ps: list[Page]) -> None:
    files = items(ps[0])[0]["umm"]["DataGranule"]["ArchiveAndDistributionInformation"]
    files[0]["Checksum"]["Value"] = "not-hex"


def _no_granule_ur(ps: list[Page]) -> None:
    del items(ps[0])[0]["umm"]["GranuleUR"]


def _naive_time(ps: list[Page]) -> None:
    items(ps[0])[0]["meta"]["revision-date"] = "2024-08-01T03:25:12"


def _bad_time(ps: list[Page]) -> None:
    items(ps[0])[0]["meta"]["revision-date"] = "yesterday"


PROVIDER, DATA = FailureClass.PROVIDER, FailureClass.DATA


class TestIncomplete:
    @pytest.mark.parametrize(
        ("edit", "reason", "failure"),
        [
            (_truncate, "returned 3 of 4 Granules", PROVIDER),
            (_empty_second_page, "returned 2 of 4 Granules", PROVIDER),
            (_fail_second_page, "page 2: HTTP 503", PROVIDER),
            (_hits_change, "changed from 4 to 5 Granules", PROVIDER),
            (_not_json, "page 1 is not a UMM-G search result", PROVIDER),
            (_no_hits, "page 1 has no CMR-Hits", PROVIDER),
            (_extra_item, "returned 5 of 4 Granules", PROVIDER),
            (_duplicate, f"id {AVHRR_FIRST} listed 2 times", PROVIDER),
            (_no_data_url, f"{AVHRR_FIRST}: 0 HTTPS GET DATA URLs", DATA),
            (_two_data_urls, f"{AVHRR_FIRST}: 2 HTTPS GET DATA URLs", DATA),
            (_bad_checksum, f"{AVHRR_FIRST}: checksum 'md5:not-hex'", DATA),
            (_no_granule_ur, "G2882706276-POCLOUD: no GranuleUR", DATA),
            (_naive_time, f"{AVHRR_FIRST}: 2024-08-01T03:25:12 has no timezone", DATA),
            (_bad_time, f"{AVHRR_FIRST}: 'yesterday' is not a time", DATA),
        ],
    )
    def test_edited_listing_is_incomplete(
        self, edit: Callable[[list[Page]], None], reason: str, failure: FailureClass
    ) -> None:
        listing = list_avhrr(edited(pages(AVHRR), edit))
        assert reason in incomplete(listing)
        assert isinstance(listing, IncompleteListing)
        assert listing.failure is failure

    def test_connection_failure_is_incomplete(self) -> None:
        with respx.mock:
            respx.get(GRANULES).mock(side_effect=httpx.ConnectError("refused"))
            listing = list_cmr(AVHRR_ID)
        assert "page 1: refused" in incomplete(listing)

    def test_runaway_paging_is_incomplete(self) -> None:
        first = pages(AVHRR)[0]
        first["response"]["headers"]["cmr-hits"] = "1000000"
        after = first["response"]["headers"]["cmr-search-after"]
        # A page whose search-after points back at itself.
        again = copy.deepcopy(first)
        again["request"]["headers"] = {"cmr-search-after": after}
        with respx.mock, httpx.Client() as client:
            replay([first, again])
            listing = CmrAdapter(client, page_size=2, max_pages=3).list(AVHRR_ID)
        assert "more than 3 pages" in incomplete(listing)


class TestRecords:
    def test_checksum_algorithm_is_normalised(self) -> None:
        def sha256(ps: list[Page]) -> None:
            _avhrr_files(ps)[0]["Checksum"] = {"Algorithm": "SHA-256", "Value": "ABCDEF01"}

        e = by_id(list_avhrr(edited(pages(AVHRR), sha256)))[AVHRR_FIRST]
        assert e.checksum == "sha256:abcdef01"

    def test_no_temporal_extent_leaves_coverage_to_the_probe(self) -> None:
        def drop(ps: list[Page]) -> None:
            del items(ps[0])[0]["umm"]["TemporalExtent"]

        e = by_id(list_avhrr(edited(pages(AVHRR), drop)))[AVHRR_FIRST]
        assert (e.coverage_start, e.coverage_end) == (None, None)

    def test_open_ended_range_leaves_coverage_to_the_probe(self) -> None:
        def open_end(ps: list[Page]) -> None:
            del items(ps[0])[0]["umm"]["TemporalExtent"]["RangeDateTime"]["EndingDateTime"]

        e = by_id(list_avhrr(edited(pages(AVHRR), open_end)))[AVHRR_FIRST]
        assert (e.coverage_start, e.coverage_end) == (None, None)

    def test_single_date_time_is_an_instant(self) -> None:
        def single(ps: list[Page]) -> None:
            items(ps[0])[0]["umm"]["TemporalExtent"] = {"SingleDateTime": "2024-02-29T12:00:00Z"}

        e = by_id(list_avhrr(edited(pages(AVHRR), single)))[AVHRR_FIRST]
        noon = datetime(2024, 2, 29, 12, tzinfo=UTC)
        assert (e.coverage_start, e.coverage_end) == (noon, noon)

    def test_data_file_missing_from_archive_information_gives_no_checksum_or_size(self) -> None:
        def unnamed(ps: list[Page]) -> None:
            for f in _avhrr_files(ps):
                f["Name"] = "other.nc"

        e = by_id(list_avhrr(edited(pages(AVHRR), unnamed)))[AVHRR_FIRST]
        assert (e.checksum, e.size) == (None, None)

    def test_non_integer_size_is_ignored(self) -> None:
        def fractional(ps: list[Page]) -> None:
            _avhrr_files(ps)[0]["SizeInBytes"] = 904360.5

        e = by_id(list_avhrr(edited(pages(AVHRR), fractional)))[AVHRR_FIRST]
        assert e.size is None

    def test_offset_time_is_converted_to_utc(self) -> None:
        def offset(ps: list[Page]) -> None:
            items(ps[0])[0]["meta"]["revision-date"] = "2024-08-01T05:25:12+02:00"

        e = by_id(list_avhrr(edited(pages(AVHRR), offset)))[AVHRR_FIRST]
        assert e.modified == datetime(2024, 8, 1, 3, 25, 12, tzinfo=UTC)


AVHRR_REF = CollectionRef("cmr", AVHRR_ID)


class NoProbe:
    def __call__(self, key: GranuleKey, entry: ListingEntry) -> Probed:
        raise AssertionError(f"probed {entry.id}")


class Spec:
    name = "SST"
    collections = (AVHRR_REF,)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Db]:
    path = tmp_path / "state.db"
    state.upgrade(path)
    db = state.connect(path, clock=Clock())
    yield db
    db.close()


def discover_avhrr(db: Db, recorded: list[Page]) -> None:
    with respx.mock, httpx.Client() as client:
        replay(recorded)
        adapter = CmrAdapter(client, page_size=2)
        result = discover(
            db, state.start_run(db), (Spec(),), {"cmr": adapter}, NoProbe(), max_withdrawal_share=0
        )
    assert result.incomplete == {}


def kinds(db: Db) -> list[EventKind]:
    return [e.kind for e in state.events_for(db, GranuleKey("cmr", AVHRR_ID, AVHRR_FIRST))]


class TestRevisions:
    def test_revision_id_bump_with_unchanged_checksum_is_not_a_new_revision(self, db: Db) -> None:
        def bump(ps: list[Page]) -> None:
            meta = items(ps[0])[0]["meta"]
            meta["revision-id"] = 7
            meta["revision-date"] = "2026-01-05T00:00:00.000Z"

        discover_avhrr(db, pages(AVHRR))
        discover_avhrr(db, edited(pages(AVHRR), bump))
        assert kinds(db) == [EventKind.SEEN, EventKind.SEEN]

    def test_changed_checksum_is_a_new_revision(self, db: Db) -> None:
        def new_content(ps: list[Page]) -> None:
            _avhrr_files(ps)[0]["Checksum"] = {"Algorithm": "MD5", "Value": "1" * 32}

        discover_avhrr(db, pages(AVHRR))
        discover_avhrr(db, edited(pages(AVHRR), new_content))
        assert kinds(db) == [EventKind.SEEN, EventKind.REVISED]
        granule = state.granules(db)[GranuleKey("cmr", AVHRR_ID, AVHRR_FIRST)].granule
        assert granule.revision == "md5:" + "1" * 32
