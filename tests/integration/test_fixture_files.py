from pathlib import Path

import netCDF4
import pytest

REPO = Path(__file__).parents[2]
GRID_FILES = sorted((REPO / "grids").glob("*.nc"))
GOLDEN_DIR = REPO / "tests" / "fixtures" / "golden"

EXPECTED_GRID_NAMES = {
    "ECCO_llc90",
    "ECCO_llc270",
    "ECCO_llc540",
    "TPOSE",
    "polar_stereo_n_25km_demo",
}


def _name(path: Path) -> str:
    with netCDF4.Dataset(path) as ds:
        return str(ds.getncattr("name"))


@pytest.mark.parametrize("path", GRID_FILES, ids=[p.name for p in GRID_FILES])
def test_grid_file_opens_and_has_a_name(path: Path) -> None:
    assert _name(path)


def test_grid_names_are_the_expected_unique_set() -> None:
    # A Grid's identity is its name attribute, not its filename, so check the names directly.
    names = [_name(p) for p in GRID_FILES]
    assert len(names) == len(set(names))
    assert set(names) == EXPECTED_GRID_NAMES


def test_golden_fixture_has_input_and_expected_output() -> None:
    names = sorted(p.name for p in GOLDEN_DIR.glob("*.nc"))
    assert names == [
        "golden_ECCO_llc90_ssha_NASA-SSH_alt_ref_simple_grid_v1_1_20260601.nc",
        "input_NASA-SSH_alt_ref_simple_grid_v1_1_20260601.nc",
    ]
    for name in names:
        with netCDF4.Dataset(GOLDEN_DIR / name) as ds:
            assert ds.variables
