"""Тесты чтения растров и зональной статистики. Требуют GDAL."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

gdal = pytest.importorskip("osgeo.gdal")

from gsw_tools.core import stats  # noqa: E402

PIX = 0.1


def _make_raster(path: Path, values: np.ndarray, nodata: int | None = None) -> Path:
    from osgeo import osr

    rows, cols = values.shape
    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(str(path), cols, rows, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform([0.0, PIX, 0.0, rows * PIX, 0.0, -PIX])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    band.WriteArray(values)
    if nodata is not None:
        band.SetNoDataValue(nodata)
    band.FlushCache()
    dataset.FlushCache()
    del dataset
    return path


@pytest.fixture
def raster(tmp_path: Path) -> Path:
    values = np.array([[1, 1, 2, 2]] * 4, dtype=np.uint8)
    return _make_raster(tmp_path / "classes.tif", values)


class TestReadWindow:
    def test_full_raster(self, raster: Path) -> None:
        window = stats.read_window(raster, 0.0, 0.0, 0.4, 0.4)
        assert window is not None
        assert (window.rows, window.cols) == (4, 4)
        assert window.lat_top == pytest.approx(0.4)
        assert window.resolution == pytest.approx(PIX)

    def test_sub_window(self, raster: Path) -> None:
        window = stats.read_window(raster, 0.0, 0.0, 0.2, 0.2)
        assert window is not None
        assert (window.rows, window.cols) == (2, 2)
        assert window.lat_top == pytest.approx(0.2)
        assert np.unique(window.values).tolist() == [1]

    def test_outside_returns_none(self, raster: Path) -> None:
        assert stats.read_window(raster, 10.0, 10.0, 11.0, 11.0) is None

    def test_bad_path_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            stats.read_window(str(tmp_path / "nope.tif"), 0, 0, 1, 1)


class TestZonalStats:
    def test_left_half_polygon(self, raster: Path) -> None:
        wkt = "POLYGON ((0 0, 0.2 0, 0.2 0.4, 0 0.4, 0 0))"

        result = stats.zonal_stats(raster, wkt, (0.0, 0.0, 0.4, 0.4))

        expected_row = stats.row_areas_km2(0.4, PIX, 4, PIX)
        expected = float(expected_row.sum()) * 2.0

        assert result.zone_km2 == pytest.approx(expected, rel=1e-9)
        assert result.water_km2 == pytest.approx(expected, rel=1e-9)
        assert result.classes == {1: pytest.approx(expected, rel=1e-9)}
        assert result.water_pct == pytest.approx(100.0)
        assert result.pixels == 8

    def test_nodata_is_not_water(self, tmp_path: Path) -> None:
        values = np.array([[1, 255], [1, 255]], dtype=np.uint8)
        path = _make_raster(tmp_path / "nodata.tif", values, nodata=255)
        wkt = "POLYGON ((0 0, 0.2 0, 0.2 0.2, 0 0.2, 0 0))"

        result = stats.zonal_stats(path, wkt, (0.0, 0.0, 0.2, 0.2))

        assert result.classes[1] == pytest.approx(result.zone_km2 / 2.0, rel=1e-9)
        assert result.water_pct == pytest.approx(50.0)
        assert result.water_pixels == 2

    def test_outside_polygon_gives_empty(self, raster: Path) -> None:
        wkt = "POLYGON ((10 10, 11 10, 11 11, 10 11, 10 10))"
        result = stats.zonal_stats(raster, wkt, (10.0, 10.0, 11.0, 11.0))
        assert result.zone_km2 == 0.0
        assert result.water_km2 == 0.0

    def test_extent_layer(self, tmp_path: Path) -> None:
        values = np.array([[1, 0], [0, 1]], dtype=np.uint8)
        path = _make_raster(tmp_path / "extent.tif", values)
        wkt = "POLYGON ((0 0, 0.2 0, 0.2 0.2, 0 0.2, 0 0))"

        area = stats.extent_km2(path, wkt, (0.0, 0.0, 0.2, 0.2))

        # в каждой строке выбран ровно один пиксель
        expected = float(stats.row_areas_km2(0.2, PIX, 2, PIX).sum())
        assert area == pytest.approx(expected, rel=1e-9)

    def test_geometry_bounds(self) -> None:
        assert stats.geometry_bounds("POLYGON ((1 2, 3 2, 3 4, 1 2))") == (1.0, 2.0, 3.0, 4.0)