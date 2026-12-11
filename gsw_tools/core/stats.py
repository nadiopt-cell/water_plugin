"""Зональная статистика по слоям GSW с точной площадью пикселя.

Площадь пикселя не константа: в географических координатах она уменьшается
к полюсам. Здесь считается точная площадь полосы широты на эллипсоиде WGS84:

    dA/dφ = 2π·a²(1−e²)·cosφ / (1−e²·sin²φ)²

Для полосы широт ``[φ1, φ2]`` площадь при полной долготе равна

    A = 2π·a²(1−e²) · [F(φ2) − F(φ1)],
    F(φ) = sinφ / (2(1−e²sin²φ)) + ln((1+e·sinφ)/(1−e·sinφ)) / (4e),

а доля ширины по долготе — просто ``Δλ / 360`` (меридианы не влияют на площадь).

Определения групп классов ``transitions`` зафиксированы здесь и в
``docs/decisions.md`` (D-007): «perm»/«seas» — состояние **в конце периода**,
поэтому они пересекаются с «new»/«lost» и не суммируются в «воду» напрямую.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .constants import NODATA, PIXEL_SIZE_DEG

WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
WGS84_E = math.sqrt(WGS84_E2)

#: Группы классов ``transitions`` для отчёта (ключи — имена атрибутов).
TRANSITION_GROUPS: Dict[str, Tuple[int, ...]] = {
    "perm_km2": (1, 2, 7),
    "seas_km2": (4, 5, 8),
    "ephem_km2": (9, 10),
    "new_km2": (2, 5),
    "lost_km2": (3, 6),
    "s2p_km2": (7,),
    "p2s_km2": (8,),
}

#: Все классы воды (0 — «нет воды», 255 — нет данных).
WATER_CODES: Tuple[int, ...] = tuple(range(1, 11))


def _antiderivative(lat_deg: float) -> float:
    rad = math.radians(lat_deg)
    u = math.sin(rad)
    return u / (2.0 * (1.0 - WGS84_E2 * u * u)) + math.log(
        (1.0 + WGS84_E * u) / (1.0 - WGS84_E * u)
    ) / (4.0 * WGS84_E)


def zone_area_m2(lat_low_deg: float, lat_high_deg: float) -> float:
    """Площадь полосы широт при полной долготе, м²."""
    return (
        2.0
        * math.pi
        * WGS84_A
        * WGS84_A
        * (1.0 - WGS84_E2)
        * (_antiderivative(lat_high_deg) - _antiderivative(lat_low_deg))
    )


def pixel_area_km2(lat_center_deg: float, resolution_deg: float = PIXEL_SIZE_DEG) -> float:
    """Площадь пикселя ``resolution_deg × resolution_deg`` на широте центра, км²."""
    half = resolution_deg / 2.0
    area_m2 = zone_area_m2(lat_center_deg - half, lat_center_deg + half)
    return area_m2 * resolution_deg / 360.0 / 1e6


def row_areas_km2(
    lat_top_deg: float,
    resolution_deg: float,
    rows: int,
    lon_width_deg: float = PIXEL_SIZE_DEG,
) -> np.ndarray:
    """Площадь одного пикселя каждой строки окна, км².

    ``lat_top_deg`` — северная граница первой строки; ширина пикселя —
    ``lon_width_deg``.
    """
    tops = lat_top_deg - np.arange(rows, dtype=float) * resolution_deg
    areas = np.empty(rows, dtype=float)
    for index in range(rows):
        top = float(tops[index])
        areas[index] = zone_area_m2(top - resolution_deg, top) * lon_width_deg / 360.0 / 1e6
    return areas


@dataclass
class ZoneStats:
    """Итоги по одной зоне (полигону)."""

    #: Площадь зоны по маске, км².
    zone_km2: float = 0.0
    #: Площадь воды (классы 1–10), км².
    water_km2: float = 0.0
    #: Площадь по каждому коду класса, км².
    classes: Dict[int, float] = field(default_factory=dict)
    #: Площади групп (``perm_km2`` и т. д.), км².
    groups: Dict[str, float] = field(default_factory=dict)
    pixels: int = 0
    water_pixels: int = 0

    @property
    def water_pct(self) -> float:
        """Доля воды от площади зоны, %."""
        if self.zone_km2 <= 0:
            return 0.0
        return self.water_km2 / self.zone_km2 * 100.0

    def group_pct(self, key: str) -> float:
        if self.zone_km2 <= 0:
            return 0.0
        return self.groups.get(key, 0.0) / self.zone_km2 * 100.0


def _zone_mask(classes: np.ndarray, mask: Optional[np.ndarray]) -> np.ndarray:
    """Пиксели, входящие в зону (полигон или всё окно)."""
    if mask is None:
        return np.ones(classes.shape, dtype=bool)
    mask = np.asarray(mask).astype(bool)
    if mask.shape != classes.shape:
        raise ValueError("Mask size does not match the window")
    return mask


def _valid_mask(
    classes: np.ndarray,
    mask: Optional[np.ndarray],
    nodata: int = NODATA,
) -> np.ndarray:
    """Зона без пикселей NoData: по ним классы не считаются."""
    return _zone_mask(classes, mask) & (classes != nodata)


def class_areas(
    classes: np.ndarray,
    row_areas: np.ndarray,
    mask: Optional[np.ndarray] = None,
    nodata: int = NODATA,
) -> Tuple[Dict[int, float], float, int]:
    """Площади по кодам классов внутри зоны.

    Площадь зоны считается по маске целиком (пиксели NoData входят в неё),
    а классы — только по пикселям с данными.

    Возвращает ``(площади по кодам, площадь зоны, число пикселей зоны)``.
    """
    classes = np.asarray(classes)
    if classes.ndim != 2:
        raise ValueError("Expected a 2-D array of classes")
    if row_areas.shape[0] != classes.shape[0]:
        raise ValueError("Row area count does not match the window height")

    # row_areas — площадь одного пикселя строки, поэтому просто раскидываем по строкам.
    weights = np.broadcast_to(np.asarray(row_areas, dtype=float)[:, None], classes.shape)
    zone = _zone_mask(classes, mask)
    valid = zone & (classes != nodata)

    areas: Dict[int, float] = {}
    for code in np.unique(classes[valid]):
        areas[int(code)] = float(weights[valid & (classes == code)].sum())
    return areas, float(weights[zone].sum()), int(zone.sum())


def summarize(
    classes: np.ndarray,
    row_areas: np.ndarray,
    mask: Optional[np.ndarray] = None,
    nodata: int = NODATA,
) -> ZoneStats:
    """Считает :class:`ZoneStats` по окну классов и площадям строк."""
    areas, zone_area, zone_pixels = class_areas(classes, row_areas, mask, nodata)

    groups: Dict[str, float] = {}
    for name, codes in TRANSITION_GROUPS.items():
        groups[name] = float(sum(areas.get(code, 0.0) for code in codes))

    water_area = float(sum(areas.get(code, 0.0) for code in WATER_CODES))
    valid = _valid_mask(np.asarray(classes), mask, nodata)
    water_pixels = int((np.isin(np.asarray(classes), WATER_CODES) & valid).sum())

    return ZoneStats(
        zone_km2=zone_area,
        water_km2=water_area,
        classes=areas,
        groups=groups,
        pixels=zone_pixels,
        water_pixels=water_pixels,
    )


def extent_area(
    values: np.ndarray,
    row_areas: np.ndarray,
    mask: Optional[np.ndarray] = None,
) -> float:
    """Площадь «вода была хотя бы раз» по слою ``extent``, км²."""
    values = np.asarray(values)
    weights = np.broadcast_to(np.asarray(row_areas, dtype=float)[:, None], values.shape)
    selected = values == 1
    if mask is not None:
        selected &= np.asarray(mask).astype(bool)
    return float(weights[selected].sum())
# ---------------------------------------------------------------------------
# чтение растров и маски (требуется GDAL)
# ---------------------------------------------------------------------------


def _gdal():
    try:
        from osgeo import gdal
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError("GDAL (osgeo) not found. Run inside QGIS.") from exc
    return gdal


@dataclass
class RasterWindow:
    """Окно растра и его геопривязка."""

    values: np.ndarray
    geotransform: Tuple[float, ...]
    nodata: float

    @property
    def rows(self) -> int:
        return int(self.values.shape[0])

    @property
    def cols(self) -> int:
        return int(self.values.shape[1])

    @property
    def lat_top(self) -> float:
        """Широта северной границы первой строки."""
        return float(self.geotransform[3])

    @property
    def resolution(self) -> float:
        return abs(float(self.geotransform[5]))

    @property
    def lon_width(self) -> float:
        return abs(float(self.geotransform[1]))


def read_window(source, west: float, south: float, east: float, north: float):
    """Читает окно растра по bbox в EPSG:4326 без интерполяции.

    ``source`` — путь или уже открытый ``gdal.Dataset`` (например, VRT).
    Возвращает :class:`RasterWindow` или ``None``, если окно пустое.
    """
    gdal = _gdal()
    try:
        dataset = source if hasattr(source, "GetRasterBand") else gdal.Open(str(source))
    except (RuntimeError, OSError) as exc:
        # GDAL может быть настроен на исключения (gdal.UseExceptions)
        raise ValueError(f"Could not open the raster: {source}") from exc
    if dataset is None:
        raise ValueError(f"Could not open the raster: {source}")

    transform = dataset.GetGeoTransform()
    inverse = gdal.InvGeoTransform(transform)
    x_west, y_north = gdal.ApplyGeoTransform(inverse, west, north)
    x_east, y_south = gdal.ApplyGeoTransform(inverse, east, south)

    xoff = int(math.floor(min(x_west, x_east)))
    yoff = int(math.floor(min(y_north, y_south)))
    xend = int(math.ceil(max(x_west, x_east)))
    yend = int(math.ceil(max(y_north, y_south)))

    xoff = max(0, min(dataset.RasterXSize, xoff))
    yoff = max(0, min(dataset.RasterYSize, yoff))
    xend = max(0, min(dataset.RasterXSize, xend))
    yend = max(0, min(dataset.RasterYSize, yend))
    xsize = xend - xoff
    ysize = yend - yoff
    if xsize <= 0 or ysize <= 0:
        return None

    band = dataset.GetRasterBand(1)
    values = band.ReadAsArray(xoff, yoff, xsize, ysize)
    if values is None:
        return None
    window_transform = (
        transform[0] + xoff * transform[1] + yoff * transform[2],
        transform[1],
        transform[2],
        transform[3] + xoff * transform[4] + yoff * transform[5],
        transform[4],
        transform[5],
    )
    return RasterWindow(np.asarray(values), window_transform, band.GetNoDataValue())


def geometry_bounds(wkt: str) -> Tuple[float, float, float, float]:
    """Границы геометрии ``(west, south, east, north)``."""
    from osgeo import ogr

    geometry = ogr.CreateGeometryFromWkt(wkt)
    if geometry is None:
        raise ValueError("Could not parse the polygon WKT")
    min_x, max_x, min_y, max_y = geometry.GetEnvelope()
    return (min_x, min_y, max_x, max_y)


def _polygon_path(wkt: str, path: Optional[str] = None) -> str:
    """Пишет полигон в ``/vsimem`` как GeoJSON и возвращает путь."""
    gdal = _gdal()
    from osgeo import ogr, osr

    path = path or f"/vsimem/gsw_stats_polygon_{uuid.uuid4().hex}.geojson"
    if gdal.VSIStatL(path) is not None:
        gdal.Unlink(path)

    geometry = ogr.CreateGeometryFromWkt(wkt)
    if geometry is None:
        raise ValueError("Could not parse the polygon WKT")

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    data_source = ogr.GetDriverByName("GeoJSON").CreateDataSource(path)
    layer = data_source.CreateLayer("mask", srs, ogr.wkbPolygon)
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(geometry)
    layer.CreateFeature(feature)
    feature = None
    data_source = None
    return path


def polygon_mask(wkt: str, window: RasterWindow) -> np.ndarray:
    """Растеризует полигон на сетке окна (1 — внутри, 0 — снаружи)."""
    gdal = _gdal()
    from osgeo import osr

    driver = gdal.GetDriverByName("MEM")
    dataset = driver.Create("", window.cols, window.rows, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform(list(window.geotransform))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())

    path = _polygon_path(wkt)
    try:
        gdal.Rasterize(dataset, path, burnValues=[1])
    finally:
        gdal.Unlink(path)

    mask = dataset.GetRasterBand(1).ReadAsArray()
    dataset = None
    return np.asarray(mask) > 0


def zonal_stats(source, wkt: str, bbox: Tuple[float, float, float, float]) -> ZoneStats:
    """Статистика по полигону: окно → маска → площади с поправкой на широту."""
    window = read_window(source, *bbox)
    if window is None:
        return ZoneStats()
    mask = polygon_mask(wkt, window)
    if not mask.any():
        return ZoneStats()
    row_areas = row_areas_km2(window.lat_top, window.resolution, window.rows, window.lon_width)
    return summarize(window.values, row_areas, mask)


def extent_km2(source, wkt: str, bbox: Tuple[float, float, float, float]) -> float:
    """Площадь «вода была хотя бы раз» по слою ``extent``, км²."""
    window = read_window(source, *bbox)
    if window is None:
        return 0.0
    mask = polygon_mask(wkt, window)
    if not mask.any():
        return 0.0
    row_areas = row_areas_km2(window.lat_top, window.resolution, window.rows, window.lon_width)
    return extent_area(window.values, row_areas, mask)