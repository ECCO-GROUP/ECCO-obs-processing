"""List a NASA CMR collection as Granule entries.

CMR is the strongest provider: most records give a checksum, size, and temporal extent, so
most Granules are never probed. A record that lacks one leaves it out, and discovery probes.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

import httpx

from ecco_obs.listing import IncompleteListing, Listing, ListingEntry, listing_of
from ecco_obs.model import FailureClass

SEARCH = "https://cmr.earthdata.nasa.gov/search"
PAGE_SIZE = 2000
MAX_PAGES = 500


class _Incomplete(Exception):
    def __init__(self, reason: str, failure: FailureClass) -> None:
        super().__init__(reason)
        self.failure = failure


@dataclass
class CmrAdapter:
    """Lists collections by concept id, every Granule in each, paged with search-after.

    A listing is complete only if every page answered and the Granules collected number exactly
    what CMR said it had (`CMR-Hits`), the same on every page.
    """

    client: httpx.Client
    page_size: int = PAGE_SIZE
    max_pages: int = MAX_PAGES

    def list(self, collection: str) -> Listing:
        """Return every Granule in the collection, or why that could not be done."""
        try:
            records = self._records(collection)
            return listing_of(_entry(r) for r in records)
        except _Incomplete as e:
            return IncompleteListing(str(e), e.failure)

    def _records(self, collection: str) -> Sequence[Mapping[str, Any]]:
        params = {
            "collection_concept_id": collection,
            "page_size": str(self.page_size),
            "sort_key": "start_date",
        }
        # `list` here would name the method above, not the builtin.
        records: builtins.list[Mapping[str, Any]] = []
        hits: int | None = None
        after: str | None = None
        for n in range(1, self.max_pages + 1):
            headers = {} if after is None else {"CMR-Search-After": after}
            page_hits, items, after = self._page(n, params, headers)
            if hits is not None and page_hits != hits:
                raise _Incomplete(
                    f"page {n}: CMR changed from {hits} to {page_hits} Granules while listing",
                    FailureClass.PROVIDER,
                )
            hits = page_hits
            records.extend(items)
            if not items or len(records) >= hits or after is None:
                if len(records) != hits:
                    raise _Incomplete(
                        f"CMR returned {len(records)} of {hits} Granules", FailureClass.PROVIDER
                    )
                return records
        raise _Incomplete(f"more than {self.max_pages} pages", FailureClass.PROVIDER)

    def _page(
        self, n: int, params: Mapping[str, str], headers: Mapping[str, str]
    ) -> tuple[int, Sequence[Mapping[str, Any]], str | None]:
        try:
            response = self.client.get(
                f"{SEARCH}/granules.umm_json", params=params, headers=headers
            )
        except httpx.HTTPError as e:
            raise _Incomplete(f"page {n}: {e}", FailureClass.PROVIDER) from e
        if response.status_code != httpx.codes.OK:
            raise _Incomplete(f"page {n}: HTTP {response.status_code}", FailureClass.PROVIDER)
        if "cmr-hits" not in response.headers:
            raise _Incomplete(f"page {n} has no CMR-Hits", FailureClass.PROVIDER)
        try:
            items = response.json()["items"]
        except (ValueError, KeyError, TypeError) as e:
            raise _Incomplete(
                f"page {n} is not a UMM-G search result", FailureClass.PROVIDER
            ) from e
        return int(response.headers["cmr-hits"]), items, response.headers.get("cmr-search-after")


def _entry(record: Mapping[str, Any]) -> ListingEntry:
    meta, umm = record["meta"], record["umm"]
    id_ = umm.get("GranuleUR")
    if not id_:
        raise _Incomplete(f"{meta['concept-id']}: no GranuleUR", FailureClass.DATA)
    url = _data_url(id_, umm)
    file = _archive_info(umm, PurePosixPath(httpx.URL(url).path).name)
    start, end = _coverage(id_, umm.get("TemporalExtent", {}))
    try:
        return ListingEntry(
            id=id_,
            url=url,
            modified=_time(id_, meta["revision-date"]),
            size=_size(file.get("SizeInBytes")),
            checksum=_checksum(file.get("Checksum")),
            coverage_start=start,
            coverage_end=end,
        )
    except ValueError as e:
        raise _Incomplete(str(e), FailureClass.DATA) from e


def _data_url(id_: str, umm: Mapping[str, Any]) -> str:
    urls = [
        u["URL"]
        for u in umm.get("RelatedUrls", [])
        if u.get("Type") == "GET DATA" and u.get("URL", "").startswith("https://")
    ]
    if len(urls) != 1:
        raise _Incomplete(f"{id_}: {len(urls)} HTTPS GET DATA URLs, want 1", FailureClass.DATA)
    url: str = urls[0]
    return url


def _archive_info(umm: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Return the data file's entry; a record also lists sidecars such as its `.md5`."""
    files = umm.get("DataGranule", {}).get("ArchiveAndDistributionInformation", [])
    return next((f for f in files if f.get("Name") == name), {})


def _checksum(published: Mapping[str, str] | None) -> str | None:
    if published is None:
        return None
    algorithm = published["Algorithm"].lower().replace("-", "")
    return f"{algorithm}:{published['Value'].lower()}"


def _size(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _coverage(id_: str, extent: Mapping[str, Any]) -> tuple[datetime | None, datetime | None]:
    """Return the temporal extent, or neither end if it is open or missing, for the probe."""
    if "SingleDateTime" in extent:
        instant = _time(id_, extent["SingleDateTime"])
        return instant, instant
    span = extent.get("RangeDateTime", {})
    if "BeginningDateTime" in span and "EndingDateTime" in span:
        return _time(id_, span["BeginningDateTime"]), _time(id_, span["EndingDateTime"])
    return None, None


def _time(id_: str, value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as e:
        raise _Incomplete(f"{id_}: {value!r} is not a time", FailureClass.DATA) from e
    if parsed.tzinfo is None:
        raise _Incomplete(f"{id_}: {value} has no timezone", FailureClass.DATA)
    return parsed.astimezone(UTC)
