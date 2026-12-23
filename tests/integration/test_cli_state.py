from datetime import timedelta
from pathlib import Path

import pytest

from ecco_obs import state
from ecco_obs.apply import apply
from ecco_obs.cli import main
from ecco_obs.model import DataError
from tests import fakes
from tests.fakes import START, FailOn, FakeSpec, daily_granules


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "ecco-obs.toml"
    path.write_text(
        'db_path = "state.db"\nstore_dir = "store"\nplans_dir = "plans"\ncache_dir = "cache"\nworkers = 2\n'
        "max_rebuild_share = 1.0\n"
    )
    return path


def run(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as exc:
        main(args)
    out = capsys.readouterr()
    code = exc.value.code
    assert isinstance(code, int)
    return code, out.out, out.err


def test_db_upgrade_creates_the_database(config: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(["--config", str(config), "db", "upgrade"], capsys)
    assert code == 0
    assert out == f"{config.parent / 'state.db'} is at the current migration\n"
    state.connect(config.parent / "state.db").close()


def test_status_before_upgrade_says_what_to_do(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(["--config", str(config), "status"], capsys)
    assert code == 1
    assert "ecco-obs db upgrade" in err


def test_status_of_an_empty_database(config: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(["--config", str(config), "db", "upgrade"], capsys)
    code, out, _ = run(["--config", str(config), "status"], capsys)
    assert code == 0
    assert out == "No runs yet.\nNo Records yet.\n"


def test_status_shows_the_latest_run_and_record_counts(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["--config", str(config), "db", "upgrade"], capsys)
    cfg = fakes.settings(config.parent, max_rebuild_share=1.0)
    spec = FakeSpec(grids={"ECCO_llc90": "h90"})
    apply(cfg, [spec], {"SSH": daily_granules(3)}, FailOn(DataError, frozenset({START})))
    code, out, _ = run(["--config", str(config), "status"], capsys)
    assert code == 0
    lines = out.splitlines()
    assert lines[0].startswith("Latest run ")
    assert lines[0].endswith(": failures")
    assert lines[1:] == [
        "",
        "Dataset  Grid        built  failed",
        "SSH      ECCO_llc90      2       1",
    ]


def test_status_shows_a_run_in_progress(config: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(["--config", str(config), "db", "upgrade"], capsys)
    db = state.connect(config.parent / "state.db")
    run_id = state.start_run(db)
    db.close()
    _, out, _ = run(["--config", str(config), "status"], capsys)
    assert out.startswith(f"Latest run {run_id}, started ")
    assert ", still running\n" in out


def test_a_missing_config_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(["--config", str(tmp_path / "none.toml"), "status"], capsys)
    assert code == 1
    assert "not found" in err


def test_run_durations_are_shown_in_whole_seconds(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["--config", str(config), "db", "upgrade"], capsys)
    clock = fakes.Clock()
    db = state.connect(config.parent / "state.db", clock)
    run_id = state.start_run(db)
    clock.advance(timedelta(minutes=3, seconds=4, microseconds=5))
    state.finish_run(db, run_id, "ok")
    db.close()
    _, out, _ = run(["--config", str(config), "status"], capsys)
    assert out.splitlines()[0] == (
        f"Latest run {run_id}, started 2026-01-05 06:17Z, took 0:03:04: ok"
    )


def test_status_lists_records_built_from_withdrawn_granules(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(["--config", str(config), "db", "upgrade"], capsys)
    cfg = fakes.settings(config.parent)
    granules = daily_granules(3)
    apply(cfg, [FakeSpec(grids={"ECCO_llc90": "h90"})], {"SSH": granules}, fakes.build_ok)
    db = state.connect(cfg.db_path)
    run_id = state.start_run(db)
    for g in granules:
        state.granule_listed(db, run_id, g)
    state.granule_withdrawn(db, run_id, granules[1].key, "missing from a complete listing")
    db.close()
    _, out, _ = run(["--config", str(config), "status"], capsys)
    assert out.splitlines()[-3:] == [
        "",
        "1 Record built from a withdrawn Granule:",
        "  SSH ECCO_llc90 2024-01-02 (g1)",
    ]
