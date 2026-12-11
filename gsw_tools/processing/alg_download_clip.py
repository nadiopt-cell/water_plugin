"""Алгоритм Processing «Скачать и обрезать GSW».

Тонкая обёртка над ``core``: определяет тайлы по AOI, качает их в кэш (или
читает по ``/vsicurl/``), собирает мозаику с обрезкой и добавляет результат
в проект. Вся тяжёлая логика — в :mod:`gsw_tools.core`.
"""

from __future__ import annotations

import re
from contextlib import nullcontext
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsApplication,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProcessingOutputMultipleLayers,
    QgsProcessingParameterFolderDestination,
    QgsProject,
    QgsRasterLayer,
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

CRS_WGS84 = "EPSG:4326"


class DownloadClipAlgorithm(QgsProcessingAlgorithm):
    """Скачивание тайлов JRC GSW, мозаика и обрезка по AOI."""

    AOI = "AOI"
    EXTENT = "EXTENT"
    LAYERS = "LAYERS"
    VERSION = "VERSION"
    MODE = "MODE"
    CLIP = "CLIP"
    CACHE_DIR = "CACHE_DIR"
    OUTPUT_DIR = "OUTPUT_DIR"
    LOAD = "LOAD"
    ALLOW_LARGE = "ALLOW_LARGE"
    OUTPUT_LAYERS = "OUTPUT_LAYERS"

    MODE_DOWNLOAD = 0
    MODE_VSICURL = 1

    def name(self) -> str:  # noqa: A003 - имя требуется QGIS
        return "downloadclip"

    def displayName(self) -> str:  # noqa: N802 - имя требуется QGIS
        return self.tr("Скачать и обрезать GSW")

    def group(self) -> str:
        return self.tr("Загрузка")

    def groupId(self) -> str:  # noqa: N802 - имя требуется QGIS
        return "download"

    def createInstance(self) -> "DownloadClipAlgorithm":
        return DownloadClipAlgorithm()

    def tr(self, message: str) -> str:
        """Перевод строк интерфейса (у QgsProcessingAlgorithm своего ``tr`` нет)."""
        return QCoreApplication.translate("DownloadClipAlgorithm", message)

    def shortHelpString(self) -> str:  # noqa: N802 - имя требуется QGIS
        return self.tr(
            "Определяет тайлы JRC Global Surface Water по области интереса, скачивает их "
            "в кэш (с докачкой) или читает по сети через /vsicurl/, собирает мозаику, "
            "обрезает по контуру AOI и добавляет результат в проект.\n\n"
            "Данные: EC JRC/Google, Pekel et al. (2016), Nature 540, 418-422."
        )

    # ------------------------------------------------------------------
    # параметры
    # ------------------------------------------------------------------

    def initAlgorithm(self, config=None) -> None:  # noqa: N802 - имя требуется QGIS
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.AOI,
                self.tr("Область интереса (полигоны)"),
                [QgsProcessing.TypeVectorPolygon],
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterExtent(
                self.EXTENT,
                self.tr("...или экстент AOI"),
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.LAYERS,
                self.tr("Слои данных"),
                options=[f"{info.name_ru} ({key})" for key, info in LAYERS.items()],
                allowMultiple=True,
                defaultValue=[0, 4],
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
                    self.tr("Скачать в кэш (быстро потом, нужно место на диске)"),
                    self.tr("Читать по сети /vsicurl/ (без полной загрузки)"),
                ],
                defaultValue=self.MODE_DOWNLOAD,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.CLIP,
                self.tr("Обрезать по контуру AOI (иначе только по bbox)"),
                defaultValue=True,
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
            QgsProcessingParameterFolderDestination(
                self.OUTPUT_DIR,
                self.tr("Папка для результатов"),
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.LOAD,
                self.tr("Добавить результат в проект"),
                defaultValue=True,
            )
        )
        self.addOutput(
            QgsProcessingOutputMultipleLayers(
                self.OUTPUT_LAYERS, self.tr("Созданные слои")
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

    # ------------------------------------------------------------------
    # выполнение
    # ------------------------------------------------------------------

    def processAlgorithm(self, parameters, context, feedback):  # noqa: N802
        layer_keys = [
            LAYER_KEYS[index]
            for index in self.parameterAsEnums(parameters, self.LAYERS, context)
        ]
        if not layer_keys:
            raise QgsProcessingException(self.tr("Не выбран ни один слой данных"))

        versions = list(VERSIONS.values())
        version = versions[self.parameterAsEnum(parameters, self.VERSION, context)]
        mode = self.parameterAsEnum(parameters, self.MODE, context)
        clip = self.parameterAsBool(parameters, self.CLIP, context)
        load_result = self.parameterAsBool(parameters, self.LOAD, context)
        allow_large = self.parameterAsBool(parameters, self.ALLOW_LARGE, context)

        cache_dir = Path(
            self.parameterAsString(parameters, self.CACHE_DIR, context)
            or self._default_cache_dir()
        )
        out_dir = Path(self.parameterAsString(parameters, self.OUTPUT_DIR, context))
        out_dir.mkdir(parents=True, exist_ok=True)

        aoi = self._resolve_aoi(parameters, context)
        if aoi is None:
            raise QgsProcessingException(
                self.tr("Не задана область интереса: укажите слой или экстент")
            )

        try:
            tiles = tiles_for_bbox(*aoi.bbox, version)
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc

        estimated_mb = download.estimate_size_mb(tiles, layer_keys)
        feedback.pushInfo(
            self.tr("Тайлов: {count}; оценка объёма: {size}").format(
                count=len(tiles), size=download.human_mb(estimated_mb)
            )
        )

        if len(tiles) > MAX_TILES_WITHOUT_CONFIRM and not allow_large:
            raise QgsProcessingException(
                self.tr(
                    "AOI покрывает {count} тайлов (~{size}). Это большой объём. "
                    "Включите параметр «Разрешить большой AOI» или уменьшите область."
                ).format(count=len(tiles), size=download.human_mb(estimated_mb))
            )
        if estimated_mb > 500:
            feedback.pushWarning(
                self.tr("Большая загрузка: ~{size}").format(size=download.human_mb(estimated_mb))
            )

        aoi_name = self._sanitize(aoi.name)

        try:
            sources = pipeline.fetch_sources(
                tiles,
                layer_keys,
                version,
                mode,
                cache_dir,
                feedback=feedback,
                progress_start=0.0,
                progress_span=60.0,
            )
            written = pipeline.build_layers(
                sources,
                layer_keys,
                out_dir,
                aoi.bbox,
                cutline_wkt=aoi.wkt if clip else None,
                aoi_name=aoi_name,
                network=(mode == self.MODE_VSICURL),
                feedback=feedback,
                progress_start=60.0,
                progress_span=40.0,
            )
        except (download.DownloadCanceled, mosaic.MosaicCanceled):
            if feedback.isCanceled():
                return {}
            raise

        if feedback.isCanceled():
            return {}

        if load_result:
            self._load_results(written, feedback)

        if not written:
            raise QgsProcessingException(
                self.tr("Ни одного слоя не получено: тайлов с данными не найдено")
            )

        feedback.setProgress(100)
        return {
            self.OUTPUT_DIR: str(out_dir),
            self.OUTPUT_LAYERS: [str(path) for path, _key in written],
        }

    # ------------------------------------------------------------------
    # вспомогательные методы
    # ------------------------------------------------------------------

    def _resolve_aoi(self, parameters, context) -> Optional[aoi_module.Aoi]:
        """Область интереса: слой или экстент, всегда в EPSG:4326."""
        clip = self.parameterAsBool(parameters, self.CLIP, context)

        source = self.parameterAsSource(parameters, self.AOI, context)
        if source is not None:
            result = aoi_module.from_source(source, context.transformContext(), clip)
            if result is not None:
                return result

        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        extent_crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        return aoi_module.from_extent(extent, extent_crs, context.transformContext())

    def _load_results(self, written: Sequence[Tuple[Path, str]], feedback) -> None:
        for path, layer_key in written:
            raster = QgsRasterLayer(str(path), path.stem)
            if not raster.isValid():
                feedback.pushWarning(
                    self.tr("Не удалось открыть результат: {path}").format(path=path)
                )
                continue
            if not styles.apply_to_layer(raster, layer_key):
                feedback.pushInfo(
                    self.tr("Растровый слой открыт без пользовательской стилизации")
                )
            QgsProject.instance().addMapLayer(raster)

    @staticmethod
    def _sanitize(name: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
        return cleaned[:48] or "aoi"

    @staticmethod
    def _default_cache_dir() -> str:
        return str(Path(QgsApplication.qgisSettingsDirPath()) / CACHE_DIR_NAME)
