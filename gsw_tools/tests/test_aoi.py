"""Тесты области интереса (AOI). Требуют QGIS."""

from __future__ import annotations

import pytest

qgis = pytest.importorskip("qgis.core")

from qgis.core import (  # noqa: E402
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsRectangle,
    QgsVectorLayer,
)

from gsw_tools.core.aoi import (  # noqa: E402
    from_bounds,
    from_extent,
    from_geometries,
    from_selected,
)


@pytest.fixture(scope="module")
def qgis_app():
    from qgis.core import QgsApplication

    app = QgsApplication.instance() or QgsApplication([], False)
    app.initQgis()
    yield app


WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
SQUARE = "POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))"


class TestFromExtent:
    def test_wgs84(self) -> None:
        aoi = from_extent(QgsRectangle(10, 10, 20, 20), WGS84)

        assert aoi is not None
        assert aoi.bbox == (10.0, 10.0, 20.0, 20.0)
        assert aoi.wkt is None

    def test_mercator_is_transformed(self) -> None:
        from qgis.core import QgsCoordinateTransform, QgsProject

        mercator = QgsCoordinateReferenceSystem("EPSG:3857")
        transform = QgsCoordinateTransform(
            WGS84, mercator, QgsProject.instance().transformContext()
        )
        rect = transform.transformBoundingBox(QgsRectangle(10.0, 10.0, 11.0, 11.0))

        aoi = from_extent(rect, mercator)

        assert aoi is not None
        assert aoi.bbox == pytest.approx((10.0, 10.0, 11.0, 11.0), abs=0.05)

    def test_empty_extent(self) -> None:
        assert from_extent(QgsRectangle(), WGS84) is None


class TestFromGeometries:
    def test_polygon(self) -> None:
        geometry = QgsGeometry.fromWkt(SQUARE)

        aoi = from_geometries([geometry], WGS84, name="pol")

        assert aoi is not None
        assert aoi.bbox == (0.0, 0.0, 1.0, 1.0)
        assert aoi.wkt is not None
        assert aoi.name == "pol"

    def test_clip_disabled_skips_wkt(self) -> None:
        aoi = from_geometries([QgsGeometry.fromWkt(SQUARE)], WGS84, clip=False)
        assert aoi is not None
        assert aoi.wkt is None

    def test_skips_empty_geometries(self) -> None:
        aoi = from_geometries([QgsGeometry(), QgsGeometry.fromWkt(SQUARE)], WGS84)
        assert aoi is not None
        assert aoi.bbox == (0.0, 0.0, 1.0, 1.0)

    def test_nothing_given(self) -> None:
        assert from_geometries([], WGS84) is None


class TestAoiHelpers:
    def test_tiles(self) -> None:
        aoi = from_bounds(10.0, 10.0, 11.0, 11.0)
        assert [tile.name for tile in aoi.tiles()] == ["10E_20N"]

    def test_extent_parameter(self) -> None:
        assert from_bounds(1.0, 2.0, 3.0, 4.0).extent_parameter() == "1.0,3.0,2.0,4.0 [EPSG:4326]"

    def test_rect(self) -> None:
        assert from_bounds(1.0, 2.0, 3.0, 4.0).rect == QgsRectangle(1.0, 2.0, 3.0, 4.0)


class TestSelection:
    def test_selected_features(self, qgis_app) -> None:
        layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=name:string(10)", "pol", "memory")
        feature = QgsFeature()
        feature.setGeometry(QgsGeometry.fromWkt("POLYGON ((0 0, 2 0, 2 2, 0 2, 0 0))"))
        feature.setAttributes(["a"])
        layer.dataProvider().addFeatures([feature])
        layer.selectAll()

        aoi = from_selected(layer)

        assert aoi is not None
        assert aoi.bbox == (0.0, 0.0, 2.0, 2.0)
        assert aoi.name == "pol"

    def test_no_selection(self, qgis_app) -> None:
        layer = QgsVectorLayer("Polygon?crs=EPSG:4326", "empty", "memory")
        assert from_selected(layer) is None