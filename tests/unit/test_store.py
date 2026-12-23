from datetime import date
from pathlib import Path

import numpy as np

from ecco_obs.model import RecordKey, Step
from ecco_obs.store import ChunkStore

KEY = RecordKey("SSH", Step.day(date(2024, 1, 1)), "TPOSE")


def test_a_written_chunk_is_invisible_until_committed(tmp_path: Path) -> None:
    store = ChunkStore(tmp_path)
    tmp = store.write_temp(KEY, "abc", np.ones(3))
    assert store.read(KEY) is None
    assert store.chunks() == {}
    store.commit(KEY, tmp)
    chunk = store.read(KEY)
    assert chunk is not None
    assert chunk[0] == "abc"
    np.testing.assert_array_equal(chunk[1], np.ones(3))


def test_commit_replaces_the_old_chunk(tmp_path: Path) -> None:
    store = ChunkStore(tmp_path)
    store.commit(KEY, store.write_temp(KEY, "old", np.zeros(3)))
    store.commit(KEY, store.write_temp(KEY, "new", np.ones(3)))
    assert [d for d, _ in store.chunks().values()] == ["new"]


def test_remove_temporaries(tmp_path: Path) -> None:
    store = ChunkStore(tmp_path / "store")
    assert store.remove_temporaries() == 0
    store.write_temp(KEY, "abc", np.ones(3))
    assert store.remove_temporaries() == 1
    assert list(store.root.rglob("*")) == list(store.root.rglob("*/"))  # directories only
