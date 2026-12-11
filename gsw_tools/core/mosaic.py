"""Мозаика тайлов JRC GSW и обрезка по AOI средствами GDAL.

``osgeo.gdal`` импортируется внутри функций, чтобы модуль оставался импортируемым
в обычном Python (тесты без GDAL проверяют только вспомогательную логику).
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Sequence, Tuple

from .constants import DATASET_CRS, NODATA, PIXEL_SIZE_DEG
from .feedback import is_canceled, report, push_info

#: Опции создания выходного GeoTIFF.
CREATION_OPTIONS = ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=2", "BIGTIFF=IF_SAFER"]

_CUTLINE_LAYER = "cutline"


class MosaicError(RuntimeError):
    """Не удалось собрать мозаику."""


class MosaicCanceled(RuntimeError):
    """Сборка мозаики отменена пользователем."""


def _gdal():
    try:
        from osgeo import gdal
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise MosaicError("GDAL (osgeo) not found. Run inside QGIS.") from exc
    return gdal


def vsicurl_url(url: str) -> str:
    """Оборачивает HTTP-адрес в виртуальную файловую систему GDAL."""
    return url if url.startswith("/vsicurl/") else f"/vsicurl/{url}"


@contextmanager
def network_config(timeout: float = 30.0) -> Iterator[None]:
    """Настройки GDAL для чтения по сети (``/vsicurl/``) на время блока."""
    gdal = _gdal()
    options = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": str(256 * 1024 * 1024),
        "GDAL_HTTP_TIMEOUT": str(int(timeout)),
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "2",
    }
    # Thread-local варианты не конфликтуют между фоновыми задачами.
    get_option = getattr(gdal, "GetThreadLocalConfigOption", gdal.GetConfigOption)
    set_option = getattr(gdal, "SetThreadLocalConfigOption", gdal.SetConfigOption)
    previous = {key: get_option(key) for key in options}
    try:
        for key, value in options.items():
            set_option(key, value)
        yield
    finally:
        for key, value in previous.items():
            set_option(key, value)


def _write_cutline(wkt: str) -> str:
    """Пишет контур AOI в ``/vsimem`` как GeoJSON и возвращает путь."""
    gdal = _gdal()
    from osgeo import ogr, osr

    cutline_path = f"/vsimem/gsw_cutline_{uuid.uuid4().hex}.geojson"
    if gdal.VSIStatL(cutline_path) is not None:
        gdal.Unlink(cutline_path)

    geometry = ogr.CreateGeometryFromWkt(wkt)
    if geometry is None:
        raise MosaicError("Could not parse the AOI outline (WKT)")

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    data_source = ogr.GetDriverByName("GeoJSON").CreateDataSource(cutline_path)
    layer = data_source.CreateLayer(_CUTLINE_LAYER, srs, ogr.wkbPolygon)
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(geometry)
    layer.CreateFeature(feature)
    feature = None
    data_source = None
    return cutline_path


def open_vrt(sources: Sequence[str]):
    """Строит VRT по списку тайлов (в памяти) и возвращает ``gdal.Dataset``."""
    gdal = _gdal()
    files = [str(source) for source in sources]
    if not files:
        raise MosaicError("No source tiles")
    try:
        virtual = gdal.BuildVRT("", files, resolution="highest")
    except RuntimeError as exc:
        raise MosaicError(f"Could not build the VRT: {exc}") from exc
    if virtual is None:
        raise MosaicError("Could not build a VRT from JRC GSW tiles")
    return virtual


def _warp_callback(feedback, start: float, span: float):
    def callback(complete: float, message: str, data) -> int:
        report(feedback, start + span * float(complete))
        return 0 if is_canceled(feedback) else 1

    return callback


def build_mosaic(
    sources: Sequence[str],
    out_path: Path,
    bbox: Tuple[float, float, float, float],
    *,
    cutline_wkt: Optional[str] = None,
    nodata: int = NODATA,
    resolution: float = PIXEL_SIZE_DEG,
    feedback=None,
    progress_start: float = 0.0,
    progress_span: float = 100.0,
) -> Path:
    """Собирает мозаику из тайлов и обрезает её по ``bbox``/контуру.

    ``sources`` — локальные пути или ``/vsicurl/``-адреса. Пиксельная сетка
    выравнивается по исходной (``tap``), чтобы статистика считалась без
    интерполяции.
    """
    gdal = _gdal()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    files = [str(source) for source in sources]
    if not files:
        raise MosaicError("No source tiles for the mosaic")

    push_info(feedback, f"Building a mosaic from {len(files)} tile(s) → {out_path.name}")

    virtual = open_vrt(files)

    options = {
        "format": "GTiff",
        "outputBounds": tuple(float(value) for value in bbox),
        "outputBoundsSRS": DATASET_CRS,
        "dstSRS": DATASET_CRS,
        "xRes": float(resolution),
        "yRes": float(resolution),
        "dstNodata": float(nodata),
        "targetAlignedPixels": True,
        "resampleAlg": "nearest",
        "creationOptions": CREATION_OPTIONS,
        "multithread": True,
        "warpOptions": ["NUM_THREADS=ALL_CPUS"],
        "callback": _warp_callback(feedback, progress_start, progress_span),
    }

    cutline_path: Optional[str] = None
    try:
        if cutline_wkt:
            cutline_path = _write_cutline(cutline_wkt)
            options["cutlineDSName"] = cutline_path
            options["cutlineLayer"] = _CUTLINE_LAYER
            options["cropToCutline"] = True

        try:
            result = gdal.Warp(str(out_path), virtual, **options)
        except RuntimeError as exc:
            if is_canceled(feedback):
                raise MosaicCanceled(f"Mosaic canceled: {out_path.name}") from exc
            raise MosaicError(f"GDAL Warp could not create {out_path}: {exc}") from exc
    finally:
        virtual = None
        if cutline_path is not None:
            gdal.Unlink(cutline_path)

    if result is None:
        if is_canceled(feedback):
            raise MosaicCanceled(f"Mosaic canceled: {out_path.name}")
        raise MosaicError(f"GDAL Warp could not create {out_path}")
    result.FlushCache()
    del result
    return out_path


def mosaic_extent(tiles_bounds: Sequence[Tuple[float, float, float, float]]) -> Optional[Tuple]:
    """Объединяет границы тайлов в один bbox ``(west, south, east, north)``."""
    if not tiles_bounds:
        return None
    west = min(bounds[0] for bounds in tiles_bounds)
    south = min(bounds[1] for bounds in tiles_bounds)
    east = max(bounds[2] for bounds in tiles_bounds)
    north = max(bounds[3] for bounds in tiles_bounds)
    return (west, south, east, north)