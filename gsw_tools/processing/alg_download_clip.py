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
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProcessingParameterFolderDestination,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)

from ..core import download, mosaic, styles
from ..core.constants import (
    CACHE_DIR_NAME,
    LAYERS,
    LAYER_KEYS,
    MAX_TILES_WITHOUT_CONFIRM,
    NODATA,
    VERSIONS,
)
from ..core.tiles import tile_url, tiles_for_bbox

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

        rect, cutline_wkt, aoi_name = self._resolve_aoi(parameters, context)
        if rect is None or rect.isEmpty():
            raise QgsProcessingException(
                self.tr("Не задана область интереса: укажите слой или экстент")
            )

        try:
            tiles = tiles_for_bbox(
                rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum(), version
            )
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

        aoi_name = self._sanitize(aoi_name)

        try:
            if mode == self.MODE_DOWNLOAD:
                results = download.fetch_tiles(
                    tiles,
                    layer_keys,
                    cache_dir,
                    version,
                    feedback=feedback,
                    progress_start=0.0,
                    progress_span=70.0,
                )
                sources = download.group_paths(results)
                missing = sum(1 for item in results if item.status == download.STATUS_MISSING)
                failed = sum(1 for item in results if item.status == download.STATUS_FAILED)
                if missing:
                    feedback.pushInfo(
                        self.tr("Пропущено тайлов без данных: {count}").format(count=missing)
                    )
                if failed:
                    feedback.pushWarning(
                        self.tr("Не удалось скачать тайлов: {count}").format(count=failed)
                    )
            else:
                sources = self._vsicurl_sources(tiles, layer_keys, version, feedback)

            written = self._build_layers(
                sources=sources,
                layer_keys=layer_keys,
                out_dir=out_dir,
                aoi_name=aoi_name,
                bbox=(
                    rect.xMinimum(),
                    rect.yMinimum(),
                    rect.xMaximum(),
                    rect.yMaximum(),
                ),
                cutline_wkt=cutline_wkt if clip else None,
                network=(mode == self.MODE_VSICURL),
                progress_start=70.0 if mode == self.MODE_DOWNLOAD else 20.0,
                feedback=feedback,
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
        return {self.OUTPUT_DIR: str(out_dir)}

    # ------------------------------------------------------------------
    # вспомогательные методы
    # ------------------------------------------------------------------

    def _resolve_aoi(
        self, parameters, context
    ) -> Tuple[Optional[QgsRectangle], Optional[str], str]:
        """Возвращает bbox AOI в EPSG:4326 и (если есть) WKT контура."""
        crs_4326 = QgsCoordinateReferenceSystem(CRS_WGS84)

        source = self.parameterAsSource(parameters, self.AOI, context)
        if source is not None:
            transform = QgsCoordinateTransform(
                source.sourceCrs(), crs_4326, context.transformContext()
            )
            rect = QgsRectangle()
            geometries: List[QgsGeometry] = []
            for feature in source.getFeatures():
                geometry = feature.geometry()
                if geometry is None or geometry.isEmpty():
                    continue
                geometry = QgsGeometry(geometry)
                geometry.transform(transform)
                rect.combineExtentWith(geometry.boundingBox())
                if self.parameterAsBool(parameters, self.CLIP, context):
                    if geometry.isMultipart():
                        geometries.extend(geometry.asGeometryCollection())
                    else:
                        geometries.append(geometry)
            if rect.isEmpty():
                return None, None, "aoi"
            union = QgsGeometry.unaryUnion(geometries) if geometries else None
            wkt = union.asWkt() if union is not None and not union.isEmpty() else None
            underlying = source.source() if hasattr(source, "source") else None
            name = getattr(underlying, "name", lambda: "")() if underlying is not None else ""
            return rect, wkt, name or "aoi"

        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        if extent is None or extent.isEmpty():
            return None, None, "aoi"
        extent_crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        if extent_crs.isValid() and extent_crs.authid() != CRS_WGS84:
            extent = QgsCoordinateTransform(
                extent_crs, crs_4326, context.transformContext()
            ).transformBoundingBox(extent)
        return extent, None, "aoi"

    def _vsicurl_sources(self, tiles, layer_keys, version, feedback) -> dict:
        """Формирует /vsicurl/-адреса, пропуская отсутствующие тайлы."""
        sources: dict = {}
        total = max(1, len(tiles) * len(layer_keys))
        done = 0
        with mosaic.network_config():
            for layer_key in layer_keys:
                for tile in tiles:
                    url = mosaic.vsicurl_url(tile_url(tile, layer_key, version))
                    try:
                        available = download.remote_size(url) is not None
                    except download.DownloadError as exc:
                        feedback.pushWarning(str(exc))
                        available = False
                    if available:
                        sources.setdefault(layer_key, []).append(url)
                    done += 1
                    feedback.setProgress(int(done / total * 20))
        return sources

    def _build_layers(
        self,
        sources: dict,
        layer_keys: Sequence[str],
        out_dir: Path,
        aoi_name: str,
        bbox: Tuple[float, float, float, float],
        cutline_wkt: Optional[str],
        network: bool,
        progress_start: float,
        feedback,
    ) -> List[Tuple[Path, str]]:
        written: List[Tuple[Path, str]] = []
        step = 75.0 / max(1, len(layer_keys))
        context_manager = mosaic.network_config() if network else nullcontext()

        with context_manager:
            for index, layer_key in enumerate(layer_keys):
                layer_sources = sources.get(layer_key, [])
                if not layer_sources:
                    feedback.pushWarning(
                        self.tr("Слой «{name}»: тайлов с данными не найдено").format(
                            name=LAYERS[layer_key].name_ru
                        )
                    )
                    continue
                out_path = out_dir / f"gsw_{layer_key}_{aoi_name}.tif"
                mosaic.build_mosaic(
                    layer_sources,
                    out_path,
                    bbox,
                    cutline_wkt=cutline_wkt,
                    nodata=NODATA,
                    feedback=feedback,
                    progress_start=progress_start + index * step,
                    progress_span=step,
                )
                written.append((out_path, layer_key))
                feedback.pushInfo(self.tr("Готово: {path}").format(path=out_path))
        return written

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
