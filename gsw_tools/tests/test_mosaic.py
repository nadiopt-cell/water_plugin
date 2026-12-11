"""Тесты сборки мозаики. Требуют GDAL; в обычном Python пропускаются."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

gdal = pytest.importorskip("osgeo.gdal")
from osgeo import osr  # noqa: E402

from gsw_tools.core.mosaic import (  # noqa: E402
    MosaicError,
    build_mosaic,
    mosaic_extent,
    network_config,
    vsicurl_url,
)

PIXEL = 0.00025


def _make_tile(path: Path, west: float, north: float, size: int, value: int) -> Path:
    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(str(path), size, size, 1, gdal.GDT_Byte, options=["TILED=YES"])
    dataset.SetGeoTransform([west, PIXEL, 0.0, north, 0.0, -PIXEL])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    band.Fill(value)
    band.FlushCache()
    del dataset
    return path


@pytest.fixture
def two_tiles(tmp_path: Path):
    """Два тайла по 0.1° рядом: lon 0…0.2, lat 0…0.1."""
    left = _make_tile(tmp_path / "left.tif", 0.0, 0.1, 400, 7)
    right = _make_tile(tmp_path / "right.tif", 0.1, 0.1, 400, 7)
    return [left, right]


class TestBuildMosaic:
    def test_two_tiles_are_merged(self, two_tiles, tmp_path: Path) -> None:
        out = build_mosaic(two_tiles, tmp_path / "out.tif", (0.0, 0.0, 0.2, 0.1))

        dataset = gdal.Open(str(out))
        assert dataset.RasterXSize == 800
        assert dataset.RasterYSize == 400
        band = dataset.GetRasterBand(1)
        assert band.GetNoDataValue() == 255
        array = band.ReadAsArray()
        assert array.shape == (400, 800)
        assert np.unique(array).tolist() == [7]
        transform = dataset.GetGeoTransform()
        assert transform[0] == pytest.approx(0.0, abs=PIXEL)
        assert transform[3] == pytest.approx(0.1, abs=PIXEL)
        del dataset

    def test_bbox_clip(self, two_tiles, tmp_path: Path) -> None:
        out = build_mosaic(two_tiles, tmp_path / "out.tif", (0.0, 0.0, 0.05, 0.05))

        dataset = gdal.Open(str(out))
        assert dataset.RasterXSize == 200
        assert dataset.RasterYSize == 200
        del dataset

    def test_cutline_hole_becomes_nodata(self, two_tiles, tmp_path: Path) -> None:
        cutline = (
            "POLYGON ((0 0, 0.2 0, 0.2 0.1, 0 0.1, 0 0),"
            " (0.05 0.025, 0.05 0.075, 0.15 0.075, 0.15 0.025, 0.05 0.025))"
        )
        out = build_mosaic(
            two_tiles, tmp_path / "out.tif", (0.0, 0.0, 0.2, 0.1), cutline_wkt=cutline
        )

        dataset = gdal.Open(str(out))
        array = dataset.GetRasterBand(1).ReadAsArray()
        assert array.shape == (400, 800)
        assert int(array[150, 300]) == 255  # внутри "дыры" — нет данных
        assert int(array[50, 50]) == 7
        assert int(array[350, 700]) == 7
        del dataset

    def test_no_sources_raises(self, tmp_path: Path) -> None:
        with pytest.raises(MosaicError):
            build_mosaic([], tmp_path / "out.tif", (0.0, 0.0, 1.0, 1.0))

    def test_missing_source_raises(self, tmp_path: Path) -> None:
        with pytest.raises(MosaicError):
            build_mosaic(
                [str(tmp_path / "nope.tif")], tmp_path / "out.tif", (0.0, 0.0, 1.0, 1.0)
            )

    def test_resolution_is_preserved(self, two_tiles, tmp_path: Path) -> None:
        out = build_mosaic(two_tiles, tmp_path / "out.tif", (0.0, 0.0, 0.2, 0.1))
        dataset = gdal.Open(str(out))
        transform = dataset.GetGeoTransform()
        assert transform[1] == pytest.approx(PIXEL, rel=1e-9)
        assert transform[5] == pytest.approx(-PIXEL, rel=1e-9)
        del dataset


class TestHelpers:
    def test_vsicurl_url(self) -> None:
        assert vsicurl_url("https://example.com/a.tif") == "/vsicurl/https://example.com/a.tif"
        assert (
            vsicurl_url("/vsicurl/https://example.com/a.tif")
            == "/vsicurl/https://example.com/a.tif"
        )

    def test_mosaic_extent(self) -> None:
        assert mosaic_extent([(0, 0, 10, 10), (10, 10, 20, 20)]) == (0, 0, 20, 20)
        assert mosaic_extent([]) is None

    def test_network_config_restores_options(self) -> None:
        key = "GDAL_DISABLE_READDIR_ON_OPEN"
        gdal.SetConfigOption(key, "OLD_VALUE")
        try:
            with network_config():
                assert gdal.GetConfigOption(key) == "EMPTY_DIR"
            assert gdal.GetConfigOption(key) == "OLD_VALUE"
        finally:
            gdal.SetConfigOption(key, None)