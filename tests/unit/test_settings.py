from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from ecco_obs.settings import Settings, load

REPO = Path(__file__).parents[2]


def write(path: Path, body: str) -> Path:
    path.write_text(body)
    return path


def test_the_example_file_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ECCO_OBS_WORKERS", raising=False)
    cfg = load(REPO / "ecco-obs.example.toml")
    assert cfg.db_path.is_absolute()
    assert (cfg.max_rebuilds, cfg.max_rebuild_share) == (500, 0.10)
    assert cfg.max_withdrawal_share == 0.05
    assert cfg.cache_dir.is_absolute()


def test_relative_paths_are_relative_to_the_file(tmp_path: Path) -> None:
    path = write(
        tmp_path / "c.toml",
        'db_path = "state.db"\nstore_dir = "/data/store"\nplans_dir = "plans"\n',
    )
    cfg = load(path)
    assert cfg.db_path == tmp_path / "state.db"
    assert cfg.store_dir == Path("/data/store")
    assert cfg.plans_dir == tmp_path / "plans"
    assert cfg.cache_dir == tmp_path / "cache"


def test_environment_overrides_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(
        tmp_path / "c.toml", 'db_path = "a"\nstore_dir = "b"\nplans_dir = "c"\nworkers = 2\n'
    )
    monkeypatch.setenv("ECCO_OBS_WORKERS", "8")
    assert load(path).workers == 8


def test_path_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(tmp_path / "c.toml", 'db_path = "a"\nstore_dir = "b"\nplans_dir = "c"\n')
    monkeypatch.setenv("ECCO_OBS_CONFIG", str(path))
    assert load().db_path == tmp_path / "a"


def test_a_missing_file_names_the_example(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"ecco-obs\.example\.toml"):
        load(tmp_path / "none.toml")


def test_unknown_keys_are_refused(tmp_path: Path) -> None:
    path = write(
        tmp_path / "c.toml", 'db_path = "a"\nstore_dir = "b"\nplans_dir = "c"\nworker = 2\n'
    )
    with pytest.raises(ValidationError, match="worker"):
        load(path)


def test_lock_sits_beside_the_database(tmp_path: Path) -> None:
    cfg = Settings(db_path=tmp_path / "state.db", store_dir=tmp_path, plans_dir=tmp_path)
    assert cfg.lock_path == tmp_path / "state.db.lock"
    assert cfg.task_timeout == timedelta(hours=2)


def test_download_timeout_reads_iso_8601(tmp_path: Path) -> None:
    path = write(
        tmp_path / "c.toml",
        'db_path = "a"\nstore_dir = "b"\nplans_dir = "c"\ndownload_timeout = "PT30S"\n',
    )
    assert load(path).download_timeout == timedelta(seconds=30)
