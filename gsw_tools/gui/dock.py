"""Панель плагина GSW Tools.

Тонкая обёртка над обработкой: панель собирает параметры и запускает
алгоритмы Processing через ``QgsProcessingAlgRunnerTask`` (не блокирует UI,
есть прогресс и отмена), а затем показывает результат в таблице и на графике.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsMapLayer,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsMapToolExtent
from qgis.PyQt.QtCore import QSettings, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import styles
from ..core.aoi import Aoi, from_extent, from_selected, to_wgs84
from ..core.constants import CACHE_DIR_NAME, LAYERS, LAYER_KEYS, VERSIONS
from ..core.download import estimate_size_mb, human_mb, needs_confirmation
from ..core.pipeline import METRIC_FIELDS
from .chart import BarChartWidget
from .compat import ALIGN_RIGHT, DOCK_LEFT_AREA, DOCK_RIGHT_AREA
from .tasks import DownloadTask, StatsTask

#: Категории для графика: (имя атрибута, подпись).
CHART_GROUPS = (
    ("perm_km2", "Постоянная"),
    ("seas_km2", "Сезонная"),
    ("ephem_km2", "Эпизодическая"),
    ("new_km2", "Новая"),
    ("lost_km2", "Потерянная"),
)


class GswDockWidget(QDockWidget):
    """Боковая панель «GSW Tools»."""

    AOI_CANVAS = 0
    AOI_SELECTION = 1
    AOI_DRAW = 2

    SETTINGS_ORGANIZATION = "GSW Tools"
    SETTINGS_APPLICATION = "gsw_tools"

    def __init__(self, iface, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.iface = iface
        self._settings = QSettings(self.SETTINGS_ORGANIZATION, self.SETTINGS_APPLICATION)
        self._aoi: Optional[Aoi] = None
        self._aoi_layer_id: Optional[str] = None
        self._task = None
        self._busy = False
        self._message = None
        self._draw_tool = None
        self._stats_rows: List[Dict[str, object]] = []
        self._stats_geometries: List[tuple] = []
        self._stats_crs = None
        self._stats_name = "aoi"
        self._temp_layers: List[QgsVectorLayer] = []
        self._table_columns = [("feature_id", self.tr("Полигон"))] + list(METRIC_FIELDS)

        self.setObjectName("gswToolsDock")
        self.setWindowTitle(self.tr("GSW Tools"))
        self.setAllowedAreas(DOCK_LEFT_AREA | DOCK_RIGHT_AREA)

        self._build_ui()
        self._connect()
        self._load_settings()
        self._populate_layers()
        self._update_aoi_from_canvas()

    # ------------------------------------------------------------------
    # построение интерфейса
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        layout.addWidget(self._build_aoi_group(content))
        layout.addWidget(self._build_data_group(content))

        self._estimate_label = QLabel(self.tr("Задайте область интереса"), content)
        self._estimate_label.setWordWrap(True)
        layout.addWidget(self._estimate_label)

        buttons = QHBoxLayout()
        self._download_button = QPushButton(self.tr("Скачать и обрезать"), content)
        self._stats_button = QPushButton(self.tr("Посчитать площади"), content)
        buttons.addWidget(self._download_button)
        buttons.addWidget(self._stats_button)
        layout.addLayout(buttons)

        layout.addWidget(self._build_results_group(content))
        layout.addStretch(1)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        self.setWidget(scroll)

    def _build_aoi_group(self, parent: QWidget) -> QGroupBox:
        box = QGroupBox(self.tr("Область интереса"), parent)
        layout = QVBoxLayout(box)

        self._aoi_combo = QComboBox(box)
        self._aoi_combo.addItems(
            [
                self.tr("Текущий экстент карты"),
                self.tr("Выбранные объекты слоя"),
                self.tr("Нарисовать прямоугольник"),
            ]
        )
        layout.addWidget(self._aoi_combo)

        self._layer_combo = QComboBox(box)
        self._layer_combo.setVisible(False)
        layout.addWidget(self._layer_combo)

        self._aoi_label = QLabel(self.tr("—"), box)
        self._aoi_label.setWordWrap(True)
        self._aoi_label.setStyleSheet("color: palette(mid);")
        layout.addWidget(self._aoi_label)
        return box

    def _build_data_group(self, parent: QWidget) -> QGroupBox:
        box = QGroupBox(self.tr("Данные"), parent)
        form = QFormLayout(box)

        checks = QWidget(box)
        checks_layout = QVBoxLayout(checks)
        checks_layout.setContentsMargins(0, 0, 0, 0)
        self._layer_checks: Dict[str, QCheckBox] = {}
        for key in LAYER_KEYS:
            check = QCheckBox(LAYERS[key].name_ru, checks)
            check.setToolTip(LAYERS[key].description_ru)
            checks_layout.addWidget(check)
            self._layer_checks[key] = check
        form.addRow(self.tr("Слои:"), checks)

        self._version_combo = QComboBox(box)
        self._version_combo.addItems([version.label for version in VERSIONS.values()])
        form.addRow(self.tr("Версия:"), self._version_combo)

        self._mode_combo = QComboBox(box)
        self._mode_combo.addItems(
            [self.tr("Скачать в кэш"), self.tr("Читать по сети (/vsicurl/)")]
        )
        form.addRow(self.tr("Режим:"), self._mode_combo)

        self._clip_check = QCheckBox(self.tr("Обрезать по контуру (а не по bbox)"), box)
        self._clip_check.setChecked(True)
        form.addRow(self._clip_check)

        self._extent_check = QCheckBox(self.tr("Считать максимальную площадь (extent)"), box)
        form.addRow(self._extent_check)

        cache_row = QWidget(box)
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        self._cache_edit = QLineEdit(cache_row)
        self._cache_button = QPushButton("…", cache_row)
        self._cache_button.setFixedWidth(28)
        cache_layout.addWidget(self._cache_edit)
        cache_layout.addWidget(self._cache_button)
        form.addRow(self.tr("Кэш:"), cache_row)

        output_row = QWidget(box)
        output_layout = QHBoxLayout(output_row)
        output_layout.setContentsMargins(0, 0, 0, 0)
        self._output_edit = QLineEdit(output_row)
        self._output_button = QPushButton("…", output_row)
        self._output_button.setFixedWidth(28)
        output_layout.addWidget(self._output_edit)
        output_layout.addWidget(self._output_button)
        form.addRow(self.tr("Результаты:"), output_row)
        return box

    def _build_results_group(self, parent: QWidget) -> QGroupBox:
        box = QGroupBox(self.tr("Результаты"), parent)
        layout = QVBoxLayout(box)

        self._table = QTableWidget(0, len(self._table_columns), box)
        self._table.setHorizontalHeaderLabels([label for _name, label in self._table_columns])
        self._table.setMinimumHeight(150)
        layout.addWidget(self._table)

        self._chart = BarChartWidget(box)
        self._chart.setMinimumHeight(160)
        layout.addWidget(self._chart)

        buttons = QHBoxLayout()
        self._export_csv_button = QPushButton(self.tr("Экспорт CSV"), box)
        self._export_png_button = QPushButton(self.tr("Экспорт графика PNG"), box)
        self._export_csv_button.setEnabled(False)
        self._export_png_button.setEnabled(False)
        buttons.addWidget(self._export_csv_button)
        buttons.addWidget(self._export_png_button)
        layout.addLayout(buttons)
        return box

    # ------------------------------------------------------------------
    # сигналы
    # ------------------------------------------------------------------

    def _connect(self) -> None:
        self._aoi_combo.currentIndexChanged.connect(self._on_aoi_mode_changed)
        self._layer_combo.currentIndexChanged.connect(self._update_aoi_from_selection)
        self.iface.mapCanvas().extentsChanged.connect(self._on_canvas_extent_changed)
        self.iface.mapCanvas().selectionChanged.connect(self._on_selection_changed)

        for check in self._layer_checks.values():
            check.toggled.connect(self._refresh_estimate)
        self._version_combo.currentIndexChanged.connect(self._refresh_estimate)
        self._mode_combo.currentIndexChanged.connect(self._refresh_estimate)
        self._clip_check.toggled.connect(self._on_clip_changed)

        self._cache_button.clicked.connect(self._pick_cache_dir)
        self._output_button.clicked.connect(self._pick_output_dir)
        self._download_button.clicked.connect(self._start_download)
        self._stats_button.clicked.connect(self._start_stats)
        self._export_csv_button.clicked.connect(self._export_csv)
        self._export_png_button.clicked.connect(self._export_png)

        project = QgsProject.instance()
        project.legendLayersAdded.connect(self._populate_layers)
        project.layersRemoved.connect(self._populate_layers)

    # ------------------------------------------------------------------
    # область интереса
    # ------------------------------------------------------------------

    def _on_aoi_mode_changed(self, index: int) -> None:
        self._layer_combo.setVisible(index == self.AOI_SELECTION)
        if index == self.AOI_CANVAS:
            self._update_aoi_from_canvas()
        elif index == self.AOI_SELECTION:
            self._populate_layers()
            self._update_aoi_from_selection()
        else:
            self._start_draw()

    def _start_draw(self) -> None:
        canvas = self.iface.mapCanvas()
        tool = QgsMapToolExtent(canvas)
        tool.extentChanged.connect(self._on_drawn_extent)
        self._draw_tool = tool
        canvas.setMapTool(tool)
        self._notify(self.tr("Нарисуйте прямоугольник на карте"), Qgis.Info)

    def _on_drawn_extent(self, extent: QgsRectangle) -> None:
        self._aoi = from_extent(
            extent,
            self.iface.mapCanvas().mapSettings().destinationCrs(),
            QgsProject.instance().transformContext(),
            name=self.tr("рисунок"),
        )
        self._aoi_layer_id = None
        self._refresh_estimate()
        QTimer.singleShot(0, self._restore_previous_tool)

    def _restore_previous_tool(self) -> None:
        if self._draw_tool is not None:
            self.iface.mapCanvas().unsetMapTool(self._draw_tool)
            self._draw_tool = None

    def _update_aoi_from_canvas(self) -> None:
        canvas = self.iface.mapCanvas()
        self._aoi = from_extent(
            canvas.extent(),
            canvas.mapSettings().destinationCrs(),
            QgsProject.instance().transformContext(),
            name=self.tr("экстент карты"),
        )
        self._aoi_layer_id = None
        self._refresh_estimate()

    def _update_aoi_from_selection(self) -> None:
        layer_id = self._layer_combo.currentData()
        layer = QgsProject.instance().mapLayer(layer_id) if layer_id else None
        if layer is None:
            self._aoi = None
            self._aoi_layer_id = None
        else:
            self._aoi = from_selected(
                layer,
                QgsProject.instance().transformContext(),
                self._clip_check.isChecked(),
            )
            self._aoi_layer_id = layer.id() if self._aoi is not None else None
        self._refresh_estimate()

    def _on_canvas_extent_changed(self) -> None:
        if self._aoi_combo.currentIndex() == self.AOI_CANVAS:
            self._update_aoi_from_canvas()

    def _on_selection_changed(self) -> None:
        if self._aoi_combo.currentIndex() == self.AOI_SELECTION:
            self._update_aoi_from_selection()

    def _on_clip_changed(self) -> None:
        if self._aoi_combo.currentIndex() == self.AOI_SELECTION:
            self._update_aoi_from_selection()

    # ------------------------------------------------------------------
    # оценка объёма
    # ------------------------------------------------------------------

    def _current_version(self):
        return list(VERSIONS.values())[self._version_combo.currentIndex()]

    def _selected_layer_keys(self) -> List[str]:
        return [key for key in LAYER_KEYS if self._layer_checks[key].isChecked()]

    def _refresh_estimate(self) -> None:
        if self._aoi is None:
            self._aoi_label.setText(self.tr("Область не задана"))
            self._estimate_label.setText(self.tr("Задайте область интереса"))
            self._download_button.setEnabled(False)
            self._stats_button.setEnabled(False)
            return

        west, south, east, north = self._aoi.bbox
        self._aoi_label.setText(
            self.tr("Ш: {w:.3f}…{e:.3f}°, СШ: {s:.3f}…{n:.3f}°").format(
                w=west, e=east, s=south, n=north
            )
        )

        try:
            tiles = self._aoi.tiles(self._current_version())
        except ValueError as exc:
            self._estimate_label.setText(str(exc))
            self._download_button.setEnabled(False)
            self._stats_button.setEnabled(False)
            return

        layers = self._selected_layer_keys()
        size = estimate_size_mb(tiles, layers) if layers else 0.0
        text = self.tr("Тайлов: {count} ({names}) · ~{size}").format(
            count=len(tiles),
            names=", ".join(tile.name for tile in tiles[:4]),
            size=human_mb(size),
        )
        if needs_confirmation(len(tiles)):
            text += "\n" + self.tr("Большой AOI — спросим подтверждение перед запуском")
            self._estimate_label.setStyleSheet("color: #b36b00;")
        else:
            self._estimate_label.setStyleSheet("")
        self._estimate_label.setText(text)

        self._download_button.setEnabled(bool(layers) and not self._busy)
        self._stats_button.setEnabled(not self._busy)

    # ------------------------------------------------------------------
    # запуск алгоритмов
    # ------------------------------------------------------------------

    def _start_download(self) -> None:
        if self._busy or self._aoi is None:
            return
        layers = self._selected_layer_keys()
        if not layers:
            self._notify(self.tr("Выберите хотя бы один слой"), Qgis.Warning)
            return

        version = self._current_version()
        try:
            tiles = self._aoi.tiles(version)
        except ValueError as exc:
            self._notify(str(exc), Qgis.Warning)
            return

        if needs_confirmation(len(tiles)):
            answer = QMessageBox.question(
                self,
                self.tr("Большой AOI"),
                self.tr("Область покрывает {count} тайлов (~{size}). Продолжить?").format(
                    count=len(tiles), size=human_mb(estimate_size_mb(tiles, layers))
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        task = DownloadTask(
            tiles=tiles,
            layers=layers,
            version=version,
            mode=self._mode_combo.currentIndex(),
            cache_dir=Path(self._cache_edit.text()),
            out_dir=Path(self._output_edit.text()),
            bbox=self._aoi.bbox,
            cutline_wkt=self._aoi.wkt if self._clip_check.isChecked() else None,
            aoi_name=self._sanitize_name(self._aoi.name),
        )
        self._run_task(task, self._on_download_finished)

    def _start_stats(self) -> None:
        if self._busy or self._aoi is None:
            return

        version = self._current_version()
        try:
            tiles = self._aoi.tiles(version)
        except ValueError as exc:
            self._notify(str(exc), Qgis.Warning)
            return

        with_extent = self._extent_check.isChecked()
        needed = ["transitions"] + (["extent"] if with_extent else [])
        if needs_confirmation(len(tiles)):
            answer = QMessageBox.question(
                self,
                self.tr("Большой AOI"),
                self.tr("Область покрывает {count} тайлов (~{size}). Продолжить?").format(
                    count=len(tiles), size=human_mb(estimate_size_mb(tiles, needed))
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        features, geometries, crs, name = self._collect_features()
        if not features:
            self._notify(self.tr("Нет полигонов для расчёта"), Qgis.Warning)
            return

        self._stats_geometries = geometries
        self._stats_crs = crs
        self._stats_name = name

        task = StatsTask(
            tiles=tiles,
            features=features,
            version=version,
            mode=self._mode_combo.currentIndex(),
            cache_dir=Path(self._cache_edit.text()),
            with_extent=with_extent,
        )
        self._run_task(task, self._on_stats_finished)

    def _collect_features(self):
        """Готовит для фоновой задачи только простые данные (WKT, bbox, id)."""
        project = QgsProject.instance()
        if self._aoi_layer_id:
            layer = project.mapLayer(self._aoi_layer_id)
            if layer is None:
                return [], [], None, "aoi"
            selected = layer.selectedFeatures()
            source_crs = layer.crs()
            name = layer.name()
        else:
            layer = self._aoi_polygon_layer()
            selected = list(layer.getFeatures())
            source_crs = layer.crs()
            name = "aoi"

        features, geometries = [], []
        for feature in selected:
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            projected = to_wgs84(geometry, source_crs, project.transformContext())
            box = projected.boundingBox()
            features.append(
                (
                    feature.id(),
                    projected.asWkt(),
                    (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()),
                )
            )
            geometries.append((QgsGeometry(geometry), feature.id()))
        return features, geometries, source_crs, name

    def _run_task(self, task, on_finished) -> None:
        task.taskCompleted.connect(lambda: self._on_task_finished(task, on_finished))
        task.taskTerminated.connect(self._on_task_done)
        self._task = task
        self._set_busy(True)
        self._show_progress(task)
        QgsApplication.taskManager().addTask(task)

    def _on_task_finished(self, task, handler) -> None:
        self._hide_progress()
        self._set_busy(False)
        if task.error:
            self._notify(task.error, Qgis.Critical)
            return
        handler(task)

    def _on_task_done(self) -> None:
        self._hide_progress()
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._download_button.setEnabled(not busy)
        self._stats_button.setEnabled(not busy)
        self._aoi_combo.setEnabled(not busy)

    # ------------------------------------------------------------------
    # обработка результатов
    # ------------------------------------------------------------------

    def _on_download_finished(self, task) -> None:
        loaded = 0
        for path, key in task.outputs:
            layer = QgsRasterLayer(str(path), Path(path).stem)
            if not layer.isValid():
                self._notify(
                    self.tr("Не удалось открыть {path}").format(path=path), Qgis.Warning
                )
                continue
            styles.apply_to_layer(layer, key)
            QgsProject.instance().addMapLayer(layer)
            loaded += 1

        if loaded:
            self._notify(
                self.tr("Готово: {count} слой(ёв) добавлено в проект").format(count=loaded),
                Qgis.Success,
            )
        else:
            self._notify(self.tr("Ни одного слоя не получено"), Qgis.Warning)

    def _on_stats_finished(self, task) -> None:
        self._stats_rows = list(task.rows)
        if not self._stats_rows:
            self._notify(self.tr("Результат статистики пуст"), Qgis.Warning)
            return

        self._fill_table()
        self._update_chart()
        self._export_csv_button.setEnabled(True)
        self._export_png_button.setEnabled(True)

        layer = self._build_stats_layer()
        if layer is not None:
            QgsProject.instance().addMapLayer(layer)
        self._notify(
            self.tr("Посчитано полигонов: {count}").format(count=len(self._stats_rows)),
            Qgis.Success,
        )

    def _build_stats_layer(self) -> Optional[QgsVectorLayer]:
        crs = self._stats_crs or QgsCoordinateReferenceSystem("EPSG:4326")
        metric_fields = "&".join(
            f"field={name}:double(12,3)" for name, _label in METRIC_FIELDS
        )
        definition = (
            f"Polygon?crs={crs.authid()}&field=feature_id:string(64)&{metric_fields}"
        )
        layer = QgsVectorLayer(definition, f"gsw_stats_{self._stats_name}", "memory")
        if not layer.isValid():
            return None

        features = []
        for row, (geometry, fid) in zip(self._stats_rows, self._stats_geometries):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(geometry)
            feature.setAttribute("feature_id", str(row.get("feature_id", fid)))
            for name, _label in METRIC_FIELDS:
                value = row.get(name)
                if value is None:
                    continue
                feature.setAttribute(name, float(value))
            features.append(feature)

        layer.dataProvider().addFeatures(features)
        layer.updateExtents()
        return layer

    def _fill_table(self) -> None:
        self._table.setRowCount(len(self._stats_rows))
        for row_index, row in enumerate(self._stats_rows):
            for column, (name, _label) in enumerate(self._table_columns):
                value = row.get(name, "")
                if isinstance(value, float):
                    text = f"{value:.3f}"
                elif value is None:
                    text = ""
                else:
                    text = str(value)
                item = QTableWidgetItem(text)
                if column > 0:
                    item.setTextAlignment(ALIGN_RIGHT | int(item.textAlignment()))
                self._table.setItem(row_index, column, item)

    def _update_chart(self) -> None:
        labels = [label for _name, label in CHART_GROUPS]
        values = [
            sum(float(row.get(name) or 0.0) for row in self._stats_rows)
            for name, _label in CHART_GROUPS
        ]
        self._chart.set_data(labels, values, self.tr("Площади воды, км²"))

    # ------------------------------------------------------------------
    # экспорт
    # ------------------------------------------------------------------

    def _export_csv(self) -> None:
        if not self._stats_rows:
            return
        default = str(Path(self._output_edit.text()) / "gsw_stats.csv")
        path, _filter = QFileDialog.getSaveFileName(
            self, self.tr("Экспорт CSV"), default, self.tr("CSV (*.csv)")
        )
        if not path:
            return
        columns = [name for name, _label in self._table_columns]
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, delimiter=";")
            writer.writeheader()
            for row in self._stats_rows:
                writer.writerow({name: row.get(name, "") for name in columns})
        self._notify(self.tr("Таблица сохранена: {path}").format(path=path), Qgis.Success)

    def _export_png(self) -> None:
        default = str(Path(self._output_edit.text()) / "gsw_chart.png")
        path, _filter = QFileDialog.getSaveFileName(
            self, self.tr("Экспорт графика"), default, self.tr("PNG (*.png)")
        )
        if not path:
            return
        if self._chart.grab().save(path):
            self._notify(self.tr("График сохранён: {path}").format(path=path), Qgis.Success)
        else:
            self._notify(self.tr("Не удалось сохранить график"), Qgis.Warning)

    # ------------------------------------------------------------------
    # служебное
    # ------------------------------------------------------------------

    def _populate_layers(self, *_args) -> None:
        current = self._layer_combo.currentData()
        self._layer_combo.blockSignals(True)
        self._layer_combo.clear()
        for layer in QgsProject.instance().mapLayers().values():
            if layer.type() != QgsMapLayer.VectorLayer:
                continue
            if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
                continue
            self._layer_combo.addItem(layer.name(), layer.id())
        if current:
            index = self._layer_combo.findData(current)
            if index >= 0:
                self._layer_combo.setCurrentIndex(index)
        self._layer_combo.blockSignals(False)
        self._layer_combo.setEnabled(self._layer_combo.count() > 0)

    def _aoi_polygon_layer(self) -> QgsVectorLayer:
        layer = QgsVectorLayer(
            "Polygon?crs=EPSG:4326&field=name:string(32)", "gsw_aoi", "memory"
        )
        feature = QgsFeature()
        feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*self._aoi.bbox)))
        feature.setAttributes(["aoi"])
        layer.dataProvider().addFeatures([feature])
        layer.updateExtents()
        self._temp_layers.append(layer)
        return layer

    @staticmethod
    def _sanitize_name(name: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name)).strip(" .")
        return cleaned[:48] or "aoi"

    def _pick_cache_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, self.tr("Папка кэша"), self._cache_edit.text()
        )
        if path:
            self._cache_edit.setText(path)

    def _pick_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, self.tr("Папка результатов"), self._output_edit.text()
        )
        if path:
            self._output_edit.setText(path)

    def _show_progress(self, task) -> None:
        try:
            bar = QProgressBar()
            bar.setRange(0, 100)
            cancel = QPushButton(self.tr("Отмена"))
            cancel.clicked.connect(task.cancel)
            message = self.iface.messageBar().createMessage(
                self.tr("GSW Tools"), self.tr("Выполняется…")
            )
            message.layout().addWidget(bar)
            message.layout().addWidget(cancel)
            task.progressChanged.connect(lambda value: bar.setValue(int(value)))
            self.iface.messageBar().pushWidget(message, Qgis.Info)
            self._message = message
        except Exception:  # pragma: no cover - интерфейс может отсутствовать
            self._message = None

    def _hide_progress(self) -> None:
        if self._message is not None:
            try:
                self.iface.messageBar().popWidget(self._message)
            except Exception:  # pragma: no cover
                pass
            self._message = None

    def _notify(self, text: str, level) -> None:
        self.iface.messageBar().pushMessage(self.tr("GSW Tools"), text, level, 10)

    # ------------------------------------------------------------------
    # настройки
    # ------------------------------------------------------------------

    def _default_cache_dir(self) -> str:
        return str(Path(QgsApplication.qgisSettingsDirPath()) / CACHE_DIR_NAME)

    def _default_output_dir(self) -> str:
        return str(Path(QgsApplication.qgisSettingsDirPath()) / "gsw_output")

    def _load_settings(self) -> None:
        self._cache_edit.setText(
            str(self._settings.value("cache_dir", self._default_cache_dir()))
        )
        self._output_edit.setText(
            str(self._settings.value("output_dir", self._default_output_dir()))
        )

        version_key = str(self._settings.value("version", "v1_5_2024"))
        keys = list(VERSIONS)
        self._version_combo.setCurrentIndex(keys.index(version_key) if version_key in keys else 0)
        self._mode_combo.setCurrentIndex(int(self._settings.value("mode", 0)))
        self._clip_check.setChecked(str(self._settings.value("clip", "true")) == "true")
        self._extent_check.setChecked(str(self._settings.value("with_extent", "false")) == "true")

        enabled = str(self._settings.value("layers", "occurrence,transitions")).split(",")
        for key, check in self._layer_checks.items():
            check.setChecked(key in enabled)

    def _save_settings(self) -> None:
        self._settings.setValue("cache_dir", self._cache_edit.text())
        self._settings.setValue("output_dir", self._output_edit.text())
        self._settings.setValue("version", self._current_version().key)
        self._settings.setValue("mode", self._mode_combo.currentIndex())
        self._settings.setValue("clip", "true" if self._clip_check.isChecked() else "false")
        self._settings.setValue(
            "with_extent", "true" if self._extent_check.isChecked() else "false"
        )
        self._settings.setValue("layers", ",".join(self._selected_layer_keys()))

    def closeEvent(self, event) -> None:  # noqa: N802 - имя из Qt
        self._save_settings()
        super().closeEvent(event)