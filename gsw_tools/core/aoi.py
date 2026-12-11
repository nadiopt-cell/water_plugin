"""Область интереса (AOI): bbox в EPSG:4326, контур и имя.

Используется и алгоритмами Processing, и панелью — чтобы они одинаково
понимали экстент, выбранные объекты и нарисованный прямоугольник.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsRectangle,
)

CRS_WGS84 = "EPSG:4326"


@dataclass
class Aoi:
    """Область интереса в EPSG:4326."""

    #: ``(west, south, east, north)``
    bbox: Tuple[float, float, float, float]
    #: WKT контура для обрезки (``None`` — обрезать только по bbox).
    wkt: Optional[str] = None
    #: Человекочитаемое имя (имя слоя, ``aoi`` и т. п.).
    name: str = "aoi"

    @property
    def rect(self) -> QgsRectangle:
        return QgsRectangle(*self.bbox)

    def tiles(self, version=None):
        """Тайлы, покрывающие AOI (см. :func:`gsw_tools.core.tiles.tiles_for_bbox`)."""
        from .constants import DEFAULT_VERSION
        from .tiles import tiles_for_bbox

        return tiles_for_bbox(*self.bbox, version or DEFAULT_VERSION)

    def extent_parameter(self, crs_authid: str = CRS_WGS84) -> str:
        """Строка для параметра Processing ``QgsProcessingParameterExtent``."""
        west, south, east, north = self.bbox
        return f"{west},{east},{south},{north} [{crs_authid}]"


def _wgs84() -> QgsCoordinateReferenceSystem:
    return QgsCoordinateReferenceSystem(CRS_WGS84)


def to_wgs84(geometry: QgsGeometry, source_crs, transform_context=None) -> QgsGeometry:
    """Копия геометрии в EPSG:4326."""
    target = _wgs84()
    if source_crs is None or not source_crs.isValid() or source_crs == target:
        return geometry
    transform = QgsCoordinateTransform(source_crs, target, transform_context)
    projected = QgsGeometry(geometry)
    projected.transform(transform)
    return projected


def from_geometries(
    geometries: Iterable[QgsGeometry],
    source_crs=None,
    transform_context=None,
    clip: bool = True,
    name: str = "aoi",
) -> Optional[Aoi]:
    """Строит AOI по набору геометрий (bbox + объединённый контур)."""
    rect = QgsRectangle()
    parts: List[QgsGeometry] = []
    for geometry in geometries:
        if geometry is None or geometry.isEmpty():
            continue
        projected = to_wgs84(geometry, source_crs, transform_context)
        rect.combineExtentWith(projected.boundingBox())
        if clip:
            if projected.isMultipart():
                parts.extend(projected.asGeometryCollection())
            else:
                parts.append(projected)
    if rect.isNull() or rect.isEmpty():
        return None

    wkt = None
    if parts:
        union = QgsGeometry.unaryUnion(parts)
        if union is not None and not union.isEmpty():
            wkt = union.asWkt()

    return Aoi(
        bbox=(rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()),
        wkt=wkt,
        name=name,
    )


def from_extent(
    extent: Optional[QgsRectangle],
    crs=None,
    transform_context=None,
    name: str = "aoi",
) -> Optional[Aoi]:
    """AOI из прямоугольника (экстент канвы или нарисованный)."""
    if extent is None or extent.isEmpty():
        return None
    rect = QgsRectangle(extent)
    target = _wgs84()
    if crs is not None and crs.isValid() and crs != target:
        rect = QgsCoordinateTransform(crs, target, transform_context).transformBoundingBox(rect)
    return Aoi(
        bbox=(rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()),
        wkt=None,
        name=name,
    )


def source_name(source) -> str:
    """Имя источника: у слоя — своё, у Processing-источника — через ``source()``."""
    name = getattr(source, "name", None)
    if callable(name):
        value = name()
        if value:
            return value
    inner = getattr(source, "source", None)
    if callable(inner):
        layer = inner()
        layer_name = getattr(layer, "name", None)
        if callable(layer_name) and layer_name():
            return layer_name()
    return "aoi"


def from_source(
    source,
    transform_context=None,
    clip: bool = True,
) -> Optional[Aoi]:
    """AOI по всем объектам источника (``QgsVectorLayer`` или Processing-источник)."""
    return from_geometries(
        (feature.geometry() for feature in source.getFeatures()),
        source.sourceCrs(),
        transform_context,
        clip,
        source_name(source),
    )


def from_selected(
    layer,
    transform_context=None,
    clip: bool = True,
) -> Optional[Aoi]:
    """AOI по выделенным объектам слоя."""
    return from_geometries(
        (feature.geometry() for feature in layer.selectedFeatures()),
        layer.crs(),
        transform_context,
        clip,
        layer.name(),
    )


def from_bounds(
    west: float,
    south: float,
    east: float,
    north: float,
    wkt: Optional[str] = None,
    name: str = "aoi",
) -> Aoi:
    """AOI из готовых координат (удобно в тестах и скриптах)."""
    return Aoi(bbox=(west, south, east, north), wkt=wkt, name=name)