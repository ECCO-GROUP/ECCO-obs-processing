"""The recording script's paging and safety rules, against a faked CMR."""

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import httpx
import pytest
import respx

SCRIPT = Path(__file__).parents[2] / "scripts" / "record_cmr_fixtures.py"
CMR = "https://cmr.earthdata.nasa.gov/search"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("record_cmr_fixtures", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up by name while the class body runs.
    sys.modules["record_cmr_fixtures"] = module
    spec.loader.exec_module(module)
    return module


rc = _load()

WINDOW = rc.Window(date(2024, 3, 1), date(2024, 3, 3))
BY_ID = rc.Recording("avhrr", windows=(WINDOW,), concept_id="C1-POCLOUD")
OTHER = rc.Recording("ssh", windows=(WINDOW,), concept_id="C2-POCLOUD")
WINDOW_DIR = Path("avhrr") / "2024-03-01_2024-03-03"


def _collections(found: int = 1) -> httpx.Response:
    items = [
        {"meta": {"concept-id": f"C{i}-P", "provider-id": "P"}, "umm": {"Version": "6"}}
        for i in range(found)
    ]
    return httpx.Response(200, headers={"CMR-Hits": str(found)}, json={"items": items})


def _page(items: int, hits: int, after: str | None) -> httpx.Response:
    headers = {"CMR-Hits": str(hits), "Set-Cookie": "session=secret", "CMR-Request-Id": "r"}
    if after is not None:
        headers["CMR-Search-After"] = after
    body = {"hits": hits, "items": [{"meta": {"concept-id": f"G{i}"}} for i in range(items)]}
    return httpx.Response(200, headers=headers, json=body)


@pytest.fixture
def collections() -> respx.Route:
    return respx.get(f"{CMR}/collections.umm_json").mock(return_value=_collections())


def _run(out: Path, *recordings: object) -> None:
    with httpx.Client() as client:
        rc.record(client, out, recordings or (BY_ID,))


@respx.mock
def test_pages_are_followed_with_search_after(tmp_path: Path, collections: respx.Route) -> None:
    route = respx.get(f"{CMR}/granules.umm_json").mock(
        side_effect=[_page(2, 3, '["a"]'), _page(1, 3, '["b"]')]
    )
    _run(tmp_path)
    assert route.call_count == 2
    assert "CMR-Search-After" not in route.calls[0].request.headers
    assert route.calls[1].request.headers["CMR-Search-After"] == '["a"]'
    assert sorted(p.name for p in (tmp_path / WINDOW_DIR).iterdir()) == [
        "page-1.json",
        "page-2.json",
    ]


@respx.mock
def test_an_empty_page_ends_the_listing(tmp_path: Path, collections: respx.Route) -> None:
    route = respx.get(f"{CMR}/granules.umm_json").mock(
        side_effect=[_page(2, 5, '["a"]'), _page(0, 5, None)]
    )
    _run(tmp_path)
    assert route.call_count == 2


@respx.mock
def test_request_names_the_collection_window_and_page_size(
    tmp_path: Path, collections: respx.Route
) -> None:
    route = respx.get(f"{CMR}/granules.umm_json").mock(return_value=_page(0, 0, None))
    small = rc.Recording("avhrr", windows=(WINDOW,), concept_id="C1-POCLOUD", page_size=2)
    _run(tmp_path, small)
    assert collections.calls[0].request.url.params["concept_id"] == "C1-POCLOUD"
    params = route.calls[0].request.url.params
    assert params["collection_concept_id"] == "C1-POCLOUD"
    assert params["temporal"] == "2024-03-01T00:00:00Z,2024-03-03T23:59:59Z"
    assert params["page_size"] == "2"
    assert params["sort_key"] == "start_date"


@respx.mock
def test_only_cmr_headers_are_kept(tmp_path: Path, collections: respx.Route) -> None:
    respx.get(f"{CMR}/granules.umm_json").mock(
        side_effect=[_page(1, 2, '["a"]'), _page(1, 2, '["b"]')]
    )
    _run(tmp_path)
    first = json.loads((tmp_path / WINDOW_DIR / "page-1.json").read_text())
    assert first["response"]["headers"] == {
        "cmr-hits": "2",
        "cmr-search-after": '["a"]',
        "content-type": "application/json",
    }
    assert first["response"]["status"] == 200
    assert first["response"]["body"]["items"] == [{"meta": {"concept-id": "G0"}}]
    assert first["request"]["params"]["collection_concept_id"] == "C1-POCLOUD"
    assert first["request"]["headers"] == {}
    second = json.loads((tmp_path / WINDOW_DIR / "page-2.json").read_text())
    assert second["request"]["headers"] == {"cmr-search-after": '["a"]'}
    collection = json.loads((tmp_path / "avhrr" / "collection.json").read_text())
    assert collection["response"]["body"]["items"][0]["meta"]["concept-id"] == "C0-P"


@respx.mock
def test_existing_recording_is_refused_before_any_request(tmp_path: Path) -> None:
    route = respx.get(f"{CMR}/collections.umm_json").mock(return_value=_collections())
    (tmp_path / "ssh").mkdir()
    with pytest.raises(rc.RecordingError, match="ssh already exists"):
        _run(tmp_path, BY_ID, OTHER)
    assert route.call_count == 0
    assert not (tmp_path / "avhrr").exists()


@respx.mock
def test_failed_page_leaves_no_partial_recording(tmp_path: Path, collections: respx.Route) -> None:
    respx.get(f"{CMR}/granules.umm_json").mock(
        side_effect=[_page(2, 3, '["a"]'), httpx.Response(503)]
    )
    with pytest.raises(rc.RecordingError, match="503"):
        _run(tmp_path)
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_connection_error_is_a_recording_error(tmp_path: Path, collections: respx.Route) -> None:
    respx.get(f"{CMR}/granules.umm_json").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(rc.RecordingError, match="refused"):
        _run(tmp_path)
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_runaway_paging_stops(tmp_path: Path, collections: respx.Route) -> None:
    respx.get(f"{CMR}/granules.umm_json").mock(return_value=_page(2, 10_000, '["a"]'))
    with pytest.raises(rc.RecordingError, match="pages"):
        _run(tmp_path)


@pytest.mark.parametrize("found", [0, 2])
@respx.mock
def test_collection_lookup_must_find_exactly_one(tmp_path: Path, found: int) -> None:
    respx.get(f"{CMR}/collections.umm_json").mock(return_value=_collections(found))
    with pytest.raises(rc.RecordingError, match=f"found {found}") as raised:
        _run(tmp_path)
    if found:
        assert "C1-P (P, version 6)" in str(raised.value)
    assert list(tmp_path.iterdir()) == []


def test_recent_window_ends_today() -> None:
    w = rc.recent(date(2026, 12, 23), days=7)
    assert (w.start, w.end) == (date(2026, 12, 17), date(2026, 12, 23))


def test_unknown_recording_name_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        rc.main(["nope"])
    assert "unknown recordings: nope" in capsys.readouterr().err


@respx.mock
def test_main_records_the_named_collection_into_out(tmp_path: Path) -> None:
    respx.get(f"{CMR}/collections.umm_json").mock(return_value=_collections())
    respx.get(f"{CMR}/granules.umm_json").mock(return_value=_page(0, 0, None))
    assert rc.main(["nasa_ssh_ref_simple_grid_v11", "--out", str(tmp_path)]) == 0
    assert [p.name for p in tmp_path.iterdir()] == ["nasa_ssh_ref_simple_grid_v11"]


@respx.mock
def test_main_reports_a_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    respx.get(f"{CMR}/collections.umm_json").mock(return_value=httpx.Response(500, text="down"))
    assert rc.main(["nasa_ssh_ref_simple_grid_v11", "--out", str(tmp_path)]) == 1
    assert "HTTP 500: down" in capsys.readouterr().err
