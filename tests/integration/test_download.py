import base64
import hashlib
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx

from ecco_obs.download import Downloader, netrc_credentials
from ecco_obs.model import DataError, GranuleKey, ProviderError

KEY = GranuleKey("podaac", "C1", "AVHRR/20240305.nc")
URL = "https://data.example.org/avhrr/20240305.nc"
URS = "https://urs.earthdata.nasa.gov/oauth/authorize?client_id=x"
BODY = b"netcdf bytes " * 1000
MD5 = f"md5:{hashlib.md5(BODY).hexdigest()}"
SHA256 = f"sha256:{hashlib.sha256(BODY).hexdigest()}"

CREDENTIALS = {"urs.earthdata.nasa.gov": ("ecco", "secret")}


class _Broken(httpx.SyncByteStream):
    def __init__(self, chunks: Callable[[], Iterator[bytes]]) -> None:
        self.chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        return self.chunks()


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
def downloader(tmp_path: Path) -> Iterator[Downloader]:
    with Downloader(tmp_path / "cache", timedelta(seconds=5), CREDENTIALS.get) as d:
        yield d


class TestFetch:
    def test_a_download_is_checksummed_and_cached(
        self, mock: respx.MockRouter, downloader: Downloader, tmp_path: Path
    ) -> None:
        mock.get(URL).respond(200, content=BODY)
        got = downloader.fetch(KEY, URL)
        assert (got.checksum, got.size) == (MD5, len(BODY))
        assert got.path.read_bytes() == BODY
        assert got.path.is_relative_to(tmp_path / "cache")
        assert got.path.name == "20240305.nc"

    def test_a_second_request_for_the_same_revision_is_served_from_cache(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        route = mock.get(URL).respond(200, content=BODY)
        first = downloader.fetch(KEY, URL)
        again = downloader.fetch(KEY, URL, checksum=MD5)
        assert again == first
        assert route.call_count == 1

    def test_a_cached_file_survives_a_new_downloader(
        self, mock: respx.MockRouter, tmp_path: Path
    ) -> None:
        route = mock.get(URL).respond(200, content=BODY)
        with Downloader(tmp_path / "cache", timedelta(seconds=5), CREDENTIALS.get) as d:
            d.fetch(KEY, URL)
        with Downloader(tmp_path / "cache", timedelta(seconds=5), CREDENTIALS.get) as d:
            d.fetch(KEY, URL, checksum=MD5)
        assert route.call_count == 1

    def test_a_published_checksum_is_verified_with_its_algorithm(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(200, content=BODY)
        assert downloader.fetch(KEY, URL, checksum=SHA256).checksum == SHA256

    def test_each_revision_has_its_own_cache_entry(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).mock(
            side_effect=[httpx.Response(200, content=BODY), httpx.Response(200, content=b"v2")]
        )
        old = downloader.fetch(KEY, URL)
        new = downloader.fetch(KEY, URL)
        assert old.path != new.path
        assert old.path.read_bytes() == BODY

    def test_an_id_with_slashes_stays_inside_the_cache(
        self, mock: respx.MockRouter, downloader: Downloader, tmp_path: Path
    ) -> None:
        mock.get(URL).respond(200, content=BODY)
        key = GranuleKey("podaac", "C1", "../../escape")
        got = downloader.fetch(key, URL)
        assert got.path.resolve().is_relative_to((tmp_path / "cache").resolve())

    def test_no_temporary_file_is_left_behind(
        self, mock: respx.MockRouter, downloader: Downloader, tmp_path: Path
    ) -> None:
        mock.get(URL).mock(
            side_effect=[httpx.Response(200, content=BODY), httpx.Response(200, content=b"x")]
        )
        downloader.fetch(KEY, URL)
        with pytest.raises(DataError):
            downloader.fetch(KEY, URL, checksum=MD5.replace("md5:", "md5:0"))
        files = [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]
        assert len(files) == 1


class TestDataFailures:
    def test_a_checksum_mismatch_is_a_data_failure(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(200, content=b"something else")
        with pytest.raises(DataError, match="checksum"):
            downloader.fetch(KEY, URL, checksum=MD5)

    def test_a_size_mismatch_is_a_data_failure(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(200, content=BODY)
        with pytest.raises(DataError, match="size"):
            downloader.fetch(KEY, URL, size=len(BODY) + 1)

    def test_an_unknown_checksum_algorithm_is_a_data_failure(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        route = mock.get(URL).respond(200, content=BODY)
        with pytest.raises(DataError, match="crc99"):
            downloader.fetch(KEY, URL, checksum="crc99:00")
        assert route.call_count == 0


class TestProviderFailures:
    def test_a_timeout_is_a_provider_failure(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(ProviderError, match="slow"):
            downloader.fetch(KEY, URL)

    def test_a_connection_dropped_mid_file_is_a_provider_failure(
        self, mock: respx.MockRouter, downloader: Downloader, tmp_path: Path
    ) -> None:
        def body() -> Iterator[bytes]:
            yield BODY[:100]
            raise httpx.RemoteProtocolError("peer closed connection")

        mock.get(URL).respond(200, stream=_Broken(body))
        with pytest.raises(ProviderError, match="peer closed"):
            downloader.fetch(KEY, URL)
        assert not [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]

    @pytest.mark.parametrize("status", [500, 503, 404, 429])
    def test_an_error_status_is_a_provider_failure(
        self, mock: respx.MockRouter, downloader: Downloader, status: int
    ) -> None:
        mock.get(URL).respond(status)
        with pytest.raises(ProviderError, match=str(status)):
            downloader.fetch(KEY, URL)

    @pytest.mark.parametrize("status", [401, 403])
    def test_refused_credentials_name_the_netrc(
        self, mock: respx.MockRouter, downloader: Downloader, status: int
    ) -> None:
        mock.get(URL).respond(status)
        with pytest.raises(ProviderError, match=r"\.netrc"):
            downloader.fetch(KEY, URL)

    def test_a_redirect_loop_is_a_provider_failure(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(302, headers={"Location": URL})
        with pytest.raises(ProviderError, match="redirect"):
            downloader.fetch(KEY, URL)


class TestEarthdataLogin:
    def test_credentials_go_only_to_the_host_they_are_for(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        # Earthdata's flow: the data host sends us to log in, the login host sends us back
        # with a code, and the data host trades it for its own session cookie.
        callback = "https://data.example.org/login"
        data = mock.get(URL).mock(
            side_effect=[
                httpx.Response(302, headers={"Location": URS}),
                httpx.Response(200, content=BODY),
            ]
        )
        login = mock.get(URS).respond(302, headers={"Location": callback})
        back = mock.get(callback).respond(
            302, headers={"Location": URL, "Set-Cookie": "session=abc; Path=/"}
        )
        assert downloader.fetch(KEY, URL).checksum == MD5
        assert login.calls.last.request.headers["Authorization"] == basic("ecco", "secret")
        assert "Authorization" not in back.calls.last.request.headers
        assert all("Authorization" not in c.request.headers for c in data.calls)
        assert data.calls[1].request.headers["Cookie"] == "session=abc"

    def test_credentials_are_never_sent_over_plain_http(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        plain = "http://urs.earthdata.nasa.gov/login"
        mock.get(URL).respond(302, headers={"Location": plain})
        login = mock.get(plain).respond(200, content=BODY)
        downloader.fetch(KEY, URL)
        assert "Authorization" not in login.calls.last.request.headers

    def test_a_relative_redirect_is_followed(
        self, mock: respx.MockRouter, downloader: Downloader
    ) -> None:
        mock.get(URL).respond(302, headers={"Location": "/avhrr/v2/20240305.nc"})
        mock.get("https://data.example.org/avhrr/v2/20240305.nc").respond(200, content=BODY)
        assert downloader.fetch(KEY, URL).size == len(BODY)


class TestNetrc:
    def test_reads_the_login_for_a_host(self, tmp_path: Path) -> None:
        path = tmp_path / "netrc"
        path.write_text("machine urs.earthdata.nasa.gov login ecco password secret\n")
        path.chmod(0o600)
        lookup = netrc_credentials(path)
        assert lookup("urs.earthdata.nasa.gov") == ("ecco", "secret")
        assert lookup("example.org") is None

    def test_a_missing_file_has_no_credentials(self, tmp_path: Path) -> None:
        assert netrc_credentials(tmp_path / "none")("urs.earthdata.nasa.gov") is None
