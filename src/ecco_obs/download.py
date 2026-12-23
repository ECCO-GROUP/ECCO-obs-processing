"""Download Granules into a cache, verified against what the provider published.

Redirects are followed here rather than by httpx, so credentials from `.netrc` go only to the
host they are for and only over HTTPS. Earthdata sends a download to its login host and back;
the session cookie the data host then sets is kept for the rest of the run.
"""

from __future__ import annotations

import base64
import hashlib
import netrc
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Self

import httpx

from ecco_obs.model import DataError, GranuleKey, ProviderError

# A login and password for a host, or None.
type Credentials = Callable[[str], tuple[str, str] | None]

_ALGORITHMS = {
    "md5": hashlib.md5,
    "sha1": hashlib.sha1,
    "sha256": hashlib.sha256,
    "sha512": hashlib.sha512,
}
_DEFAULT = "md5"
_MAX_REDIRECTS = 10
_TMP = ".tmp"


def netrc_credentials(path: Path | None = None) -> Credentials:
    """Look up logins in a netrc file (default `~/.netrc`); a missing file has none."""
    path = path or Path.home() / ".netrc"
    if not path.is_file():
        return lambda host: None
    entries = netrc.netrc(path)

    def lookup(host: str) -> tuple[str, str] | None:
        found = entries.authenticators(host)
        return None if found is None else (found[0], found[2])

    return lookup


@dataclass(frozen=True)
class Fetched:
    """A cached download and what it was verified as."""

    path: Path
    checksum: str
    size: int


class Downloader:
    """Fetches files over one HTTP client; use as a context manager."""

    def __init__(self, cache_dir: Path, timeout: timedelta, credentials: Credentials) -> None:
        self.cache_dir = cache_dir
        self.credentials = credentials
        self._client = httpx.Client(timeout=timeout.total_seconds(), follow_redirects=False)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._client.close()

    def fetch(
        self, key: GranuleKey, url: str, checksum: str | None = None, size: int | None = None
    ) -> Fetched:
        """Return the cached file for this revision, downloading it if not yet cached.

        Without a published checksum the revision is unknown until the file is read, so it is
        always downloaded and checksummed with md5.
        """
        algorithm = _DEFAULT if checksum is None else checksum.partition(":")[0]
        if algorithm not in _ALGORITHMS:
            raise DataError(f"{key.id}: unsupported checksum algorithm {algorithm}")
        name = PurePosixPath(httpx.URL(url).path).name or "granule"
        if checksum is not None:
            cached = self._path(key, checksum, name)
            if cached.is_file():
                return Fetched(cached, checksum, cached.stat().st_size)
        directory = self._granule_dir(key)
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / f"{uuid.uuid4().hex}{_TMP}"
        try:
            got, got_size = self._download(url, tmp, algorithm)
            if size is not None and got_size != size:
                raise DataError(f"{key.id}: size {got_size} bytes, provider says {size}")
            if checksum is not None and got != checksum:
                raise DataError(f"{key.id}: checksum {got}, provider says {checksum}")
            final = self._path(key, got, name)
            final.parent.mkdir(parents=True, exist_ok=True)
            tmp.replace(final)
        finally:
            tmp.unlink(missing_ok=True)
        _fsync_dir(final.parent)
        return Fetched(final, got, got_size)

    def _granule_dir(self, key: GranuleKey) -> Path:
        # Ids may hold slashes or dots, so the directory is a digest of the identity.
        digest = hashlib.sha256(f"{key.provider}\0{key.collection}\0{key.id}".encode()).hexdigest()
        return self.cache_dir / key.provider / digest[:32]

    def _path(self, key: GranuleKey, checksum: str, name: str) -> Path:
        return self._granule_dir(key) / checksum.replace(":", "-") / name

    def _download(self, url: str, tmp: Path, algorithm: str) -> tuple[str, int]:
        target = httpx.URL(url)
        for _ in range(_MAX_REDIRECTS + 1):
            request = self._client.build_request("GET", target, headers=self._auth(target))
            try:
                response = self._client.send(request, stream=True)
            except httpx.HTTPError as exc:
                raise ProviderError(f"{target}: {exc}") from exc
            try:
                if response.is_redirect:
                    target = target.join(response.headers["Location"])
                    continue
                _check_status(response)
                return _save(response, tmp, algorithm)
            finally:
                response.close()
        raise ProviderError(f"{url}: more than {_MAX_REDIRECTS} redirects")

    def _auth(self, url: httpx.URL) -> dict[str, str]:
        if url.scheme != "https" or (found := self.credentials(url.host)) is None:
            return {}
        token = base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()
        return {"Authorization": f"Basic {token}"}


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status in (401, 403):
        raise ProviderError(
            f"{response.url}: {status}; check the login for {response.url.host} in ~/.netrc"
        )
    if not response.is_success:
        raise ProviderError(f"{response.url}: {status} {response.reason_phrase}")


def _save(response: httpx.Response, tmp: Path, algorithm: str) -> tuple[str, int]:
    digest = _ALGORITHMS[algorithm]()
    size = 0
    try:
        with tmp.open("wb") as f:
            for chunk in response.iter_bytes():
                digest.update(chunk)
                size += len(chunk)
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
    except httpx.HTTPError as exc:
        raise ProviderError(f"{response.url}: {exc}") from exc
    return f"{algorithm}:{digest.hexdigest()}", size


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
