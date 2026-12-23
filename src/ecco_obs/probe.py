"""Read a downloaded Granule's checksum and coverage from the file itself (ADR 0007).

Coverage comes from the ACDD attributes `time_coverage_start` and `time_coverage_end`, else
from the time variable and its CF bounds. Never from the filename.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import netCDF4
import numpy as np

from ecco_obs.discovery import Probed
from ecco_obs.download import Downloader
from ecco_obs.listing import ListingEntry
from ecco_obs.model import DataError, GranuleKey

# Calendars whose dates are real UTC dates; model calendars (noleap, 360_day) are not.
_REAL_CALENDARS = {"standard", "gregorian", "proleptic_gregorian"}


class NetcdfProbe:
    """Download a listed file into the cache, then checksum and date it."""

    def __init__(self, downloader: Downloader) -> None:
        self.downloader = downloader

    def __call__(self, key: GranuleKey, entry: ListingEntry) -> Probed:
        """Return the file's checksum and coverage; raises ProviderError or DataError."""
        fetched = self.downloader.fetch(key, entry.url, entry.checksum, entry.size)
        start, end = coverage(fetched.path)
        return Probed(fetched.checksum, start, end)


def coverage(path: Path) -> tuple[datetime, datetime]:
    """Return the UTC time range a netCDF file covers; an instant gives start == end."""
    try:
        ds = netCDF4.Dataset(path)
    except OSError as exc:
        raise DataError(f"{path.name}: not a readable netCDF file: {exc}") from exc
    with ds:
        attrs = ds.ncattrs()
        if "time_coverage_start" in attrs and "time_coverage_end" in attrs:
            start = _iso(ds.getncattr("time_coverage_start"), path)
            end = _iso(ds.getncattr("time_coverage_end"), path)
        elif "time" in ds.variables:
            start, end = _time_variable(ds, path)
        else:
            raise DataError(
                f"{path.name}: no time_coverage_start and time_coverage_end, and no time variable"
            )
    if end < start:
        raise DataError(f"{path.name}: coverage ends before it starts ({start} to {end})")
    return start, end


def _iso(value: object, path: Path) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise DataError(f"{path.name}: cannot read time {value!r}") from exc
    # ACDD times are UTC; a producer that leaves the zone off still means UTC.
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _time_variable(ds: netCDF4.Dataset, path: Path) -> tuple[datetime, datetime]:
    var = ds.variables["time"]
    names = var.ncattrs()
    if "units" not in names:
        raise DataError(f"{path.name}: time variable has no units")
    calendar = str(var.getncattr("calendar")) if "calendar" in names else "standard"
    if calendar not in _REAL_CALENDARS:
        raise DataError(f"{path.name}: time uses the {calendar} calendar, not real dates")
    # A bounds attribute naming a missing variable is read as no bounds.
    bounds = str(var.getncattr("bounds")) if "bounds" in names else ""
    source = ds.variables.get(bounds, var)
    values = np.asarray(source[:], dtype="f8")
    if values.size == 0:
        raise DataError(f"{path.name}: time variable has no values")
    units = str(var.getncattr("units"))
    return _date(float(values.min()), units, calendar), _date(float(values.max()), units, calendar)


def _date(value: float, units: str, calendar: str) -> datetime:
    decoded = netCDF4.num2date(
        [value], units, calendar, only_use_cftime_datetimes=False, only_use_python_datetimes=True
    )
    # A list in gives an array out; the stub allows a bare datetime too.
    d = decoded if isinstance(decoded, datetime) else decoded[0]
    # num2date gives a naive time in the units' reference, which CF takes as UTC.
    return datetime(d.year, d.month, d.day, d.hour, d.minute, d.second, d.microsecond, tzinfo=UTC)
