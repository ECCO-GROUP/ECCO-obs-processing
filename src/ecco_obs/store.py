"""A stand-in Record store: one numpy file per Record, until the Zarr store (04).

Each chunk carries the digest of the fingerprint it was built at, so the store can be checked
against the database without trusting either.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import numpy as np
import numpy.typing as npt

from ecco_obs.model import RecordKey

_TMP = ".tmp"


class ChunkStore:
    """Chunks under one directory, written via a temporary file and rename."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, key: RecordKey) -> Path:
        """Where a Record's chunk lives."""
        step = key.step
        return self.root / key.dataset / key.grid / step.cadence.value / f"{step.first_day}.npz"

    def write_temp(self, key: RecordKey, digest: str, data: npt.ArrayLike) -> Path:
        """Write a chunk beside its final path, not yet visible to readers."""
        final = self.path(key)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f"{final.name}.{uuid.uuid4().hex}{_TMP}")
        with tmp.open("wb") as f:
            np.savez(f, data=np.asarray(data), fingerprint=np.str_(digest))
            f.flush()
            os.fsync(f.fileno())
        return tmp

    def commit(self, key: RecordKey, tmp: Path) -> None:
        """Move a written chunk into place, replacing the old one in one step."""
        final = self.path(key)
        tmp.replace(final)
        # The rename lives in the directory; without this a power loss can undo it after the
        # database has recorded the chunk as built.
        fd = os.open(final.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def read(self, key: RecordKey) -> tuple[str, np.ndarray] | None:
        """Return the digest and data of a Record's chunk, or None if there is none."""
        try:
            with np.load(self.path(key)) as z:
                return str(z["fingerprint"]), z["data"]
        except FileNotFoundError:
            return None

    def remove_temporaries(self) -> int:
        """Delete chunks a killed run left half written; safe only while holding the lock."""
        if not self.root.exists():
            return 0
        leftovers = list(self.root.rglob(f"*{_TMP}"))
        for p in leftovers:
            p.unlink()
        return len(leftovers)

    def chunks(self) -> dict[Path, tuple[str, np.ndarray]]:
        """Every committed chunk, by path relative to the root."""
        found = {}
        for p in sorted(self.root.rglob("*.npz")):
            with np.load(p) as z:
                found[p.relative_to(self.root)] = (str(z["fingerprint"]), z["data"])
        return found
