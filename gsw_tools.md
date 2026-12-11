# Патч по итогам код-ревью `gsw_tools` (v0.1.0)

Патч разбит по приоритетам: критические баги, совместимость с Qt6/QGIS 4, многопоточность и ресурсы GDAL, а также мелкие доработки.

---

## 1. Критические баги

### 1.1. Краш режима `/vsicurl/` (`gsw_tools/core/pipeline.py`)

В `fetch_sources()` префикс `/vsicurl/` добавляется до вызова `download.remote_size()`, из-за чего `urllib.request.Request` падает с `ValueError: unknown url type`.

```diff
--- a/gsw_tools/core/pipeline.py
+++ b/gsw_tools/core/pipeline.py
@@ -76,13 +76,14 @@
     done = 0
     for layer in layers:
         for tile in tiles:
-            url = mosaic.vsicurl_url(tile_url(tile, layer, version))
+            raw_url = tile_url(tile, layer, version)
             try:
-                available = download.remote_size(url) is not None
+                available = download.remote_size(raw_url) is not None
             except download.DownloadError as exc:
                 push_warning(feedback, str(exc))
                 available = False
             if available:
-                sources.setdefault(layer, []).append(url)
+                sources.setdefault(layer, []).append(mosaic.vsicurl_url(raw_url))
             done += 1
             report(feedback, progress_start + done / total * progress_span)
         if not sources.get(layer):
```

---

### 1.2. Потокобезопасная загрузка слоёв в проект (`gsw_tools/processing/alg_download_clip.py`)

Вызов `QgsProject.instance().addMapLayer()` внутри `processAlgorithm()` выполняется в фоновом потоке и небезопасен для QGIS. Переносим добавление слоёв и применение стилей в главный поток через `context.addLayerToLoadOnCompletion()` и `QgsProcessingLayerPostProcessorInterface`. Заодно убираем неиспользуемые импорты (`nullcontext`, `List`).

```diff
--- a/gsw_tools/processing/alg_download_clip.py
+++ b/gsw_tools/processing/alg_download_clip.py
@@ -8,28 +8,41 @@
 from __future__ import annotations
 
 import re
-from contextlib import nullcontext
 from pathlib import Path
-from typing import List, Optional, Sequence, Tuple
+from typing import Optional, Sequence, Tuple
 
 from qgis.PyQt.QtCore import QCoreApplication
 from qgis.core import (
     QgsApplication,
     QgsProcessing,
     QgsProcessingAlgorithm,
+    QgsProcessingContext,
     QgsProcessingException,
+    QgsProcessingLayerPostProcessorInterface,
     QgsProcessingParameterBoolean,
     QgsProcessingParameterEnum,
     QgsProcessingParameterExtent,
     QgsProcessingParameterFeatureSource,
     QgsProcessingParameterFile,
     QgsProcessingOutputMultipleLayers,
     QgsProcessingParameterFolderDestination,
-    QgsProject,
-    QgsRasterLayer,
 )
 
 from ..core import aoi as aoi_module
 from ..core import download, mosaic, pipeline, styles
 from ..core.constants import (
     CACHE_DIR_NAME,
     LAYERS,
     LAYER_KEYS,
     MAX_TILES_WITHOUT_CONFIRM,
     VERSIONS,
 )
 from ..core.tiles import tiles_for_bbox
+from ..gui.compat import FILE_PARAM_FOLDER
 
 CRS_WGS84 = "EPSG:4326"
+
+
+class _StylePostProcessor(QgsProcessingLayerPostProcessorInterface):
+    """Применяет QML-стиль в главном потоке после загрузки слоя."""
+
+    def __init__(self, layer_key: str) -> None:
+        super().__init__()
+        self._layer_key = layer_key
+
+    def postProcessLayer(self, layer, context, feedback) -> None:  # noqa: N802
+        if layer is not None and layer.isValid():
+            if not styles.apply_to_layer(layer, self._layer_key):
+                feedback.pushInfo("Raster layer opened without custom styling")
```

В `initAlgorithm()` обновляем `behavior`, в `processAlgorithm()` передаём `context` в `_load_results()`, а сам `_load_results()` переводим на `addLayerToLoadOnCompletion`:

```diff
@@ -137,7 +150,7 @@
             QgsProcessingParameterFile(
                 self.CACHE_DIR,
                 self.tr("Tile cache folder"),
-                behavior=QgsProcessingParameterFile.Folder,
+                behavior=FILE_PARAM_FOLDER,
                 defaultValue=self._default_cache_dir(),
                 optional=True,
             )
@@ -249,10 +262,10 @@
         if feedback.isCanceled():
             return {}
 
-        if load_result:
-            self._load_results(written, feedback)
-
         if not written:
             raise QgsProcessingException(
                 self.tr("No layers produced: no tiles with data found")
             )
+
+        if load_result:
+            self._load_results(written, context)
 
         feedback.setProgress(100)
         return {
@@ -276,18 +289,19 @@
         extent_crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
         return aoi_module.from_extent(extent, extent_crs, context.transformContext())
 
-    def _load_results(self, written: Sequence[Tuple[Path, str]], feedback) -> None:
+    def _load_results(
+        self, written: Sequence[Tuple[Path, str]], context: QgsProcessingContext
+    ) -> None:
+        # Сохраняем ссылки на постпроцессоры на время жизни алгоритма
+        self._post_processors = []
         for path, layer_key in written:
-            raster = QgsRasterLayer(str(path), path.stem)
-            if not raster.isValid():
-                feedback.pushWarning(
-                    self.tr("Could not open the result: {path}").format(path=path)
-                )
-                continue
-            if not styles.apply_to_layer(raster, layer_key):
-                feedback.pushInfo(
-                    self.tr("Raster layer opened without custom styling")
-                )
-            QgsProject.instance().addMapLayer(raster)
+            details = QgsProcessingContext.LayerDetails(
+                path.stem, context.project(), self.OUTPUT_LAYERS
+            )
+            post_processor = _StylePostProcessor(layer_key)
+            self._post_processors.append(post_processor)
+            details.setPostProcessor(post_processor)
+            context.addLayerToLoadOnCompletion(str(path), details)
```

---

### 1.3. Отображение ошибок фоновых задач в панели (`gsw_tools/gui/dock.py`)

Когда `QgsTask.run()` возвращает `False`, испускается `taskTerminated`, а не `taskCompleted`. Нужно показывать `task.error` в обработчике `taskTerminated`.

```diff
--- a/gsw_tools/gui/dock.py
+++ b/gsw_tools/gui/dock.py
@@ -461,7 +461,7 @@
 
     def _run_task(self, task, on_finished) -> None:
         task.taskCompleted.connect(lambda: self._on_task_finished(task, on_finished))
-        task.taskTerminated.connect(self._on_task_done)
+        task.taskTerminated.connect(lambda: self._on_task_terminated(task))
         self._task = task
         self._set_busy(True)
         self._show_progress(task)
@@ -475,9 +475,13 @@
             return
         handler(task)
 
-    def _on_task_done(self) -> None:
+    def _on_task_terminated(self, task) -> None:
         self._hide_progress()
         self._set_busy(False)
+        if task.isCanceled():
+            self._notify(self.tr("Operation canceled"), Qgis.Info)
+        elif task.error:
+            self._notify(task.error, Qgis.Critical)
```

---

### 1.4. Мутация модуля `math` и порядок координат в `geometry_bounds` (`gsw_tools/core/stats.py`)

Убираем запись атрибута в модуль `math` (не потокобезопасно) и исправляем возврат `geometry_bounds()` под его docstring `(west, south, east, north)`. Также делаем путь в `/vsimem/` уникальным на каждый вызов.

```diff
--- a/gsw_tools/core/stats.py
+++ b/gsw_tools/core/stats.py
@@ -20,6 +20,7 @@
 from __future__ import annotations
 
 import math
+import uuid
 from dataclasses import dataclass, field
 from typing import Dict, Iterable, List, Optional, Sequence, Tuple
 
@@ -45,8 +46,8 @@
 
 
 def _antiderivative(lat_deg: float) -> float:
-    math.radians_value = math.radians(lat_deg)
-    u = math.sin(math.radians_value)
+    rad = math.radians(lat_deg)
+    u = math.sin(rad)
     return u / (2.0 * (1.0 - WGS84_E2 * u * u)) + math.log(
         (1.0 + WGS84_E * u) / (1.0 - WGS84_E * u)
     ) / (4.0 * WGS84_E)
@@ -295,15 +296,17 @@
     geometry = ogr.CreateGeometryFromWkt(wkt)
     if geometry is None:
         raise ValueError("Could not parse the polygon WKT")
-    return geometry.GetEnvelope()  # (minX, maxX, minY, maxY)
+    min_x, max_x, min_y, max_y = geometry.GetEnvelope()
+    return (min_x, min_y, max_x, max_y)
 
 
-def _polygon_path(wkt: str, path: str = "/vsimem/gsw_stats_polygon.geojson") -> str:
+def _polygon_path(wkt: str, path: Optional[str] = None) -> str:
     """Пишет полигон в ``/vsimem`` как GeoJSON и возвращает путь."""
     gdal = _gdal()
     from osgeo import ogr, osr
 
+    path = path or f"/vsimem/gsw_stats_polygon_{uuid.uuid4().hex}.geojson"
     if gdal.VSIStatL(path) is not None:
         gdal.Unlink(path)
```

> **Примечание для тестов:** в `gsw_tools/tests/test_stats_gdal.py` обновите ожидаемый кортеж в `test_geometry_bounds`:
> `assert stats.geometry_bounds("POLYGON ((1 2, 3 2, 3 4, 1 2))") == (1.0, 2.0, 3.0, 4.0)`

---

## 2. Совместимость с Qt6 / QGIS 4

### 2.1. Расширение `gsw_tools/gui/compat.py`

Выносим все проблемные перечисления Qt5/Qt6 и типы полей `QgsField` в один модуль.

```diff
--- a/gsw_tools/gui/compat.py
+++ b/gsw_tools/gui/compat.py
@@ -8,7 +8,10 @@
 
 from __future__ import annotations
 
-from qgis.PyQt.QtCore import Qt
+from qgis.core import Qgis, QgsMapLayer, QgsProcessingParameterFile, QgsWkbTypes
+from qgis.PyQt.QtCore import Qt
+from qgis.PyQt.QtWidgets import QMessageBox
 
 
 def qt_enum(scope: str, name: str):
@@ -22,6 +25,38 @@
 DOCK_RIGHT_AREA = qt_enum("DockWidgetArea", "RightDockWidgetArea")
 ALIGN_RIGHT = qt_enum("AlignmentFlag", "AlignRight")
 ALIGN_BOTTOM = qt_enum("AlignmentFlag", "AlignBottom")
 ALIGN_CENTER = qt_enum("AlignmentFlag", "AlignCenter")
+ALIGN_VCENTER = qt_enum("AlignmentFlag", "AlignVCenter")
 ORIENTATION_HORIZONTAL = qt_enum("Orientation", "Horizontal")
 SCROLLBAR_AS_NEEDED = qt_enum("ScrollBarPolicy", "ScrollBarAsNeeded")
+
+_MSG_BUTTONS = getattr(QMessageBox, "StandardButton", QMessageBox)
+MSG_YES = _MSG_BUTTONS.Yes
+MSG_NO = _MSG_BUTTONS.No
+
+VECTOR_LAYER = (
+    Qgis.LayerType.Vector
+    if hasattr(Qgis, "LayerType")
+    else QgsMapLayer.VectorLayer
+)
+POLYGON_GEOMETRY = (
+    Qgis.GeometryType.Polygon
+    if hasattr(Qgis, "GeometryType")
+    else QgsWkbTypes.PolygonGeometry
+)
+FILE_PARAM_FOLDER = (
+    QgsProcessingParameterFile.Behavior.Folder
+    if hasattr(QgsProcessingParameterFile, "Behavior")
+    else QgsProcessingParameterFile.Folder
+)
+
+try:
+    from qgis.PyQt.QtCore import QMetaType
+
+    FIELD_STRING = QMetaType.Type.QString
+    FIELD_DOUBLE = QMetaType.Type.Double
+except (ImportError, AttributeError):
+    from qgis.PyQt.QtCore import QVariant
+
+    FIELD_STRING = QVariant.String
+    FIELD_DOUBLE = QVariant.Double
```

---

### 2.2. Применение `compat.py` и очистка ресурсов в `gsw_tools/gui/dock.py`

* Заменяем `QMessageBox.Yes/No`, `int(item.textAlignment())`, `QgsMapLayer.VectorLayer`, `QgsWkbTypes.PolygonGeometry`.
* Убираем утечку `self._temp_layers` в `_collect_features()`.
* Исправляем `_build_stats_layer()` для кастомных СК (через `layer.setCrs(crs)`).
* Снимаем инструмент рисования в `closeEvent()` и добавляем публичный `cleanup()` для вызова из `plugin.unload()`.
* Удаляем неиспользуемый импорт `datetime`.

```diff
--- a/gsw_tools/gui/dock.py
+++ b/gsw_tools/gui/dock.py
@@ -11,7 +11,6 @@
 
 import csv
 import re
-from datetime import datetime
 from pathlib import Path
 from typing import Dict, List, Optional
 
@@ -21,12 +20,10 @@
     QgsCoordinateReferenceSystem,
     QgsFeature,
     QgsGeometry,
-    QgsMapLayer,
     QgsProject,
     QgsRasterLayer,
     QgsRectangle,
     QgsVectorLayer,
-    QgsWkbTypes,
 )
 from qgis.gui import QgsMapToolExtent
 from qgis.PyQt.QtCore import QSettings, QTimer
@@ -57,7 +54,15 @@
 from ..core.download import estimate_size_mb, human_mb, needs_confirmation
 from ..core.pipeline import METRIC_FIELDS
 from .chart import BarChartWidget
-from .compat import ALIGN_RIGHT, DOCK_LEFT_AREA, DOCK_RIGHT_AREA
+from .compat import (
+    ALIGN_RIGHT,
+    ALIGN_VCENTER,
+    DOCK_LEFT_AREA,
+    DOCK_RIGHT_AREA,
+    MSG_NO,
+    MSG_YES,
+    POLYGON_GEOMETRY,
+    VECTOR_LAYER,
+)
 from .tasks import DownloadTask, StatsTask
```

В `__init__`, `_start_download`, `_start_stats`, `_collect_features`, `_build_stats_layer`, `_fill_table`, `_populate_layers`, `closeEvent`:

```diff
@@ -88,7 +93,6 @@
         self._stats_geometries: List[tuple] = []
         self._stats_crs = None
         self._stats_name = "aoi"
-        self._temp_layers: List[QgsVectorLayer] = []
         self._table_columns = [("feature_id", self.tr("Feature"))] + list(METRIC_FIELDS)
```

```diff
@@ -368,10 +372,10 @@
                 self.tr("The area covers {count} tiles (~{size}). Continue?").format(
                     count=len(tiles), size=human_mb(estimate_size_mb(tiles, layers))
                 ),
-                QMessageBox.Yes | QMessageBox.No,
-                QMessageBox.No,
+                MSG_YES | MSG_NO,
+                MSG_NO,
             )
-            if answer != QMessageBox.Yes:
+            if answer != MSG_YES:
                 return
```

```diff
@@ -406,10 +410,10 @@
                 self.tr("The area covers {count} tiles (~{size}). Continue?").format(
                     count=len(tiles), size=human_mb(estimate_size_mb(tiles, needed))
                 ),
-                QMessageBox.Yes | QMessageBox.No,
-                QMessageBox.No,
+                MSG_YES | MSG_NO,
+                MSG_NO,
             )
-            if answer != QMessageBox.Yes:
+            if answer != MSG_YES:
                 return
```

```diff
@@ -435,16 +439,20 @@
         if self._aoi_layer_id:
             layer = project.mapLayer(self._aoi_layer_id)
             if layer is None:
                 return [], [], None, "aoi"
             selected = layer.selectedFeatures()
             source_crs = layer.crs()
             name = layer.name()
         else:
-            layer = self._aoi_polygon_layer()
-            selected = list(layer.getFeatures())
-            source_crs = layer.crs()
+            geom = QgsGeometry.fromRect(QgsRectangle(*self._aoi.bbox))
+            source_crs = QgsCoordinateReferenceSystem("EPSG:4326")
             name = "aoi"
+            box = geom.boundingBox()
+            return (
+                [(0, geom.asWkt(), (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()))],
+                [(geom, 0)],
+                source_crs,
+                name,
+            )
```

```diff
@@ -527,12 +535,12 @@
         metric_fields = "&".join(
             f"field={name}:double(12,3)" for name, _label in METRIC_FIELDS
         )
-        definition = (
-            f"Polygon?crs={crs.authid()}&field=feature_id:string(64)&{metric_fields}"
-        )
+        definition = f"Polygon?field=feature_id:string(64)&{metric_fields}"
         layer = QgsVectorLayer(definition, f"gsw_stats_{self._stats_name}", "memory")
         if not layer.isValid():
             return None
+        layer.setCrs(crs)
```

```diff
@@ -561,7 +569,7 @@
                 item = QTableWidgetItem(text)
                 if column > 0:
-                    item.setTextAlignment(ALIGN_RIGHT | int(item.textAlignment()))
+                    item.setTextAlignment(ALIGN_RIGHT | ALIGN_VCENTER)
                 self._table.setItem(row_index, column, item)
```

```diff
@@ -612,9 +620,9 @@
         self._layer_combo.clear()
         for layer in QgsProject.instance().mapLayers().values():
-            if layer.type() != QgsMapLayer.VectorLayer:
+            if layer.type() != VECTOR_LAYER:
                 continue
-            if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
+            if layer.geometryType() != POLYGON_GEOMETRY:
                 continue
             self._layer_combo.addItem(layer.name(), layer.id())
```

```diff
@@ -630,7 +638,6 @@
         feature.setAttributes(["aoi"])
         layer.dataProvider().addFeatures([feature])
         layer.updateExtents()
-        self._temp_layers.append(layer)
         return layer
```

```diff
@@ -789,5 +796,10 @@
         self._settings.setValue("layers", ",".join(self._selected_layer_keys()))
 
+    def cleanup(self) -> None:
+        self._restore_previous_tool()
+        self._save_settings()
+
     def closeEvent(self, event) -> None:  # noqa: N802 - имя из Qt
-        self._save_settings()
+        self.cleanup()
         super().closeEvent(event)
```

И вызываем `self.dock.cleanup()` в `gsw_tools/plugin.py`:

```diff
--- a/gsw_tools/plugin.py
+++ b/gsw_tools/plugin.py
@@ -59,6 +59,7 @@
             self.provider = None
 
         if self.dock is not None:
+            self.dock.cleanup()
             self.iface.removeDockWidget(self.dock)
             self.dock.deleteLater()
             self.dock = None
```

---

## 3. Многопоточность, GDAL и управление ресурсами

### 3.1. Уникальные пути `/vsimem/` и thread-local опции GDAL (`gsw_tools/core/mosaic.py`)

```diff
--- a/gsw_tools/core/mosaic.py
+++ b/gsw_tools/core/mosaic.py
@@ -9,6 +9,7 @@
 from __future__ import annotations
 
 from contextlib import contextmanager
+import uuid
 from pathlib import Path
 from typing import Iterator, Optional, Sequence, Tuple
 
@@ -19,7 +20,6 @@
 CREATION_OPTIONS = ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=2", "BIGTIFF=IF_SAFER"]
 
 _CUTLINE_LAYER = "cutline"
-_CUTLINE_PATH = "/vsimem/gsw_cutline.geojson"
 
 
 class MosaicError(RuntimeError):
@@ -53,23 +53,26 @@
         "GDAL_HTTP_MAX_RETRY": "2",
         "GDAL_HTTP_RETRY_DELAY": "2",
     }
-    previous = {key: gdal.GetConfigOption(key) for key in options}
+    get_opt = getattr(gdal, "GetThreadLocalConfigOption", gdal.GetConfigOption)
+    set_opt = getattr(gdal, "SetThreadLocalConfigOption", gdal.SetConfigOption)
+    previous = {key: get_opt(key) for key in options}
     try:
         for key, value in options.items():
-            gdal.SetConfigOption(key, value)
+            set_opt(key, value)
         yield
     finally:
         for key, value in previous.items():
-            gdal.SetConfigOption(key, value)
+            set_opt(key, value)
 
 
 def _write_cutline(wkt: str) -> str:
     """Пишет контур AOI в ``/vsimem`` как GeoJSON и возвращает путь."""
     gdal = _gdal()
     from osgeo import ogr, osr
 
-    if gdal.VSIStatL(_CUTLINE_PATH) is not None:
-        gdal.Unlink(_CUTLINE_PATH)
+    cutline_path = f"/vsimem/gsw_cutline_{uuid.uuid4().hex}.geojson"
+    if gdal.VSIStatL(cutline_path) is not None:
+        gdal.Unlink(cutline_path)
 
     geometry = ogr.CreateGeometryFromWkt(wkt)
     if geometry is None:
@@ -79,13 +82,13 @@
     srs.ImportFromEPSG(4326)
     srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
 
-    data_source = ogr.GetDriverByName("GeoJSON").CreateDataSource(_CUTLINE_PATH)
+    data_source = ogr.GetDriverByName("GeoJSON").CreateDataSource(cutline_path)
     layer = data_source.CreateLayer(_CUTLINE_LAYER, srs, ogr.wkbPolygon)
     feature = ogr.Feature(layer.GetLayerDefn())
     feature.SetGeometry(geometry)
     layer.CreateFeature(feature)
     feature = None
     data_source = None
-    return _CUTLINE_PATH
+    return cutline_path
```

---

### 3.2. Отмена и оценка размера в `gsw_tools/processing/alg_water_stats.py`

* Учитываем `extent` в `estimate_size_mb`.
* Проверяем `feedback.isCanceled()` после `pipeline.zone_rows()`.
* Переводим `QVariant` и `QgsProcessingParameterFile.Folder` на `compat.py`.
* Удаляем неиспользуемый импорт `tile_url`.

```diff
--- a/gsw_tools/processing/alg_water_stats.py
+++ b/gsw_tools/processing/alg_water_stats.py
@@ -13,7 +13,7 @@
 from pathlib import Path
 from typing import Dict, List, Optional, Sequence, Tuple
 
-from qgis.PyQt.QtCore import QCoreApplication, QVariant
+from qgis.PyQt.QtCore import QCoreApplication
 from qgis.core import (
     QgsApplication,
     QgsCoordinateReferenceSystem,
@@ -37,7 +37,8 @@
 from ..core import download, mosaic, pipeline
 from ..core.constants import CACHE_DIR_NAME, MAX_TILES_WITHOUT_CONFIRM, VERSIONS
 from ..core.pipeline import METRIC_FIELDS
-from ..core.tiles import tile_url, tiles_for_bbox
+from ..core.tiles import tiles_for_bbox
+from ..gui.compat import FIELD_DOUBLE, FIELD_STRING, FILE_PARAM_FOLDER
```

```diff
@@ -141,7 +142,7 @@
             QgsProcessingParameterFile(
                 self.CACHE_DIR,
                 self.tr("Tile cache folder"),
-                behavior=QgsProcessingParameterFile.Folder,
+                behavior=FILE_PARAM_FOLDER,
                 defaultValue=self._default_cache_dir(),
                 optional=True,
             )
@@ -200,7 +201,8 @@
         except ValueError as exc:
             raise QgsProcessingException(str(exc)) from exc
 
-        estimated_mb = download.estimate_size_mb(tiles, ["transitions"])
+        needed = ["transitions"] + (["extent"] if with_extent else [])
+        estimated_mb = download.estimate_size_mb(tiles, needed)
         feedback.pushInfo(
             self.tr("Polygons: {count}; tiles: {tiles}; ~{size}").format(
                 count=len(geometries), tiles=len(tiles), size=download.human_mb(estimated_mb)
@@ -213,7 +215,6 @@
                 ).format(count=len(tiles), size=download.human_mb(estimated_mb))
             )
 
-        needed = ["transitions"] + (["extent"] if with_extent else [])
         context_manager = mosaic.network_config() if mode == self.MODE_VSICURL else nullcontext()
 
         with context_manager:
@@ -227,6 +228,8 @@
             rows = pipeline.zone_rows(
                 datasets, features, feedback=feedback, progress_start=30.0, progress_span=60.0
             )
+            if feedback.isCanceled():
+                return {}
```

```diff
@@ -286,11 +289,11 @@
     def _prepare_output(self, parameters, context, source, id_field: str):
         fields = QgsFields()
         if id_field:
-            id_attribute = QgsField("feature_id", QVariant.String)
+            id_attribute = QgsField("feature_id", FIELD_STRING)
             id_attribute.setLength(64)
             fields.append(id_attribute)
         for name, _label in METRIC_FIELDS:
-            attribute = QgsField(name, QVariant.Double)
+            attribute = QgsField(name, FIELD_DOUBLE)
             attribute.setLength(12)
             attribute.setPrecision(4)
             fields.append(attribute)
```

---

### 3.3. Докачка полностью скачанного `.part` и быстрая отмена (`gsw_tools/core/download.py`)

```diff
--- a/gsw_tools/core/download.py
+++ b/gsw_tools/core/download.py
@@ -177,6 +177,11 @@
     last_error = ""
     for attempt in range(1, retries + 2):
         offset = part.stat().st_size if part.exists() else 0
+        if offset == expected:
+            os.replace(part, dest)
+            if progress is not None:
+                progress(1.0)
+            return DownloadOutcome(STATUS_DOWNLOADED)
         if offset > expected:
             part.unlink(missing_ok=True)
             offset = 0
@@ -257,6 +262,8 @@
 
     for layer in layers:
         for tile in tiles:
+            if _is_canceled(feedback):
+                raise DownloadCanceled("Download canceled")
             path = cache_path(cache_dir, tile, layer, version)
             url = tile_url(tile, layer, version)
```

---

## 4. Логирование ошибок импорта в провайдере (`gsw_tools/processing/provider.py`)

```diff
--- a/gsw_tools/processing/provider.py
+++ b/gsw_tools/processing/provider.py
@@ -7,7 +7,7 @@
 from importlib import import_module
 from pathlib import Path
 
-from qgis.core import QgsProcessingProvider
+from qgis.core import Qgis, QgsMessageLog, QgsProcessingProvider
 from qgis.PyQt.QtGui import QIcon
 
 RESOURCES_DIR = Path(__file__).resolve().parents[1] / "resources"
@@ -39,7 +39,12 @@
         for module_name, class_name in _ALGORITHMS:
             try:
                 module = import_module(f"{__package__}.{module_name}")
-            except ImportError:
+            except ImportError as exc:
+                QgsMessageLog.logMessage(
+                    f"Failed to load algorithm module {module_name}: {exc}",
+                    "GSW Tools",
+                    Qgis.Warning,
+                )
                 continue
             self.addAlgorithm(getattr(module, class_name)())
```

---

## 5. Проверка после применения патча

1. Запустить линтер и тесты без QGIS:
   ```bash
   ruff check gsw_tools scripts
   pytest gsw_tools/tests/test_tiles.py gsw_tools/tests/test_download.py gsw_tools/tests/test_stats.py
   ```
2. Запустить тесты в окружении QGIS (включая обновлённый `test_geometry_bounds` в `test_stats_gdal.py`):
   ```bash
   pytest gsw_tools/tests/
   ```
3. Вручную проверить в QGIS:
   - режим `/vsicurl/` в панели и в Processing;
   - отмену длительной загрузки и расчёта статистики;
   - обработку сетевой ошибки (например, при отключённом интернете) в панели.