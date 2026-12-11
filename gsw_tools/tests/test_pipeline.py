"""Тесты конвейера: подготовка источников без GDAL и сети."""

from __future__ import annotations

from pathlib import Path

import pytest

from gsw_tools.core import pipeline
from gsw_tools.core.constants import V1_5_2024
from gsw_tools.core.tiles import Tile, tile_url


class FakeFeedback:
    def __init__(self) -> None:
        self.progress: list[int] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []

    def setProgress(self, value: int) -> None:  # noqa: N802
        self.progress.append(value)

    def isCanceled(self) -> bool:  # noqa: N802
        return False

    def pushInfo(self, message: str) -> None:  # noqa: N802
        self.infos.append(message)

    def pushWarning(self, message: str) -> None:  # noqa: N802
        self.warnings.append(message)


def test_vsicurl_sources_use_plain_url_for_head(monkeypatch, tmp_path: Path) -> None:
    """HEAD должен идти на обычный https-адрес, а в источники — /vsicurl/."""
    tile = Tile(10, 20)
    expected_url = tile_url(tile, "occurrence", V1_5_2024)
    seen: list[str] = []

    def fake_remote_size(url: str, timeout: float = 30.0) -> int:
        seen.append(url)
        return 123

    monkeypatch.setattr(pipeline.download, "remote_size", fake_remote_size)
    feedback = FakeFeedback()

    sources = pipeline.fetch_sources(
        [tile], ["occurrence"], V1_5_2024, pipeline.MODE_VSICURL, tmp_path, feedback
    )

    assert seen == [expected_url]
    assert sources == {"occurrence": [f"/vsicurl/{expected_url}"]}
    assert feedback.warnings == []


def test_vsicurl_skips_missing_tiles(monkeypatch, tmp_path: Path) -> None:
    def fake_remote_size(url: str, timeout: float = 30.0):
        return None

    monkeypatch.setattr(pipeline.download, "remote_size", fake_remote_size)
    feedback = FakeFeedback()

    sources = pipeline.fetch_sources(
        [Tile(10, 20)], ["extent"], V1_5_2024, pipeline.MODE_VSICURL, tmp_path, feedback
    )

    assert sources == {}
    assert any("no tiles with data" in message for message in feedback.warnings)


def test_vsicurl_network_error_is_reported(monkeypatch, tmp_path: Path) -> None:
    def fake_remote_size(url: str, timeout: float = 30.0):
        raise pipeline.download.DownloadError("boom")

    monkeypatch.setattr(pipeline.download, "remote_size", fake_remote_size)
    feedback = FakeFeedback()

    sources = pipeline.fetch_sources(
        [Tile(10, 20)], ["extent"], V1_5_2024, pipeline.MODE_VSICURL, tmp_path, feedback
    )

    assert sources == {}
    assert "boom" in feedback.warnings


def test_metric_fields_have_short_names() -> None:
    """Имена атрибутов должны влезать в ограничение Shapefile (10 символов)."""
    for name, label in pipeline.METRIC_FIELDS:
        assert len(name) <= 10, name
        assert label


def test_zone_rows_requires_transitions() -> None:
    """Без слоя transitions zone_rows падает понятной ошибкой."""
    with pytest.raises(KeyError):
        pipeline.zone_rows({}, [(1, "POLYGON ((0 0, 1 0, 1 1, 0 0))", (0, 0, 1, 1))])