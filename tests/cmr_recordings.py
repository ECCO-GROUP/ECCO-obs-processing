"""Replay the CMR recordings in `tests/fixtures/cmr/` through respx.

Error cases are made here, from copies of the recordings, so each edit is visible in the test
that needs it and the recorded files stay exactly as CMR sent them.
"""

import copy
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
import respx

FIXTURES = Path(__file__).parent / "fixtures" / "cmr"
GRANULES = "https://cmr.earthdata.nasa.gov/search/granules.umm_json"

type Page = dict[str, Any]

AVHRR = "avhrr_oi_v2.1"
AVHRR_ID = "C2036881712-POCLOUD"
SSH = "nasa_ssh_ref_simple_grid_v11"
SSH_ID = "C4155232533-POCLOUD"
FIXED = "2024-03-01_2024-03-03"


def windows() -> list[tuple[str, str]]:
    """Every recorded collection and window."""
    return sorted(
        (c.name, w.name)
        for c in FIXTURES.iterdir()
        if c.is_dir()
        for w in c.iterdir()
        if w.is_dir()
    )


def pages(collection: str, window: str = FIXED) -> list[Page]:
    """A recorded window's pages, in the order they were fetched, as copies to edit."""
    files = (FIXTURES / collection / window).glob("page-*.json")
    ordered = sorted(files, key=lambda p: int(p.stem.removeprefix("page-")))
    return [json.loads(p.read_text()) for p in ordered]


def items(page: Page) -> list[dict[str, Any]]:
    """The UMM-G records on a page, editable in place."""
    found: list[dict[str, Any]] = page["response"]["body"]["items"]
    return found


def replay(recorded: Sequence[Page]) -> respx.Route:
    """Serve recorded pages by their search-after header, checking each request matches.

    The recordings searched a window of days; the adapter lists whole collections, so the
    temporal parameter is the one difference allowed.
    """
    by_after = {p["request"]["headers"].get("cmr-search-after"): p for p in recorded}

    def respond(request: httpx.Request) -> httpx.Response:
        page = by_after[request.headers.get("cmr-search-after")]
        want = {k: v for k, v in page["request"]["params"].items() if k != "temporal"}
        assert dict(request.url.params) == want
        r = page["response"]
        body = r["body"]
        if isinstance(body, str):
            return httpx.Response(r["status"], headers=r["headers"], text=body)
        return httpx.Response(r["status"], headers=r["headers"], json=body)

    return respx.get(GRANULES).mock(side_effect=respond)


def edited(recorded: Sequence[Page], edit: Callable[[list[Page]], None]) -> list[Page]:
    """Return a deep copy of the pages with `edit` applied."""
    copied = copy.deepcopy(list(recorded))
    edit(copied)
    return copied
