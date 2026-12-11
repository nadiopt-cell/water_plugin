"""Тесты загрузки тайлов (без сети: подменяем ``urlopen`` фейковым сервером)."""

from __future__ import annotations

import io
import urllib.error
from pathlib import Path

import pytest

from gsw_tools.core import download
from gsw_tools.core.constants import V1_5_2024
from gsw_tools.core.tiles import Tile, tile_url

URL = "https://example.invalid/occurrence_40E_50N_v1_5_2024.tif"


class Headers(dict):
    """Заголовки без учёта регистра, как в http.client."""

    def __init__(self, data=None):
        super().__init__({str(k).lower(): v for k, v in (data or {}).items()})

    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers=None):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = Headers(headers or {"Content-Length": str(len(body))})

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args) -> bool:
        return False


class FakeServer:
    """Мини-сервер: файлы в памяти, 404, обрывы, поддержка Range."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, str | None]] = []
        self.ignore_range = False
        self.truncate_bytes = 0
        self.fail_gets = 0
        self.fail_heads = 0

    def urlopen(self, request, timeout=None):
        url = request.full_url
        method = request.get_method()
        headers = {str(k).lower(): v for k, v in request.headers.items()}
        self.requests.append((method, url, headers.get("range")))

        if method == "HEAD" and self.fail_heads > 0:
            self.fail_heads -= 1
            raise urllib.error.URLError("head boom")
        if method != "HEAD" and self.fail_gets > 0:
            self.fail_gets -= 1
            raise urllib.error.URLError("get boom")

        if url not in self.files:
            raise urllib.error.HTTPError(url, 404, "Not Found", Headers(), None)

        body = self.files[url]
        if method == "HEAD":
            return FakeResponse(b"", 200, {"Content-Length": str(len(body))})

        range_header = headers.get("range")
        if range_header and not self.ignore_range:
            start = int(range_header.split("=")[1].split("-")[0])
            chunk = body[start:]
            return FakeResponse(
                chunk,
                206,
                {
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}",
                },
            )
        payload = body[: len(body) - self.truncate_bytes] if self.truncate_bytes else body
        return FakeResponse(payload, 200, {"Content-Length": str(len(body))})

    def gets(self) -> list[tuple]:
        return [item for item in self.requests if item[0] == "GET"]


class FakeFeedback:
    def __init__(self, cancel_after: int | None = None) -> None:
        self.progress: list[int] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.cancel_after = cancel_after
        self._checks = 0

    def setProgress(self, value: int) -> None:  # noqa: N802
        self.progress.append(value)

    def isCanceled(self) -> bool:  # noqa: N802
        self._checks += 1
        return self.cancel_after is not None and self._checks > self.cancel_after

    def pushInfo(self, message: str) -> None:  # noqa: N802
        self.infos.append(message)

    def pushWarning(self, message: str) -> None:  # noqa: N802
        self.warnings.append(message)


@pytest.fixture
def server(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr("gsw_tools.core.download.urllib.request.urlopen", fake.urlopen)
    monkeypatch.setattr("gsw_tools.core.download.time.sleep", lambda *_args: None)
    return fake


class TestDownloadTile:
    def test_download_then_cache(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        dest = tmp_path / "a.tif"

        first = download.download_tile(URL, dest)
        assert first.status == download.STATUS_DOWNLOADED
        assert dest.read_bytes() == b"0123456789"

        second = download.download_tile(URL, dest)
        assert second.status == download.STATUS_CACHED
        assert len(server.gets()) == 1

    def test_missing_file_returns_missing(self, server, tmp_path: Path) -> None:
        outcome = download.download_tile("https://example.invalid/none.tif", tmp_path / "a.tif")
        assert outcome.status == download.STATUS_MISSING
        assert not (tmp_path / "a.tif").exists()

    def test_resume_from_part_file(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        dest = tmp_path / "a.tif"
        dest.with_name("a.tif.part").write_bytes(b"0123")

        outcome = download.download_tile(URL, dest)

        assert outcome.status == download.STATUS_DOWNLOADED
        assert dest.read_bytes() == b"0123456789"
        assert server.gets()[-1][2] == "bytes=4-"

    def test_server_ignores_range(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        server.ignore_range = True
        dest = tmp_path / "a.tif"
        dest.with_name("a.tif.part").write_bytes(b"0123")

        outcome = download.download_tile(URL, dest)

        assert outcome.status == download.STATUS_DOWNLOADED
        assert dest.read_bytes() == b"0123456789"

    def test_retry_after_head_error(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"abcdef"
        server.fail_heads = 1

        outcome = download.download_tile(URL, tmp_path / "a.tif")

        assert outcome.status == download.STATUS_DOWNLOADED

    def test_retry_after_get_error(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"abcdef"
        server.fail_gets = 1

        outcome = download.download_tile(URL, tmp_path / "a.tif")

        assert outcome.status == download.STATUS_DOWNLOADED

    def test_permanent_failure(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"abcdef"
        server.fail_gets = 10
        dest = tmp_path / "a.tif"

        outcome = download.download_tile(URL, dest, retries=2)

        assert outcome.status == download.STATUS_FAILED
        assert outcome.message
        assert not dest.exists()

    def test_truncated_response_is_resumed(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        server.truncate_bytes = 2  # первый ответ короче обещанного
        dest = tmp_path / "a.tif"

        outcome = download.download_tile(URL, dest)

        assert outcome.status == download.STATUS_DOWNLOADED
        assert dest.read_bytes() == b"0123456789"
        assert server.gets()[-1][2] == "bytes=8-"

    def test_complete_part_file_is_renamed_without_download(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        dest = tmp_path / "a.tif"
        dest.with_name("a.tif.part").write_bytes(b"0123456789")

        outcome = download.download_tile(URL, dest)

        assert outcome.status == download.STATUS_DOWNLOADED
        assert dest.read_bytes() == b"0123456789"
        assert not server.gets()

    def test_cancel_removes_part_file(self, server, tmp_path: Path) -> None:
        server.files[URL] = b"0123456789"
        dest = tmp_path / "a.tif"
        part = dest.with_name("a.tif.part")
        part.write_bytes(b"0123")

        with pytest.raises(download.DownloadCanceled):
            download.download_tile(URL, dest, should_cancel=lambda: True)

        assert not part.exists()
        assert not dest.exists()


class TestFetchTiles:
    def test_fetches_all_layers_and_reports_progress(self, server, tmp_path: Path) -> None:
        tiles = [Tile(10, 20), Tile(0, 20)]
        layers = ["occurrence", "extent"]
        for tile in tiles:
            for layer in layers:
                server.files[tile_url(tile, layer)] = b"x" * 1024

        feedback = FakeFeedback()
        results = download.fetch_tiles(tiles, layers, tmp_path, V1_5_2024, feedback=feedback)

        assert len(results) == 4
        assert all(result.ok for result in results)
        assert feedback.progress[-1] == 100
        assert feedback.progress == sorted(feedback.progress)
        for result in results:
            assert result.path is not None
            assert result.path.exists()
            assert result.path.parent.name == result.layer
            assert V1_5_2024.key in str(result.path)

    def test_missing_tile_is_skipped(self, server, tmp_path: Path) -> None:
        server.files[tile_url(Tile(10, 20), "occurrence")] = b"data"
        feedback = FakeFeedback()

        results = download.fetch_tiles(
            [Tile(10, 20), Tile(0, 20)], ["occurrence"], tmp_path, feedback=feedback
        )

        assert [result.status for result in results] == [
            download.STATUS_DOWNLOADED,
            download.STATUS_MISSING,
        ]
        assert any("missing" in message for message in feedback.infos)
        assert download.group_paths(results) == {"occurrence": [results[0].path]}

    def test_cancel_propagates(self, server, tmp_path: Path) -> None:
        server.files[tile_url(Tile(10, 20), "occurrence")] = b"data" * 1000
        feedback = FakeFeedback(cancel_after=0)

        with pytest.raises(download.DownloadCanceled):
            download.fetch_tiles([Tile(10, 20)], ["occurrence"], tmp_path, feedback=feedback)

    def test_group_paths_skips_failures(self) -> None:
        results = [
            download.TileFetchResult(Tile(0, 10), "extent", Path("a"), download.STATUS_DOWNLOADED),
            download.TileFetchResult(Tile(0, 10), "extent", None, download.STATUS_FAILED),
            download.TileFetchResult(Tile(10, 10), "extent", Path("b"), download.STATUS_CACHED),
        ]
        assert download.group_paths(results) == {"extent": [Path("a"), Path("b")]}


class TestEstimate:
    def test_estimate_size(self) -> None:
        tiles = [Tile(10, 20), Tile(0, 20)]
        assert download.estimate_size_mb(tiles, ["occurrence", "extent"]) == pytest.approx(126.0)

    def test_needs_confirmation(self) -> None:
        assert download.needs_confirmation(4) is False
        assert download.needs_confirmation(5) is True

    def test_human_mb(self) -> None:
        assert download.human_mb(850) == "850 MB"
        assert download.human_mb(2048) == "2.0 GB"

    def test_cache_path_layout(self, tmp_path: Path) -> None:
        path = download.cache_path(tmp_path, Tile(40, 50), "occurrence", V1_5_2024)
        assert path == (
            tmp_path
            / V1_5_2024.key
            / "occurrence"
            / "occurrence_40E_50N_v1_5_2024.tif"
        )