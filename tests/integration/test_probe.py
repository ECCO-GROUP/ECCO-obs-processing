import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import netCDF4
import numpy as np
import pytest
import respx

from ecco_obs.download import Downloader
from ecco_obs.listing import ListingEntry
from ecco_obs.model import DataError, GranuleKey, ProviderError
from ecco_obs.probe import NetcdfProbe, coverage

URL = "https://data.example.org/2024/a.nc"
KEY = GranuleKey("podaac", "C1", "a.nc")
DAY = datetime(2024, 3, 5, tzinfo=UTC)
NEXT = DAY + timedelta(days=1)


def write(
    path: Path, *, attrs: dict[str, str] | None = None, time: dict[str, object] | None = None
) -> Path:
    """A netCDF file with the given global attributes and optional time variable.

    `time` holds `values`, `units`, and optionally `calendar` and `bounds` (pairs).
    """
    with netCDF4.Dataset(path, "w") as ds:
        for name, value in (attrs or {}).items():
            ds.setncattr(name, value)
        if time is not None:
            values = np.asarray(time["values"], dtype="f8")
            ds.createDimension("time", len(values))
            var = ds.createVariable("time", "f8", ("time",))
            var.units = time["units"]
            if "calendar" in time:
                var.calendar = time["calendar"]
            var[:] = values
            if "bounds" in time:
                ds.createDimension("nv", 2)
                var.bounds = "time_bnds"
                bnds = ds.createVariable("time_bnds", "f8", ("time", "nv"))
                bnds[:] = np.asarray(time["bounds"], dtype="f8")
    return path


class TestCoverage:
    def test_acdd_attributes_give_the_range(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={
                "time_coverage_start": "2024-03-05T00:00:00Z",
                "time_coverage_end": "2024-03-06T00:00:00Z",
            },
        )
        assert coverage(path) == (DAY, NEXT)

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            ("20240305T000000Z", "20240306T000000Z"),
            ("2024-03-05T00:00:00.000Z", "2024-03-06T00:00:00.000Z"),
            ("2024-03-05T02:00:00+02:00", "2024-03-06T02:00:00+02:00"),
        ],
    )
    def test_acdd_forms_seen_in_the_wild(self, tmp_path: Path, start: str, end: str) -> None:
        path = write(
            tmp_path / "a.nc", attrs={"time_coverage_start": start, "time_coverage_end": end}
        )
        assert coverage(path) == (DAY, NEXT)

    def test_acdd_time_without_a_zone_is_utc(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={
                "time_coverage_start": "2024-03-05 00:00:00",
                "time_coverage_end": "2024-03-06 00:00:00",
            },
        )
        assert coverage(path) == (DAY, NEXT)

    def test_acdd_wins_over_the_time_variable(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={
                "time_coverage_start": "2024-03-05T00:00:00Z",
                "time_coverage_end": "2024-03-06T00:00:00Z",
            },
            time={"values": [0.0], "units": "days since 1990-01-01"},
        )
        assert coverage(path) == (DAY, NEXT)

    def test_time_bounds_give_the_range(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            time={
                "values": [12.0],
                "units": "hours since 2024-03-05 00:00:00",
                "bounds": [[0.0, 24.0]],
            },
        )
        assert coverage(path) == (DAY, NEXT)

    def test_bounds_of_several_times_span_them_all(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            time={
                "values": [0.5, 1.5, 2.5],
                "units": "days since 2024-03-05",
                "calendar": "gregorian",
                "bounds": [[0, 1], [1, 2], [2, 3]],
            },
        )
        assert coverage(path) == (DAY, DAY + timedelta(days=3))

    def test_a_time_without_bounds_is_an_instant(self, tmp_path: Path) -> None:
        path = write(tmp_path / "a.nc", time={"values": [12.0], "units": "hours since 2024-03-05"})
        noon = DAY + timedelta(hours=12)
        assert coverage(path) == (noon, noon)

    def test_an_incomplete_acdd_pair_falls_back_to_the_time_variable(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={"time_coverage_start": "2024-03-05T00:00:00Z"},
            time={"values": [0.0, 24.0], "units": "hours since 2024-03-05"},
        )
        assert coverage(path) == (DAY, NEXT)

    def test_a_file_with_no_readable_time_is_a_data_failure(self, tmp_path: Path) -> None:
        with pytest.raises(DataError, match="no time_coverage_start"):
            coverage(write(tmp_path / "a.nc"))

    def test_an_unparseable_acdd_time_is_a_data_failure(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={"time_coverage_start": "2024-065", "time_coverage_end": "2024-066"},
        )
        with pytest.raises(DataError, match="2024-065"):
            coverage(path)

    def test_a_range_ending_before_it_starts_is_a_data_failure(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            attrs={
                "time_coverage_start": "2024-03-06T00:00:00Z",
                "time_coverage_end": "2024-03-05T00:00:00Z",
            },
        )
        with pytest.raises(DataError, match="ends before"):
            coverage(path)

    def test_a_model_calendar_is_a_data_failure(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "a.nc",
            time={"values": [0.0], "units": "days since 2024-03-05", "calendar": "noleap"},
        )
        with pytest.raises(DataError, match="noleap"):
            coverage(path)

    def test_time_without_units_is_a_data_failure(self, tmp_path: Path) -> None:
        with netCDF4.Dataset(tmp_path / "a.nc", "w") as ds:
            ds.createDimension("time", 1)
            ds.createVariable("time", "f8", ("time",))[:] = [0.0]
        with pytest.raises(DataError, match="units"):
            coverage(tmp_path / "a.nc")

    def test_an_empty_time_variable_is_a_data_failure(self, tmp_path: Path) -> None:
        path = write(tmp_path / "a.nc", time={"values": [], "units": "days since 2024-03-05"})
        with pytest.raises(DataError, match="no values"):
            coverage(path)

    def test_a_file_that_is_not_netcdf_is_a_data_failure(self, tmp_path: Path) -> None:
        path = tmp_path / "a.nc"
        path.write_bytes(b"<html>Please log in</html>")
        with pytest.raises(DataError, match=r"a\.nc"):
            coverage(path)


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
def downloader(tmp_path: Path) -> Iterator[Downloader]:
    with Downloader(tmp_path / "cache", timedelta(seconds=5), lambda host: None) as d:
        yield d


DAILY = {
    "time_coverage_start": "2024-03-05T00:00:00Z",
    "time_coverage_end": "2024-03-06T00:00:00Z",
}


def served(tmp_path: Path, mock: respx.MockRouter) -> bytes:
    body = write(tmp_path / "served.nc", attrs=DAILY).read_bytes()
    mock.get(URL).respond(200, content=body)
    return body


class TestProbe:
    def test_the_checksum_is_the_files_and_the_coverage_its_own(
        self, tmp_path: Path, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        body = served(tmp_path, mock)
        probed = NetcdfProbe(downloader)(KEY, ListingEntry("a.nc", URL, modified=DAY))
        assert probed.checksum == f"md5:{hashlib.md5(body).hexdigest()}"
        assert (probed.coverage_start, probed.coverage_end) == (DAY, NEXT)

    def test_a_published_checksum_and_size_are_verified(
        self, tmp_path: Path, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        body = served(tmp_path, mock)
        entry = ListingEntry("a.nc", URL, size=len(body) + 1, checksum="md5:00")
        with pytest.raises(DataError):
            NetcdfProbe(downloader)(KEY, entry)

    def test_the_download_is_cached_for_the_build(
        self, tmp_path: Path, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        served(tmp_path, mock)
        probed = NetcdfProbe(downloader)(KEY, ListingEntry("a.nc", URL, modified=DAY))
        again = downloader.fetch(KEY, URL, checksum=probed.checksum)
        assert mock.routes[0].call_count == 1
        assert again.checksum == probed.checksum

    def test_a_provider_failure_passes_through(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(503)
        with pytest.raises(ProviderError):
            NetcdfProbe(downloader)(KEY, ListingEntry("a.nc", URL, modified=DAY))
