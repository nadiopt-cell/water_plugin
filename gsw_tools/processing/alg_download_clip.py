"""Алгоритм Processing «Скачать и обрезать GSW».

Тонкая обёртка над ``core``: определяет тайлы по AOI, качает их в кэш (или
читает по ``/vsicurl/``), собирает мозаику с обрезкой и добавляет результат
в проект. Вся тяжёлая логика — в :mod:`gsw_tools.core`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from qgis.core import (
    QgsApplication,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingLayerPostProcessorInterface,
    QgsProcessingOutputMultipleLayers,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProcessingParameterFolderDestination,
)
from qgis.PyQt.QtCore import QCoreApplication

from ..core import aoi as aoi_module
from ..core import download, mosaic, pipeline, styles
from ..core.constants import (
    CACHE_DIR_NAME,
    LAYER_KEYS,
    LAYERS,
    MAX_TILES_WITHOUT_CONFIRM,
    VERSIONS,
)
from ..core.tiles import tiles_for_bbox
from ..gui.compat import FILE_PARAM_FOLDER

CRS_WGS84 = "EPSG:4326"


class _StylePostProcessor(QgsProcessingLayerPostProcessorInterface):
    """Применяет QML-стиль в главном потоке, когда слой загружается в проект."""

    def __init__(self, layer_key: str) -> None:
        super().__init__()
        self._layer_key = layer_key

    def postProcessLayer(self, layer, context, feedback) -> None:  # noqa: N802
        if layer is None or not layer.isValid():
            return
        if not styles.apply_to_layer(layer, self._layer_key):
            feedback.pushInfo(
                QCoreApplication.translate(
                    "DownloadClipAlgorithm",
                    "Raster layer opened without custom styling",
                )
            )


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
        return self.tr("Download and clip GSW")

    def group(self) -> str:
        return self.tr("Download")

    def groupId(self) -> str:  # noqa: N802 - имя требуется QGIS
        return "download"

    def createInstance(self) -> DownloadClipAlgorithm:
        return DownloadClipAlgorithm()

    def tr(self, message: str) -> str:
        """Перевод строк интерфейса (у QgsProcessingAlgorithm своего ``tr`` нет)."""
        return QCoreApplication.translate("DownloadClipAlgorithm", message)

    def shortHelpString(self) -> str:  # noqa: N802 - имя требуется QGIS
        return self.tr(
            "Finds JRC Global Surface Water tiles for the area of interest, downloads them into a resumable cache (or streams them via /vsicurl/), mosaics, clips by the AOI outline and adds the result to the project.\n\nData: EC JRC/Google, Pekel et al. (2016), Nature 540, 418-422."
        )

    # ------------------------------------------------------------------
    # параметры
    # ------------------------------------------------------------------

    def initAlgorithm(self, config=None) -> None:  # noqa: N802 - имя требуется QGIS
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.AOI,
                self.tr("Area of interest (polygons)"),
                [QgsProcessing.TypeVectorPolygon],
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterExtent(
                self.EXTENT,
                self.tr("...or an AOI extent"),
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.LAYERS,
                self.tr("Data layers"),
                options=[f"{info.name_en} ({key})" for key, info in LAYERS.items()],
                allowMultiple=True,
                defaultValue=[0, 4],
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.VERSION,
                self.tr("Dataset version"),
                options=[version.label for version in VERSIONS.values()],
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.MODE,
                self.tr("Data acquisition mode"),
                options=[
                    self.tr("Download to cache (fast afterwards, needs disk space)"),
                    self.tr("Read over network /vsicurl/ (no full download)"),
                ],
                defaultValue=self.MODE_DOWNLOAD,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.CLIP,
                self.tr("Clip by the AOI outline (otherwise bbox only)"),
                defaultValue=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFile(
                self.CACHE_DIR,
                self.tr("Tile cache folder"),
                behavior=FILE_PARAM_FOLDER,
                defaultValue=self._default_cache_dir(),
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFolderDestination(
                self.OUTPUT_DIR,
                self.tr("Output folder"),
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.LOAD,
                self.tr("Add the result to the project"),
                defaultValue=True,
            )
        )
        self.addOutput(
            QgsProcessingOutputMultipleLayers(
                self.OUTPUT_LAYERS, self.tr("Created layers")
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.ALLOW_LARGE,
                self.tr("Allow a large AOI (more than {count} tiles)").format(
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
            raise QgsProcessingException(self.tr("No data layer selected"))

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
                self.tr("Area of interest is not set: provide a layer or an extent")
            )

        try:
            tiles = tiles_for_bbox(*aoi.bbox, version)
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc

        estimated_mb = download.estimate_size_mb(tiles, layer_keys)
        feedback.pushInfo(
            self.tr("Tiles: {count}; estimated size: {size}").format(
                count=len(tiles), size=download.human_mb(estimated_mb)
            )
        )

        if len(tiles) > MAX_TILES_WITHOUT_CONFIRM and not allow_large:
            raise QgsProcessingException(
                self.tr(
                    "The AOI covers {count} tiles (~{size}). This is a large download. Enable \"Allow a large AOI\" or shrink the area."
                ).format(count=len(tiles), size=download.human_mb(estimated_mb))
            )
        if estimated_mb > 500:
            feedback.pushWarning(
                self.tr("Large download: ~{size}").format(size=download.human_mb(estimated_mb))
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

        if not written:
            raise QgsProcessingException(
                self.tr("No layers produced: no tiles with data found")
            )

        if load_result:
            self._load_results(written, context)

        feedback.setProgress(100)
        return {
            self.OUTPUT_DIR: str(out_dir),
            self.OUTPUT_LAYERS: [str(path) for path, _key in written],
        }

    # ------------------------------------------------------------------
    # вспомогательные методы
    # ------------------------------------------------------------------

    def _resolve_aoi(self, parameters, context) -> aoi_module.Aoi | None:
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

    def _load_results(
        self, written: Sequence[tuple[Path, str]], context: QgsProcessingContext
    ) -> None:
        """Просит QGIS загрузить результат в главном потоке.

        Алгоритм может выполняться в фоновой задаче (панель), поэтому
        ``QgsProject.addMapLayer`` здесь вызывать нельзя: слои и стили
        подключаются через ``addLayerToLoadOnCompletion``.
        """
        self._post_processors = []
        for path, layer_key in written:
            details = QgsProcessingContext.LayerDetails(
                path.stem, context.project(), self.OUTPUT_LAYERS
            )
            post_processor = _StylePostProcessor(layer_key)
            self._post_processors.append(post_processor)  # живёт вместе с алгоритмом
            details.setPostProcessor(post_processor)
            context.addLayerToLoadOnCompletion(str(path), details)

    @staticmethod
    def _sanitize(name: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
        return cleaned[:48] or "aoi"

    @staticmethod
    def _default_cache_dir() -> str:
        return str(Path(QgsApplication.qgisSettingsDirPath()) / CACHE_DIR_NAME)
