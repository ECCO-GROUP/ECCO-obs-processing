import sqlite3
from pathlib import Path

from ecco_obs.state import downgrade, schema_drift, upgrade

CURRENT_STATE = {"run", "event", "granule", "record"}


def tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {name for (name,) in rows} - {"alembic_version"}


def test_upgrade_creates_every_table(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db)
    assert tables(db) == CURRENT_STATE


def test_migrations_match_the_table_definitions(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db)
    assert schema_drift(db) == []


def test_downgrade_to_empty_and_back(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db)
    downgrade(db, "base")
    assert tables(db) == set()
    upgrade(db)
    assert tables(db) == CURRENT_STATE


def test_upgrade_twice_is_a_no_op(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db)
    upgrade(db)
    assert tables(db) == CURRENT_STATE


def test_database_uses_wal(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_0002_lists_existing_granules_under_their_own_id(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    upgrade(db, "0001")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO granule VALUES ('podaac', 'C1', 'g1.nc', '1', 'provider_revision', "
            "'2024-03-05T00:00:00+00:00', '2024-03-06T00:00:00+00:00', 'https://x/g1.nc', "
            "NULL, 0, '2026-01-05T00:00:00+00:00')"
        )
    upgrade(db)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT name, modified, size FROM granule").fetchone()
    assert row == ("g1.nc", None, None)
    downgrade(db, "0001")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT id FROM granule").fetchall() == [("g1.nc",)]
