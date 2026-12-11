"""Тесты алгоритма Processing. Требуют QGIS; иначе пропускаются."""

from __future__ import annotations

from pathlib import Path

import pytest

qgis_core = pytest.importorskip("qgis.core")

from test_download import FakeServer  # noqa: E402


@pytest.fixture(scope="module")
def qgis_app():
    from qgis.core import QgsApplication

    app = QgsApplication.instance() or QgsApplication([], False)
    app.initQgis()
    yield app


def _make_tile_bytes(size_px: int, west: float, north: float, value: int) -> bytes:
    """Создаёт маленький GeoTIFF в памяти и возвращает его байты."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    try:
        driver = gdal.GetDriverByName("GTiff")
        dataset = driver.Create(
            "/vsimem/tile.tif", size_px, size_px, 1, gdal.GDT_Byte, options=["TILED=YES"]
        )
        dataset.SetGeoTransform([west, 0.00025, 0.0, north, 0.0, -0.00025])
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        dataset.SetProjection(srs.ExportToWkt())
        dataset.GetRasterBand(1).Fill(value)
        dataset.FlushCache()
        del dataset

        handle = gdal.VSIFOpenL("/vsimem/tile.tif", "rb")
        size = gdal.VSIStatL("/vsimem/tile.tif").size
        data = gdal.VSIFReadL(1, size, handle)
        gdal.VSIFCloseL(handle)
        return bytes(data)
    finally:
        gdal.Unlink("/vsimem/tile.tif")


class TestRegistration:
    def test_provider_registers_download_algorithm(self, qgis_app) -> None:
        from gsw_tools.processing.provider import GswProcessingProvider

        provider = GswProcessingProvider()
        provider.loadAlgorithms()

        assert [algorithm.name() for algorithm in provider.algorithms()] == ["downloadclip"]

    def test_parameters_exist(self, qgis_app) -> None:
        from gsw_tools.processing.alg_download_clip import DownloadClipAlgorithm

        algorithm = DownloadClipAlgorithm()
        algorithm.initAlgorithm()  # в QGIS вызывается при регистрации в провайдере
        names = [definition.name() for definition in algorithm.parameterDefinitions()]

        for expected in (
            "AOI",
            "EXTENT",
            "LAYERS",
            "VERSION",
            "MODE",
            "CLIP",
            "CACHE_DIR",
            "OUTPUT_DIR",
            "LOAD",
            "ALLOW_LARGE",
        ):
            assert expected in names


class TestEndToEnd:
    def test_extent_download_and_clip(self, qgis_app, monkeypatch, tmp_path: Path) -> None:
        from gsw_tools.core import download as download_module
        from gsw_tools.processing.alg_download_clip import DownloadClipAlgorithm

        tile_bytes = _make_tile_bytes(800, 10.0, 10.1, 7)
        server = FakeServer()
        server.files = {
            f"https://s3.waw4-1.cloudferro.com/swift/v1/global-surface-water"
            f"/download2024/Aggregated/VER1-5/occurrence/occurrence_10E_20N_v1_5_2024.tif": tile_bytes
        }
        monkeypatch.setattr(
            "gsw_tools.core.download.urllib.request.urlopen", server.urlopen
        )
        monkeypatch.setattr("gsw_tools.core.download.time.sleep", lambda *_args: None)

        algorithm = DownloadClipAlgorithm()
        algorithm.initAlgorithm()
        parameters = {
            algorithm.AOI: None,
            algorithm.EXTENT: "10,10.2,10,10.1 [EPSG:4326]",
            algorithm.LAYERS: [0],
            algorithm.VERSION: 0,
            algorithm.MODE: 0,
            algorithm.CLIP: True,
            algorithm.CACHE_DIR: str(tmp_path / "cache"),
            algorithm.OUTPUT_DIR: str(tmp_path / "out"),
            algorithm.LOAD: False,
            algorithm.ALLOW_LARGE: True,
        }

        from qgis.core import QgsProcessingContext, QgsProcessingFeedback

        context = QgsProcessingContext()
        feedback = QgsProcessingFeedback()
        results, ok = algorithm.run(parameters, context, feedback)

        assert ok, feedback.text()
        assert results[algorithm.OUTPUT_DIR] == str(tmp_path / "out")

        from osgeo import gdal

        gdal.UseExceptions()
        dataset = gdal.Open(str(tmp_path / "out" / "gsw_occurrence_aoi.tif"))
        assert dataset.RasterXSize == 800
        assert dataset.RasterYSize == 400
        array = dataset.GetRasterBand(1).ReadAsArray()
        assert int(array[10, 10]) == 7
        del dataset

        cached = list((tmp_path / "cache").glob("*/occurrence/*.tif"))
        assert len(cached) == 1
        assert download_module.STATUS_DOWNLOADED