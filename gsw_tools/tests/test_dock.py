"""Смоук-тесты панели: создание, оценка объёма, служебные слои.

Задачи Processing здесь не запускаются — для них есть сквозные тесты алгоритмов.
"""

from __future__ import annotations

from pathlib import Path

import pytest

qgis = pytest.importorskip("qgis.core")

from gsw_tools.core.aoi import from_bounds  # noqa: E402
from gsw_tools.gui.dock import GswDockWidget  # noqa: E402


class FakeIface:
    """Минимальный интерфейс QGIS, достаточный для панели."""

    def __init__(self, canvas, bar) -> None:
        self._canvas = canvas
        self._bar = bar

    def mapCanvas(self):  # noqa: N802
        return self._canvas

    def messageBar(self):  # noqa: N802
        return self._bar


@pytest.fixture(scope="module")
def qgis_app():
    from qgis.core import QgsApplication

    app = QgsApplication.instance() or QgsApplication([], False)
    app.initQgis()
    yield app


@pytest.fixture
def dock(qgis_app, tmp_path: Path):
    from qgis.gui import QgsMapCanvas, QgsMessageBar

    widget = GswDockWidget(FakeIface(QgsMapCanvas(), QgsMessageBar()))
    widget._cache_edit.setText(str(tmp_path / "cache"))
    widget._output_edit.setText(str(tmp_path / "out"))
    yield widget
    widget.deleteLater()


class TestDefaults:
    def test_layers_checked_by_default(self, dock) -> None:
        assert dock._selected_layer_keys() == ["occurrence", "transitions"]

    def test_no_aoi_disables_buttons(self, dock) -> None:
        dock._aoi = None
        dock._refresh_estimate()
        assert not dock._download_button.isEnabled()
        assert not dock._stats_button.isEnabled()


class TestEstimate:
    def test_single_tile(self, dock) -> None:
        dock._aoi = from_bounds(55.46, 57.97, 57.06, 58.78)
        dock._refresh_estimate()

        text = dock._estimate_label.text()
        assert "Tiles: 1" in text
        assert "50E_60N" in text
        assert dock._download_button.isEnabled()
        assert dock._stats_button.isEnabled()

    def test_large_aoi_warns(self, dock) -> None:
        dock._aoi = from_bounds(0.0, 40.0, 30.0, 60.0)
        dock._refresh_estimate()

        assert "confirmation" in dock._estimate_label.text()

    def test_outside_coverage(self, dock) -> None:
        dock._aoi = from_bounds(0.0, -89.0, 10.0, -85.0)
        dock._refresh_estimate()

        assert not dock._download_button.isEnabled()

    def test_aoi_label_shows_bounds(self, dock) -> None:
        dock._aoi = from_bounds(1.0, 2.0, 3.0, 4.0)
        dock._refresh_estimate()
        assert "1.000" in dock._aoi_label.text()


class TestHelpers:
    def test_aoi_polygon_layer(self, dock) -> None:
        dock._aoi = from_bounds(10.0, 10.0, 11.0, 11.0)
        layer = dock._aoi_polygon_layer()

        assert layer.isValid()
        assert layer.featureCount() == 1
        assert layer.crs().authid() == "EPSG:4326"
        assert round(layer.extent().xMinimum(), 6) == 10.0

    def test_collect_features_for_extent(self, dock) -> None:
        dock._aoi = from_bounds(72.6, 41.7, 72.8, 41.9)
        dock._aoi_layer_id = None

        features, geometries, crs, name = dock._collect_features()

        assert len(features) == 1
        assert features[0][0] == 0
        assert features[0][1].upper().startswith("POLYGON")
        assert crs.authid() == "EPSG:4326"
        assert name == "aoi"
        assert geometries[0][0].boundingBox().xMinimum() == pytest.approx(72.6)

    def test_chart_accepts_data(self, dock) -> None:
        dock._stats_rows = [
            {"feature_id": 1, "perm_km2": 10.0, "seas_km2": 1.0, "new_km2": 0.0},
        ]
        dock._update_chart()
        # после обновления в раскладке графика появляется виджет
        assert dock._chart.layout().count() == 1

    def test_task_error_is_reported(self, dock, monkeypatch) -> None:
        messages = []
        monkeypatch.setattr(dock, "_notify", lambda text, level: messages.append(text))

        class StubTask:
            error = "boom"
            def isCanceled(self):
                return False

        dock._on_task_terminated(StubTask())

        assert messages == ["boom"]

    def test_task_cancellation_is_reported(self, dock, monkeypatch) -> None:
        messages = []
        monkeypatch.setattr(dock, "_notify", lambda text, level: messages.append(text))

        class StubTask:
            error = ""
            def isCanceled(self):
                return True

        dock._on_task_terminated(StubTask())

        assert messages == ["Operation canceled"]

    def test_table_filling(self, dock) -> None:
        dock._stats_rows = [{"feature_id": "x", "perm_km2": 1.5, "water_pct": 99.0}]
        dock._fill_table()
        assert dock._table.rowCount() == 1
        assert dock._table.item(0, 0).text() == "x"