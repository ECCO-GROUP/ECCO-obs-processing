"""Record CMR search responses for the CMR adapter's tests.

Run by hand, never by the test suite. CMR search is public, so no login is sent; only the
headers the adapter reads are kept. An existing recording is never overwritten: delete it
yourself to record it again.

    uv run python scripts/record_cmr_fixtures.py                 # every recording
    uv run python scripts/record_cmr_fixtures.py avhrr_oi_v2.1   # just one
"""

import argparse
import json
import sys
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

CMR = "https://cmr.earthdata.nasa.gov/search"
OUT = Path(__file__).parents[1] / "tests" / "fixtures" / "cmr"
PAGE_SIZE = 2000
MAX_PAGES = 50
KEPT_HEADERS = ("cmr-hits", "cmr-search-after", "content-type")


class RecordingError(Exception):
    """CMR could not be recorded; nothing was written for the recording that failed."""


@dataclass(frozen=True)
class Window:
    """Inclusive UTC days to search."""

    start: date
    end: date

    def __str__(self) -> str:
        return f"{self.start}_{self.end}"

    @property
    def temporal(self) -> str:
        """CMR's temporal parameter for these days."""
        return f"{self.start}T00:00:00Z,{self.end}T23:59:59Z"


def recent(today: date, days: int) -> Window:
    """Return the `days` days ending today."""
    return Window(today - timedelta(days=days - 1), today)


@dataclass(frozen=True)
class Recording:
    """One collection, by concept id, over some windows."""

    name: str
    windows: tuple[Window, ...]
    concept_id: str
    page_size: int = PAGE_SIZE


def recordings(today: date) -> tuple[Recording, ...]:
    """Return what to record.

    A fixed past window gives stable fixtures; a recent one shows Granules that may still be
    preliminary. AVHRR's small page size makes its fixed window span a page boundary.
    """
    fixed = Window(date(2024, 3, 1), date(2024, 3, 3))
    return (
        Recording(
            "avhrr_oi_v2.1",
            windows=(fixed, recent(today, 21)),
            concept_id="C2036881712-POCLOUD",
            page_size=2,
        ),
        Recording(
            "nasa_ssh_ref_simple_grid_v11",
            windows=(fixed, recent(today, 14)),
            concept_id="C4155232533-POCLOUD",
        ),
    )


def record(client: httpx.Client, out: Path, todo: Iterable[Recording]) -> None:
    """Record each collection into `out/<name>`, refusing if any of them already exists."""
    todo = tuple(todo)
    for r in todo:
        if (out / r.name).exists():
            raise RecordingError(f"{out / r.name} already exists; delete it to record again")
    out.mkdir(parents=True, exist_ok=True)
    for r in todo:
        # Recorded beside the target and renamed into place, so a failure leaves nothing.
        with tempfile.TemporaryDirectory(dir=out, prefix=f".{r.name}-") as tmp:
            staged = Path(tmp) / r.name
            staged.mkdir()
            _record_one(client, staged, r)
            staged.rename(out / r.name)


def _record_one(client: httpx.Client, dest: Path, r: Recording) -> None:
    found = _get(client, "collections.umm_json", {"concept_id": r.concept_id}, {})
    _write(dest / "collection.json", found)
    items = found["response"]["body"].get("items", [])
    if len(items) != 1:
        names = ", ".join(
            f"{i['meta']['concept-id']} ({i['meta'].get('provider-id')}, "
            f"version {i.get('umm', {}).get('Version')})"
            for i in items
        )
        raise RecordingError(f"{r.name}: found {len(items)} collections, want 1. {names}")
    for w in r.windows:
        _record_window(client, dest / str(w), r, w)
    print(f"{r.name} ({r.concept_id}): {', '.join(str(w) for w in r.windows)}")


def _record_window(client: httpx.Client, dest: Path, r: Recording, w: Window) -> None:
    dest.mkdir()
    params = {
        "collection_concept_id": r.concept_id,
        "temporal": w.temporal,
        "page_size": str(r.page_size),
        "sort_key": "start_date",
    }
    after: str | None = None
    collected = 0
    for n in range(1, MAX_PAGES + 1):
        headers = {} if after is None else {"cmr-search-after": after}
        page = _get(client, "granules.umm_json", params, headers)
        _write(dest / f"page-{n}.json", page)
        response = page["response"]
        collected += len(response["body"].get("items", []))
        after = response["headers"].get("cmr-search-after")
        hits = int(response["headers"].get("cmr-hits", 0))
        if not response["body"].get("items") or collected >= hits or after is None:
            return
    raise RecordingError(f"{r.name} {w}: more than {MAX_PAGES} pages")


def _get(
    client: httpx.Client, path: str, params: dict[str, str], headers: dict[str, str]
) -> dict[str, Any]:
    try:
        response = client.get(f"{CMR}/{path}", params=params, headers=headers)
    except httpx.HTTPError as e:
        raise RecordingError(f"{path}: {e}") from e
    if response.status_code != httpx.codes.OK:
        raise RecordingError(f"{path}: HTTP {response.status_code}: {response.text[:200]}")
    return {
        "request": {"path": path, "params": params, "headers": headers},
        "response": {
            "status": response.status_code,
            "headers": {k: response.headers[k] for k in KEPT_HEADERS if k in response.headers},
            "body": response.json(),
        },
    }


def _write(path: Path, recorded: dict[str, Any]) -> None:
    path.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Record the named collections, or all of them."""
    todo = recordings(datetime.now(UTC).date())
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="*", help=", ".join(r.name for r in todo))
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    if unknown := set(args.names) - {r.name for r in todo}:
        parser.error(f"unknown recordings: {', '.join(sorted(unknown))}")
    if args.names:
        todo = tuple(r for r in todo if r.name in args.names)
    with httpx.Client(timeout=60, headers={"user-agent": "ecco-obs-recorder"}) as client:
        try:
            record(client, args.out, todo)
        except RecordingError as e:
            print(e, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
