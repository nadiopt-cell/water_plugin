"""Алгоритм Processing «Статистика воды по полигонам».

Считает по каждому полигону площади постоянной, сезонной, новой и потерянной
воды по слою ``transitions`` (и максимальную площадь по ``extent``). Площадь
пикселя считается точно, с поправкой на широту (см. :mod:`gsw_tools.core.stats`).
"""

from __future__ import annotations

import csv
from contextlib import nullcontext
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from qgis.PyQt.QtCore import QCoreApplication, QVariant
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsRectangle,
)

from ..core import download, mosaic, stats
from ..core.constants import (
    CACHE_DIR_NAME,
    LAYERS,
    MAX_TILES_WITHOUT_CONFIRM,
    VERSIONS,
)
from ..core.tiles import tile_url, tiles_for_bbox

CRS_WGS84 = "EPSG:4326"

#: Порядок и подписи числовых атрибутов результата (имена ≤ 10 символов для SHP).
METRIC_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("total_km2", "Площадь зоны, км²"),
    ("water_km2", "Вода всего, км²"),
    ("water_pct", "Доля воды, %"),
    ("perm_km2", "Постоянная вода, км²"),
    ("seas_km2", "Сезонная вода, км²"),
    ("ephem_km2", "Эпизодическая вода, км²"),
    ("new_km2", "Новая вода, км²"),
    ("lost_km2", "Потерянная вода, км²"),
    ("s2p_km2", "Сезонная → постоянная, км²"),
    ("p2s_km2", "Постоянная → сезонная, км²"),
    ("maxext_km2", "Максимальная площадь воды, км²"),
)


class WaterStatsAlgorithm(QgsProcessingAlgorithm):
    """Площади воды по полигонам."""

    POLYGONS = "POLYGONS"
    ID_FIELD = "ID_FIELD"
    WITH_EXTENT = "WITH_EXTENT"
    VERSION = "VERSION"
    MODE = "MODE"
    CACHE_DIR = "CACHE_DIR"
    ALLOW_LARGE = "ALLOW_LARGE"
    OUTPUT = "OUTPUT"
    CSV = "CSV"

    MODE_DOWNLOAD = 0
    MODE_VSICURL = 1

    def name(self) -> str:  # noqa: A003
        return "waterstats"

    def displayName(self) -> str:  # noqa: N802
        return self.tr("Статистика воды по полигонам")

    def group(self) -> str:
        return self.tr("Анализ")

    def groupId(self) -> str:  # noqa: N802
        return "analysis"

    def createInstance(self) -> "WaterStatsAlgorithm":
        return WaterStatsAlgorithm()

    def tr(self, message: str) -> str:
        return QCoreApplication.translate("WaterStatsAlgorithm", message)

    def shortHelpString(self) -> str:  # noqa: N802
        return self.tr(
            "Для каждого полигона считает площади воды по слою transitions: "
            "постоянная, сезонная, эпизодическая, новая и потерянная, сезонная→постоянная "
            "и наоборот, а также долю воды от площади полигона.\n\n"
            "Площадь пикселя считается точно на эллипсоиде WGS84 с поправкой на широту "
            "(на 60° пиксель вдвое меньше, чем на экваторе).\n\n"
            "«Постоянная» и «сезонная» — состояние в конце периода, поэтому они пересекаются "
            "с «новой» и «потерянной» водой: см. docs/decisions.md (D-007)."
        )

    # ------------------------------------------------------------------
    # параметры
    # ------------------------------------------------------------------

    def initAlgorithm(self, config=None) -> None:  # noqa: N802
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.POLYGONS,
                self.tr("Полигоны для расчёта"),
                [QgsProcessing.TypeVectorPolygon],
            )
        )
        self.addParameter(
            QgsProcessingParameterField(
                self.ID_FIELD,
                self.tr("Поле-идентификатор (необязательно)"),
                parentLayerParameterName=self.POLYGONS,
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.WITH_EXTENT,
                self.tr("Считать максимальную площадь воды (слой extent)"),
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.VERSION,
                self.tr("Версия датасета"),
                options=[version.label for version in VERSIONS.values()],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.MODE,
                self.tr("Режим получения данных"),
                options=[
                    self.tr("Скачать тайлы в кэш"),
                    self.tr("Читать по сети /vsicurl/"),
                ],
                defaultValue=self.MODE_DOWNLOAD,
            )
        )
        self.addParameter(
            QgsProcessingParameterFile(
                self.CACHE_DIR,
                self.tr("Папка кэша тайлов"),
                behavior=QgsProcessingParameterFile.Folder,
                defaultValue=self._default_cache_dir(),
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.ALLOW_LARGE,
                self.tr("Разрешить большой AOI (больше {count} тайлов)").format(
                    count=MAX_TILES_WITHOUT_CONFIRM
                ),
                defaultValue=False,
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT, self.tr("Полигоны с площадями")
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.CSV,
                self.tr("Таблица CSV (необязательно)"),
                self.tr("CSV (*.csv)"),
                optional=True,
            )
        )

    # ------------------------------------------------------------------
    # выполнение
    # ------------------------------------------------------------------

    def processAlgorithm(self, parameters, context, feedback):  # noqa: N802
        source = self.parameterAsSource(parameters, self.POLYGONS, context)
        if source is None:
            raise QgsProcessingException(self.tr("Не задан слой полигонов"))

        version = list(VERSIONS.values())[self.parameterAsEnum(parameters, self.VERSION, context)]
        mode = self.parameterAsEnum(parameters, self.MODE, context)
        with_extent = self.parameterAsBool(parameters, self.WITH_EXTENT, context)
        allow_large = self.parameterAsBool(parameters, self.ALLOW_LARGE, context)
        cache_dir = Path(
            self.parameterAsString(parameters, self.CACHE_DIR, context) or self._default_cache_dir()
        )
        id_field = self.parameterAsString(parameters, self.ID_FIELD, context)

        geometries = self._collect_geometries(source, context, id_field)
        if not geometries:
            raise QgsProcessingException(self.tr("В слое нет полигонов с геометрией"))

        overall = QgsRectangle()
        for item in geometries:
            overall.combineExtentWith(item["rect"])

        try:
            tiles = tiles_for_bbox(
                overall.xMinimum(),
                overall.yMinimum(),
                overall.xMaximum(),
                overall.yMaximum(),
                version,
            )
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc

        estimated_mb = download.estimate_size_mb(tiles, ["transitions"])
        feedback.pushInfo(
            self.tr("Полигонов: {count}; тайлов: {tiles}; ~{size}").format(
                count=len(geometries), tiles=len(tiles), size=download.human_mb(estimated_mb)
            )
        )
        if len(tiles) > MAX_TILES_WITHOUT_CONFIRM and not allow_large:
            raise QgsProcessingException(
                self.tr(
                    "AOI покрывает {count} тайлов (~{size}). Включите «Разрешить большой AOI» "
                    "или уменьшите область."
                ).format(count=len(tiles), size=download.human_mb(estimated_mb))
            )

        needed = ["transitions"] + (["extent"] if with_extent else [])
        context_manager = mosaic.network_config() if mode == self.MODE_VSICURL else nullcontext()

        with context_manager:
            datasets = self._open_datasets(
                tiles, needed, version, mode, cache_dir, feedback
            )
            if "transitions" not in datasets:
                raise QgsProcessingException(
                    self.tr("Не удалось получить слой transitions: нет доступных тайлов")
                )

            fields, sink, sink_id = self._prepare_output(parameters, context, source, id_field)
            rows: List[Dict[str, object]] = []

            total = len(geometries)
            for index, item in enumerate(geometries):
                if feedback.isCanceled():
                    break
                wkt = item["wkt"]
                bbox = item["bbox"]
                result = stats.zonal_stats(datasets["transitions"], wkt, bbox)
                max_extent = (
                    stats.extent_km2(datasets["extent"], wkt, bbox)
                    if "extent" in datasets
                    else None
                )

                feature = QgsFeature(fields)
                feature.setGeometry(item["geometry"])
                feature_id = item["feature_id"]
                if id_field:
                    feature.setAttribute("feature_id", str(feature_id))
                for name, _label in METRIC_FIELDS:
                    if name == "maxext_km2":
                        value = max_extent if max_extent is not None else None
                    elif name in ("total_km2", "water_km2", "water_pct"):
                        value = {
                            "total_km2": result.zone_km2,
                            "water_km2": result.water_km2,
                            "water_pct": result.water_pct,
                        }[name]
                    else:
                        value = result.groups.get(name, 0.0)
                    if value is not None:
                        feature.setAttribute(name, float(value))

                sink.addFeature(feature)
                rows.append(
                    {
                        "feature_id": feature_id,
                        "total_km2": round(result.zone_km2, 4),
                        "water_km2": round(result.water_km2, 4),
                        "water_pct": round(result.water_pct, 2),
                        **{
                            name: round(result.groups.get(name, 0.0), 4)
                            for name in result.groups
                        },
                        "maxext_km2": round(max_extent, 4) if max_extent is not None else "",
                    }
                )
                feedback.setProgress(int((index + 1) / total * 90) + 5)

        csv_path = self._write_csv(parameters, context, rows, feedback)
        feedback.setProgress(100)
        outputs = {self.OUTPUT: sink_id}
        if csv_path:
            outputs[self.CSV] = csv_path
        return outputs

    # ------------------------------------------------------------------
    # вспомогательные методы
    # ------------------------------------------------------------------

    def _collect_geometries(self, source, context, id_field: str = "") -> List[dict]:
        crs_4326 = QgsCoordinateReferenceSystem(CRS_WGS84)
        transform = QgsCoordinateTransform(
            source.sourceCrs(), crs_4326, context.transformContext()
        )
        id_index = source.fields().lookupField(id_field) if id_field else -1
        items: List[dict] = []
        for feature in source.getFeatures():
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            projected = QgsGeometry(geometry)
            projected.transform(transform)
            bbox = projected.boundingBox()
            items.append(
                {
                    "feature_id": feature[id_index] if id_index >= 0 else feature.id(),
                    "geometry": geometry,
                    "wkt": projected.asWkt(),
                    "bbox": (
                        bbox.xMinimum(),
                        bbox.yMinimum(),
                        bbox.xMaximum(),
                        bbox.yMaximum(),
                    ),
                    "rect": bbox,
                }
            )
        return items

    def _open_datasets(
        self,
        tiles: Sequence,
        layers: Sequence[str],
        version,
        mode: int,
        cache_dir: Path,
        feedback,
    ) -> Dict[str, object]:
        datasets: Dict[str, object] = {}
        if mode == self.MODE_DOWNLOAD:
            results = download.fetch_tiles(
                tiles, layers, cache_dir, version, feedback=feedback, progress_span=30.0
            )
            grouped = download.group_paths(results)
            for layer_key in layers:
                paths = grouped.get(layer_key) or []
                if not paths:
                    feedback.pushWarning(
                        self.tr("Слой «{name}»: тайлов с данными нет").format(
                            name=LAYERS[layer_key].name_ru
                        )
                    )
                    continue
                datasets[layer_key] = mosaic.open_vrt(paths)
        else:
            for layer_key in layers:
                urls = []
                for tile in tiles:
                    url = mosaic.vsicurl_url(tile_url(tile, layer_key, version))
                    try:
                        if download.remote_size(url) is not None:
                            urls.append(url)
                    except download.DownloadError as exc:
                        feedback.pushWarning(str(exc))
                if urls:
                    datasets[layer_key] = mosaic.open_vrt(urls)
                else:
                    feedback.pushWarning(
                        self.tr("Слой «{name}»: тайлов с данными нет").format(
                            name=LAYERS[layer_key].name_ru
                        )
                    )
        return datasets

    def _prepare_output(self, parameters, context, source, id_field: str):
        fields = QgsFields()
        if id_field:
            id_attribute = QgsField("feature_id", QVariant.String)
            id_attribute.setLength(64)
            fields.append(id_attribute)
        for name, _label in METRIC_FIELDS:
            attribute = QgsField(name, QVariant.Double)
            attribute.setLength(12)
            attribute.setPrecision(4)
            fields.append(attribute)

        sink, sink_id = self.parameterAsSink(
            parameters,
            self.OUTPUT,
            context,
            fields,
            source.wkbType(),
            source.sourceCrs(),
        )
        if sink is None:
            raise QgsProcessingException(self.tr("Не удалось создать выходной слой"))
        return fields, sink, sink_id

    def _write_csv(self, parameters, context, rows: Sequence[dict], feedback) -> Optional[str]:
        path = self.parameterAsString(parameters, self.CSV, context)
        if not path:
            return None
        columns = ["feature_id", "total_km2", "water_km2", "water_pct"]
        for name, _label in METRIC_FIELDS:
            if name not in columns and name != "maxext_km2":
                columns.append(name)
        columns.append("maxext_km2")

        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, delimiter=";")
            writer.writeheader()
            for row in rows:
                writer.writerow({column: row.get(column, "") for column in columns})
        feedback.pushInfo(self.tr("Таблица сохранена: {path}").format(path=path))
        return path

    @staticmethod
    def _default_cache_dir() -> str:
        return str(Path(QgsApplication.qgisSettingsDirPath()) / CACHE_DIR_NAME)