"""Панель плагина GSW Tools.

Тонкая обёртка над обработкой: панель собирает параметры и запускает
алгоритмы Processing через ``QgsProcessingAlgRunnerTask`` (не блокирует UI,
есть прогресс и отмена), а затем показывает результат в таблице и на графике.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Dict, List, Optional

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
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
from .compat import (
    ALIGN_RIGHT,
    ALIGN_VCENTER,
    DOCK_LEFT_AREA,
    DOCK_RIGHT_AREA,
    MSG_NO,
    MSG_YES,
    POLYGON_GEOMETRY,
    VECTOR_LAYER,
)
from .tasks import DownloadTask, StatsTask

#: Категории для графика: (имя атрибута, подпись).
CHART_GROUPS = (
    ("perm_km2", "Permanent"),
    ("seas_km2", "Seasonal"),
    ("ephem_km2", "Ephemeral"),
    ("new_km2", "New"),
    ("lost_km2", "Lost"),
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
        self._table_columns = [("feature_id", self.tr("Feature"))] + list(METRIC_FIELDS)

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

        self._estimate_label = QLabel(self.tr("Set an area of interest"), content)
        self._estimate_label.setWordWrap(True)
        layout.addWidget(self._estimate_label)

        buttons = QHBoxLayout()
        self._download_button = QPushButton(self.tr("Download and clip"), content)
        self._stats_button = QPushButton(self.tr("Compute areas"), content)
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
        box = QGroupBox(self.tr("Area of interest"), parent)
        layout = QVBoxLayout(box)

        self._aoi_combo = QComboBox(box)
        self._aoi_combo.addItems(
            [
                self.tr("Current map extent"),
                self.tr("Selected features of a layer"),
                self.tr("Draw a rectangle"),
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
        box = QGroupBox(self.tr("Data"), parent)
        form = QFormLayout(box)

        checks = QWidget(box)
        checks_layout = QVBoxLayout(checks)
        checks_layout.setContentsMargins(0, 0, 0, 0)
        self._layer_checks: Dict[str, QCheckBox] = {}
        for key in LAYER_KEYS:
            check = QCheckBox(LAYERS[key].name_en, checks)
            check.setToolTip(LAYERS[key].description_en)
            checks_layout.addWidget(check)
            self._layer_checks[key] = check
        form.addRow(self.tr("Layers:"), checks)

        self._version_combo = QComboBox(box)
        self._version_combo.addItems([version.label for version in VERSIONS.values()])
        form.addRow(self.tr("Version:"), self._version_combo)

        self._mode_combo = QComboBox(box)
        self._mode_combo.addItems(
            [self.tr("Download to cache"), self.tr("Read over network (/vsicurl/)")]
        )
        form.addRow(self.tr("Mode:"), self._mode_combo)

        self._clip_check = QCheckBox(self.tr("Clip by outline (not just bbox)"), box)
        self._clip_check.setChecked(True)
        form.addRow(self._clip_check)

        self._extent_check = QCheckBox(self.tr("Also compute maximum extent"), box)
        form.addRow(self._extent_check)

        cache_row = QWidget(box)
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        self._cache_edit = QLineEdit(cache_row)
        self._cache_button = QPushButton("…", cache_row)
        self._cache_button.setFixedWidth(28)
        cache_layout.addWidget(self._cache_edit)
        cache_layout.addWidget(self._cache_button)
        form.addRow(self.tr("Cache:"), cache_row)

        output_row = QWidget(box)
        output_layout = QHBoxLayout(output_row)
        output_layout.setContentsMargins(0, 0, 0, 0)
        self._output_edit = QLineEdit(output_row)
        self._output_button = QPushButton("…", output_row)
        self._output_button.setFixedWidth(28)
        output_layout.addWidget(self._output_edit)
        output_layout.addWidget(self._output_button)
        form.addRow(self.tr("Output:"), output_row)
        return box

    def _build_results_group(self, parent: QWidget) -> QGroupBox:
        box = QGroupBox(self.tr("Results"), parent)
        layout = QVBoxLayout(box)

        self._table = QTableWidget(0, len(self._table_columns), box)
        self._table.setHorizontalHeaderLabels([label for _name, label in self._table_columns])
        self._table.setMinimumHeight(150)
        layout.addWidget(self._table)

        self._chart = BarChartWidget(box)
        self._chart.setMinimumHeight(160)
        layout.addWidget(self._chart)

        buttons = QHBoxLayout()
        self._export_csv_button = QPushButton(self.tr("Export CSV"), box)
        self._export_png_button = QPushButton(self.tr("Export chart PNG"), box)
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
        self._notify(self.tr("Draw a rectangle on the map"), Qgis.Info)

    def _on_drawn_extent(self, extent: QgsRectangle) -> None:
        self._aoi = from_extent(
            extent,
            self.iface.mapCanvas().mapSettings().destinationCrs(),
            QgsProject.instance().transformContext(),
            name=self.tr("drawn"),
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
            name=self.tr("map extent"),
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
            self._aoi_label.setText(self.tr("Area not set"))
            self._estimate_label.setText(self.tr("Set an area of interest"))
            self._download_button.setEnabled(False)
            self._stats_button.setEnabled(False)
            return

        west, south, east, north = self._aoi.bbox
        self._aoi_label.setText(
            self.tr("W: {w:.3f}…{e:.3f}°, S: {s:.3f}…{n:.3f}°").format(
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
        text = self.tr("Tiles: {count} ({names}) · ~{size}").format(
            count=len(tiles),
            names=", ".join(tile.name for tile in tiles[:4]),
            size=human_mb(size),
        )
        if needs_confirmation(len(tiles)):
            text += "\n" + self.tr("Large AOI — will ask for confirmation before running")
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
            self._notify(self.tr("Select at least one layer"), Qgis.Warning)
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
                self.tr("Large AOI"),
                self.tr("The area covers {count} tiles (~{size}). Continue?").format(
                    count=len(tiles), size=human_mb(estimate_size_mb(tiles, layers))
                ),
                MSG_YES | MSG_NO,
                MSG_NO,
            )
            if answer != MSG_YES:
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
                self.tr("Large AOI"),
                self.tr("The area covers {count} tiles (~{size}). Continue?").format(
                    count=len(tiles), size=human_mb(estimate_size_mb(tiles, needed))
                ),
                MSG_YES | MSG_NO,
                MSG_NO,
            )
            if answer != MSG_YES:
                return

        features, geometries, crs, name = self._collect_features()
        if not features:
            self._notify(self.tr("No polygons to compute"), Qgis.Warning)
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
            geometry = QgsGeometry.fromRect(QgsRectangle(*self._aoi.bbox))
            box = geometry.boundingBox()
            return (
                [
                    (
                        0,
                        geometry.asWkt(),
                        (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()),
                    )
                ],
                [(geometry, 0)],
                QgsCoordinateReferenceSystem("EPSG:4326"),
                "aoi",
            )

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
        task.taskTerminated.connect(lambda: self._on_task_terminated(task))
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

    def _on_task_terminated(self, task) -> None:
        """Задача завершилась неудачей или была отменена (без ``taskCompleted``)."""
        self._hide_progress()
        self._set_busy(False)
        if task.isCanceled():
            self._notify(self.tr("Operation canceled"), Qgis.Info)
        elif task.error:
            self._notify(task.error, Qgis.Critical)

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
                    self.tr("Could not open {path}").format(path=path), Qgis.Warning
                )
                continue
            styles.apply_to_layer(layer, key)
            QgsProject.instance().addMapLayer(layer)
            loaded += 1

        if loaded:
            self._notify(
                self.tr("Done: {count} layer(s) added to the project").format(count=loaded),
                Qgis.Success,
            )
        else:
            self._notify(self.tr("No layers were produced"), Qgis.Warning)

    def _on_stats_finished(self, task) -> None:
        self._stats_rows = list(task.rows)
        if not self._stats_rows:
            self._notify(self.tr("Statistics result is empty"), Qgis.Warning)
            return

        self._fill_table()
        self._update_chart()
        self._export_csv_button.setEnabled(True)
        self._export_png_button.setEnabled(True)

        layer = self._build_stats_layer()
        if layer is not None:
            QgsProject.instance().addMapLayer(layer)
        self._notify(
            self.tr("Polygons computed: {count}").format(count=len(self._stats_rows)),
            Qgis.Success,
        )

    def _build_stats_layer(self) -> Optional[QgsVectorLayer]:
        crs = self._stats_crs or QgsCoordinateReferenceSystem("EPSG:4326")
        metric_fields = "&".join(
            f"field={name}:double(12,3)" for name, _label in METRIC_FIELDS
        )
        definition = f"Polygon?field=feature_id:string(64)&{metric_fields}"
        layer = QgsVectorLayer(definition, f"gsw_stats_{self._stats_name}", "memory")
        if not layer.isValid():
            return None
        layer.setCrs(crs)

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
                    item.setTextAlignment(ALIGN_RIGHT | ALIGN_VCENTER)
                self._table.setItem(row_index, column, item)

    def _update_chart(self) -> None:
        labels = [label for _name, label in CHART_GROUPS]
        values = [
            sum(float(row.get(name) or 0.0) for row in self._stats_rows)
            for name, _label in CHART_GROUPS
        ]
        self._chart.set_data(labels, values, self.tr("Water areas, km²"))

    # ------------------------------------------------------------------
    # экспорт
    # ------------------------------------------------------------------

    def _export_csv(self) -> None:
        if not self._stats_rows:
            return
        default = str(Path(self._output_edit.text()) / "gsw_stats.csv")
        path, _filter = QFileDialog.getSaveFileName(
            self, self.tr("Export CSV"), default, self.tr("CSV (*.csv)")
        )
        if not path:
            return
        columns = [name for name, _label in self._table_columns]
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, delimiter=";")
            writer.writeheader()
            for row in self._stats_rows:
                writer.writerow({name: row.get(name, "") for name in columns})
        self._notify(self.tr("Table saved: {path}").format(path=path), Qgis.Success)

    def _export_png(self) -> None:
        default = str(Path(self._output_edit.text()) / "gsw_chart.png")
        path, _filter = QFileDialog.getSaveFileName(
            self, self.tr("Export chart"), default, self.tr("PNG (*.png)")
        )
        if not path:
            return
        if self._chart.grab().save(path):
            self._notify(self.tr("Chart saved: {path}").format(path=path), Qgis.Success)
        else:
            self._notify(self.tr("Could not save the chart"), Qgis.Warning)

    # ------------------------------------------------------------------
    # служебное
    # ------------------------------------------------------------------

    def _populate_layers(self, *_args) -> None:
        current = self._layer_combo.currentData()
        self._layer_combo.blockSignals(True)
        self._layer_combo.clear()
        for layer in QgsProject.instance().mapLayers().values():
            if layer.type() != VECTOR_LAYER:
                continue
            if layer.geometryType() != POLYGON_GEOMETRY:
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
        return layer

    @staticmethod
    def _sanitize_name(name: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name)).strip(" .")
        return cleaned[:48] or "aoi"

    def _pick_cache_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, self.tr("Cache folder"), self._cache_edit.text()
        )
        if path:
            self._cache_edit.setText(path)

    def _pick_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, self.tr("Output folder"), self._output_edit.text()
        )
        if path:
            self._output_edit.setText(path)

    def _show_progress(self, task) -> None:
        try:
            bar = QProgressBar()
            bar.setRange(0, 100)
            cancel = QPushButton(self.tr("Cancel"))
            cancel.clicked.connect(task.cancel)
            message = self.iface.messageBar().createMessage(
                self.tr("GSW Tools"), self.tr("Running…")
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

    def cleanup(self) -> None:
        """Снимает инструмент рисования и сохраняет настройки."""
        self._restore_previous_tool()
        self._save_settings()

    def closeEvent(self, event) -> None:  # noqa: N802 - имя из Qt
        self.cleanup()
        super().closeEvent(event)