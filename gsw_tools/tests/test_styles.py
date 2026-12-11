"""Тесты стилей слоёв. Требуют QGIS; иначе пропускаются."""

from __future__ import annotations

from pathlib import Path

import pytest

qgis_core = pytest.importorskip("qgis.core")

from gsw_tools.core import styles  # noqa: E402
from gsw_tools.core.constants import LAYERS, TRANSITIONS  # noqa: E402


@pytest.fixture(scope="module")
def qgis_app():
    from qgis.core import QgsApplication

    app = QgsApplication.instance() or QgsApplication([], False)
    app.initQgis()
    yield app


def _make_raster(path: Path) -> Path:
    from osgeo import gdal, osr

    gdal.UseExceptions()
    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(str(path), 4, 4, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform([0.0, 0.1, 0.0, 1.0, 0.0, -0.1])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    dataset.GetRasterBand(1).Fill(1)
    dataset.FlushCache()
    del dataset
    return path


@pytest.fixture
def raster_layer(qgis_app, tmp_path: Path):
    from qgis.core import QgsRasterLayer

    layer = QgsRasterLayer(str(_make_raster(tmp_path / "style_test.tif")), "style_test")
    assert layer.isValid()
    return layer


class TestStyleFiles:
    def test_every_layer_has_style(self) -> None:
        for key in LAYERS:
            assert styles.style_path(key) is not None, f"нет .qml для слоя {key}"

    def test_unknown_layer_raises(self) -> None:
        with pytest.raises(ValueError):
            styles.style_path("monthlyhistory")

    def test_style_is_applied(self, raster_layer) -> None:
        assert styles.apply_to_layer(raster_layer, "occurrence") is True


class TestTransitionsStyle:
    def test_categories_match_constants(self, raster_layer) -> None:
        from qgis.core import QgsPalettedRasterRenderer

        assert styles.apply_to_layer(raster_layer, "transitions")
        renderer = raster_layer.renderer()
        assert isinstance(renderer, QgsPalettedRasterRenderer)

        classes = list(renderer.classes())
        assert len(classes) == 10
        values = sorted(int(item.value) for item in classes)
        assert values == [code for code in TRANSITIONS if code != 0]
        labels = {item.label for item in classes}
        for code in values:
            assert TRANSITIONS[code].name_en in labels

    def test_nodata_and_zero_are_transparent(self, raster_layer) -> None:
        assert styles.apply_to_layer(raster_layer, "transitions")
        renderer = raster_layer.renderer()
        hidden = [
            int(item.min)
            for item in renderer.rasterTransparency().transparentSingleValuePixelList()
        ]
        assert 0 in hidden
        assert 255 in hidden


class TestContinuousStyles:
    @pytest.mark.parametrize("layer_key", ["occurrence", "recurrence"])
    def test_occurrence_uses_pseudocolor(self, raster_layer, layer_key: str) -> None:
        from qgis.core import QgsSingleBandPseudoColorRenderer

        assert styles.apply_to_layer(raster_layer, layer_key)
        renderer = raster_layer.renderer()
        assert isinstance(renderer, QgsSingleBandPseudoColorRenderer)
        assert renderer.classificationMin() == 1
        assert renderer.classificationMax() == 100

    def test_change_has_divergent_stops(self, raster_layer) -> None:
        assert styles.apply_to_layer(raster_layer, "change")
        renderer = raster_layer.renderer()
        assert renderer.classificationMin() == 0
        assert renderer.classificationMax() == 200
        hidden = [
            int(item.min)
            for item in renderer.rasterTransparency().transparentSingleValuePixelList()
        ]
        assert 100 in hidden
        assert 255 in hidden

    def test_seasonality_has_twelve_classes(self, raster_layer) -> None:
        from qgis.core import QgsPalettedRasterRenderer

        assert styles.apply_to_layer(raster_layer, "seasonality")
        renderer = raster_layer.renderer()
        assert isinstance(renderer, QgsPalettedRasterRenderer)
        assert len(list(renderer.classes())) == 12