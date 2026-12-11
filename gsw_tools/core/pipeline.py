"""Общий конвейер: тайлы → кэш или /vsicurl/ → мозаика → статистика.

Модуль не зависит от QGIS-объектов (только GDAL), поэтому его можно вызывать
и из алгоритмов Processing, и из фоновых задач панели: в потоке нет обращений
к слоям проекта, которые небезопасны вне главного потока.
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import download, mosaic, stats
from .constants import DEFAULT_VERSION, LAYERS, NODATA, DatasetVersion
from .feedback import is_canceled, push_info, push_warning, report
from .tiles import Tile, tile_url

MODE_DOWNLOAD = 0
MODE_VSICURL = 1

#: Числовые поля результата статистики: (имя атрибута, подпись).
METRIC_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("total_km2", "Zone area, km²"),
    ("water_km2", "Water total, km²"),
    ("water_pct", "Water share, %"),
    ("perm_km2", "Permanent water, km²"),
    ("seas_km2", "Seasonal water, km²"),
    ("ephem_km2", "Ephemeral water, km²"),
    ("new_km2", "New water, km²"),
    ("lost_km2", "Lost water, km²"),
    ("s2p_km2", "Seasonal → permanent, km²"),
    ("p2s_km2", "Permanent → seasonal, km²"),
    ("maxext_km2", "Maximum water extent, km²"),
)


def _layer_name(layer: str) -> str:
    info = LAYERS.get(layer)
    return info.name_en if info else layer


def fetch_sources(
    tiles: Sequence[Tile],
    layers: Sequence[str],
    version: DatasetVersion = DEFAULT_VERSION,
    mode: int = MODE_DOWNLOAD,
    cache_dir: Path = Path("."),
    feedback=None,
    progress_start: float = 0.0,
    progress_span: float = 100.0,
) -> Dict[str, List[str]]:
    """Готовит источники для мозаики: локальные файлы из кэша или /vsicurl/-адреса."""
    if mode == MODE_DOWNLOAD:
        results = download.fetch_tiles(
            tiles,
            layers,
            cache_dir,
            version,
            feedback=feedback,
            progress_start=progress_start,
            progress_span=progress_span,
        )
        grouped = download.group_paths(results)
        sources = {layer: [str(path) for path in paths] for layer, paths in grouped.items()}

        missing = sum(1 for result in results if result.status == download.STATUS_MISSING)
        failed = sum(1 for result in results if result.status == download.STATUS_FAILED)
        if missing:
            push_info(feedback, f"Tiles without data skipped: {missing}")
        if failed:
            push_warning(feedback, f"Tiles that failed to download: {failed}")
        for layer in layers:
            if not sources.get(layer):
                push_warning(feedback, f'Layer "{_layer_name(layer)}": no tiles with data')
        return sources

    sources = {}
    total = max(1, len(tiles) * len(layers))
    done = 0
    for layer in layers:
        for tile in tiles:
            raw_url = tile_url(tile, layer, version)
            try:
                # remote_size работает с обычным HTTP-адресом: префикс /vsicurl/
                # понимает только GDAL, urllib на нём падает с ValueError.
                available = download.remote_size(raw_url) is not None
            except download.DownloadError as exc:
                push_warning(feedback, str(exc))
                available = False
            if available:
                sources.setdefault(layer, []).append(mosaic.vsicurl_url(raw_url))
            done += 1
            report(feedback, progress_start + done / total * progress_span)
        if not sources.get(layer):
            push_warning(feedback, f'Layer "{_layer_name(layer)}": no tiles with data')
    return sources


def build_layers(
    sources: Dict[str, List[str]],
    layers: Sequence[str],
    out_dir: Path,
    bbox: Tuple[float, float, float, float],
    cutline_wkt: Optional[str] = None,
    aoi_name: str = "aoi",
    network: bool = False,
    feedback=None,
    progress_start: float = 0.0,
    progress_span: float = 100.0,
    nodata: int = NODATA,
) -> List[Tuple[Path, str]]:
    """Собирает по одному GeoTIFF на слой. Возвращает ``[(путь, слой)]``."""
    written: List[Tuple[Path, str]] = []
    out_dir = Path(out_dir)
    step = progress_span / max(1, len(layers))
    context_manager = mosaic.network_config() if network else nullcontext()

    with context_manager:
        for index, layer in enumerate(layers):
            files = sources.get(layer) or []
            if not files:
                push_warning(feedback, f'Layer "{_layer_name(layer)}": no tiles with data')
                continue
            out_path = out_dir / f"gsw_{layer}_{aoi_name}.tif"
            mosaic.build_mosaic(
                files,
                out_path,
                bbox,
                cutline_wkt=cutline_wkt,
                nodata=nodata,
                feedback=feedback,
                progress_start=progress_start + index * step,
                progress_span=step,
            )
            written.append((out_path, layer))
            push_info(feedback, f"Done: {out_path}")
    return written


def open_datasets(
    tiles: Sequence[Tile],
    layers: Sequence[str],
    version: DatasetVersion = DEFAULT_VERSION,
    mode: int = MODE_DOWNLOAD,
    cache_dir: Path = Path("."),
    feedback=None,
) -> Dict[str, object]:
    """Открывает по одному VRT на слой (данные из кэша или по сети)."""
    sources = fetch_sources(tiles, layers, version, mode, cache_dir, feedback)
    datasets: Dict[str, object] = {}
    for layer, files in sources.items():
        if files:
            datasets[layer] = mosaic.open_vrt(files)
    return datasets


def zone_rows(
    datasets: Dict[str, object],
    features: Sequence[Tuple[object, str, Tuple[float, float, float, float]]],
    feedback=None,
    progress_start: float = 0.0,
    progress_span: float = 100.0,
) -> List[Dict[str, object]]:
    """Считает площади по списку ``(id, wkt, bbox)``."""
    rows: List[Dict[str, object]] = []
    total = max(1, len(features))
    for index, (feature_id, wkt, bbox) in enumerate(features):
        if is_canceled(feedback):
            break
        result = stats.zonal_stats(datasets["transitions"], wkt, bbox)
        max_extent = (
            stats.extent_km2(datasets["extent"], wkt, bbox) if "extent" in datasets else None
        )
        row: Dict[str, object] = {
            "feature_id": feature_id,
            "total_km2": result.zone_km2,
            "water_km2": result.water_km2,
            "water_pct": result.water_pct,
            "maxext_km2": max_extent,
        }
        for name in result.groups:
            row[name] = result.groups[name]
        rows.append(row)
        report(feedback, progress_start + (index + 1) / total * progress_span)
    return rows