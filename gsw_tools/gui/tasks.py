"""Фоновые задачи панели.

Внутри задач нет объектов QGIS: панель заранее извлекает геометрию в WKT,
поэтому поток работает только с GDAL и ``core``. Это важно — читать слои
проекта из фонового потока нельзя, QGIS на этом падает.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from qgis.core import QgsTask

from ..core import pipeline
from ..core.constants import DEFAULT_VERSION, DatasetVersion
from ..core.tiles import Tile

#: Элемент списка районов: ``(id, wkt, bbox)``.
FeatureItem = Tuple[object, str, Tuple[float, float, float, float]]


def _cancel_flag():
    """``QgsTask.CanCancel`` в PyQt5 и ``QgsTask.Flag.CanCancel`` в PyQt6."""
    flags = getattr(QgsTask, "Flag", None)
    if flags is not None and hasattr(flags, "CanCancel"):
        return flags.CanCancel
    return QgsTask.CanCancel


class DownloadTask(QgsTask):
    """Скачивание тайлов и сборка обрезанных слоёв в фоне."""

    def __init__(
        self,
        tiles: Sequence[Tile],
        layers: Sequence[str],
        version: DatasetVersion,
        mode: int,
        cache_dir: Path,
        out_dir: Path,
        bbox: Tuple[float, float, float, float],
        cutline_wkt: Optional[str] = None,
        aoi_name: str = "aoi",
    ) -> None:
        super().__init__("GSW: скачивание и обрезка", _cancel_flag())
        self.tiles = list(tiles)
        self.layers = list(layers)
        self.version = version
        self.mode = mode
        self.cache_dir = Path(cache_dir)
        self.out_dir = Path(out_dir)
        self.bbox = bbox
        self.cutline_wkt = cutline_wkt
        self.aoi_name = aoi_name
        self.outputs: List[Tuple[Path, str]] = []
        self.error = ""

    def run(self) -> bool:  # noqa: D102 - QgsTask API
        try:
            sources = pipeline.fetch_sources(
                self.tiles,
                self.layers,
                self.version,
                self.mode,
                self.cache_dir,
                feedback=self,
                progress_start=0.0,
                progress_span=60.0,
            )
            if self.isCanceled():
                return False
            self.outputs = pipeline.build_layers(
                sources,
                self.layers,
                self.out_dir,
                self.bbox,
                cutline_wkt=self.cutline_wkt,
                aoi_name=self.aoi_name,
                network=(self.mode == pipeline.MODE_VSICURL),
                feedback=self,
                progress_start=60.0,
                progress_span=40.0,
            )
            return bool(self.outputs)
        except Exception as exc:  # noqa: BLE001 - сообщение пользователю в панель
            self.error = str(exc)
            return False


class StatsTask(QgsTask):
    """Расчёт площадей воды по подготовленным полигонам."""

    def __init__(
        self,
        tiles: Sequence[Tile],
        features: Sequence[FeatureItem],
        version: DatasetVersion = DEFAULT_VERSION,
        mode: int = pipeline.MODE_DOWNLOAD,
        cache_dir: Path = Path("."),
        with_extent: bool = False,
    ) -> None:
        super().__init__("GSW: статистика воды", _cancel_flag())
        self.tiles = list(tiles)
        self.features = list(features)
        self.version = version
        self.mode = mode
        self.cache_dir = Path(cache_dir)
        self.with_extent = with_extent
        self.rows: List[Dict[str, object]] = []
        self.error = ""

    def run(self) -> bool:  # noqa: D102 - QgsTask API
        try:
            layers = ["transitions"] + (["extent"] if self.with_extent else [])
            datasets = pipeline.open_datasets(
                self.tiles,
                layers,
                self.version,
                self.mode,
                self.cache_dir,
                feedback=self,
            )
            if "transitions" not in datasets:
                self.error = "Нет доступных тайлов transitions"
                return False
            if self.isCanceled():
                return False
            self.rows = pipeline.zone_rows(
                datasets,
                self.features,
                feedback=self,
                progress_start=30.0,
                progress_span=70.0,
            )
            return bool(self.rows)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            return False