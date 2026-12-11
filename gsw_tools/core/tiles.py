"""Сопоставление AOI с тайлами JRC GSW, имена тайлов и URL.

Модуль намеренно не зависит от QGIS и GDAL — это чистая арифметика по координатам,
поэтому покрывается быстрыми тестами в обычном Python.

Геометрия: тайл ``10°×10°`` задаётся координатами **верхнего левого угла** и покрывает
полуинтервал ``[lon_ul, lon_ul + 10) × [lat_ul - 10, lat_ul)``. Полуоткрытые интервалы
дают однозначность на границах: bbox ``(10, 10, 20, 20)`` — это ровно один тайл ``10E_20N``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import FrozenSet, List, Tuple

from .constants import DEFAULT_VERSION, LAYERS, TILE_SIZE_DEG, DatasetVersion

LON_MIN = -180.0
LON_MAX = 180.0
LAT_MIN = -90.0
LAT_MAX = 90.0

#: Допуск для значений, попадающих на границу тайла из-за погрешности float.
_EPS = 1e-9

_NAME_RE = re.compile(r"^(?P<lon>\d{1,3})(?P<lon_h>[EW])_(?P<lat>\d{1,2})(?P<lat_h>[NS])$")


def wrap_longitude(lon: float) -> float:
    """Приводит долготу к полуинтервалу ``[-180, 180)``.

    >>> wrap_longitude(190.0)
    -170.0
    >>> wrap_longitude(180.0)
    -180.0
    """
    if not math.isfinite(lon):
        raise ValueError(f"Invalid longitude: {lon!r}")
    return (lon + 180.0) % 360.0 - 180.0


def format_lon(lon: float) -> str:
    """Долгота в имени тайла: ``40E``, ``10W``, ``0E``."""
    value = int(round(lon))
    return f"{abs(value)}{'E' if value >= 0 else 'W'}"


def format_lat(lat: float) -> str:
    """Широта в имени тайла: ``50N``, ``40S``, ``0N``."""
    value = int(round(lat))
    return f"{abs(value)}{'N' if value >= 0 else 'S'}"


@dataclass(frozen=True, order=True)
class Tile:
    """Тайл JRC GSW, заданный координатами верхнего левого угла."""

    lon_ul: int
    lat_ul: int

    def __post_init__(self) -> None:
        for value, name in ((self.lon_ul, "lon_ul"), (self.lat_ul, "lat_ul")):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer, got {value!r}")
            if value % int(TILE_SIZE_DEG):
                raise ValueError(f"{name} must be a multiple of {TILE_SIZE_DEG:g}, got {value}")
        if not (LON_MIN <= self.lon_ul < LON_MAX):
            raise ValueError(f"lon_ul is out of range [-180, 180): {self.lon_ul}")
        if not (LAT_MIN < self.lat_ul <= LAT_MAX):
            raise ValueError(f"lat_ul is out of range (-90, 90]: {self.lat_ul}")

    @property
    def name(self) -> str:
        """Имя тайла в нотации JRC, например ``40E_50N``."""
        return f"{format_lon(self.lon_ul)}_{format_lat(self.lat_ul)}"

    @property
    def bounds(self) -> Tuple[float, float, float, float]:
        """Границы тайла ``(west, south, east, north)`` в EPSG:4326."""
        return (
            float(self.lon_ul),
            float(self.lat_ul) - TILE_SIZE_DEG,
            float(self.lon_ul) + TILE_SIZE_DEG,
            float(self.lat_ul),
        )

    @property
    def is_known(self) -> bool:
        """Есть ли тайл в инвентаре текущей версии данных."""
        return is_known_tile(self)

    def __str__(self) -> str:  # pragma: no cover - удобство логов
        return self.name


def parse_name(name: str) -> Tile:
    """Разбирает имя тайла JRC (``40E_50N``) в :class:`Tile`."""
    match = _NAME_RE.match(name.strip())
    if match is None:
        raise ValueError(f"Could not parse the tile name: {name!r}")
    lon = int(match.group("lon")) * (-1 if match.group("lon_h") == "W" else 1)
    lat = int(match.group("lat")) * (-1 if match.group("lat_h") == "S" else 1)
    return Tile(lon, lat)


def normalize_lon_interval(west: float, east: float) -> List[Tuple[float, float]]:
    """Разбивает интервал долгот на части внутри ``[-180, 180]``.

    Понимает три способа задать AOI:

    * обычный интервал ``west < east`` (в том числе ``east > 180``);
    * пересечение антимеридиана ``west > east`` (``170 … -170``);
    * весь мир (``|east - west| >= 360``).

    >>> normalize_lon_interval(170.0, -170.0)
    [(170.0, 180.0), (-180.0, -170.0)]
    >>> normalize_lon_interval(-180.0, 180.0)
    [(-180.0, 180.0)]
    """
    if not (math.isfinite(west) and math.isfinite(east)):
        raise ValueError("AOI longitudes must be finite numbers")

    span = east - west
    if span <= 0:
        span = (wrap_longitude(east) - wrap_longitude(west)) % 360.0
    if span <= 0:
        raise ValueError("Degenerate longitude interval: west and east edges are equal")
    if span >= 360.0:
        return [(LON_MIN, LON_MAX)]

    start = wrap_longitude(west)
    end = start + span
    if end <= LON_MAX:
        return [(start, end)]
    return [(start, LON_MAX), (LON_MIN, end - 360.0)]


def _lon_indices(west: float, east: float) -> range:
    """Индексы ``lon_ul / 10`` тайлов, пересекающих ``[west, east)``."""
    first = math.floor(west / TILE_SIZE_DEG + _EPS)
    last = math.ceil(east / TILE_SIZE_DEG - _EPS) - 1
    return range(int(first), int(last) + 1)


def _lat_ul_indices(south: float, north: float) -> range:
    """Индексы ``lat_ul / 10`` тайлов, пересекающих ``[south, north)``.

    Тайл с ``lat_ul = 10 m`` покрывает ``[10 (m - 1), 10 m)``.
    """
    first = math.floor(south / TILE_SIZE_DEG + _EPS) + 1
    last = math.ceil(north / TILE_SIZE_DEG - _EPS)
    return range(int(first), int(last) + 1)


def tiles_for_bbox(
    west: float,
    south: float,
    east: float,
    north: float,
    version: DatasetVersion = DEFAULT_VERSION,
) -> List[Tile]:
    """Возвращает упорядоченный список тайлов, покрывающих bbox AOI.

    AOI за пределами покрытия версии (например, Антарктика в V1.5) обрезается;
    если пересечения нет вовсе — :class:`ValueError`.
    """
    coords = (west, south, east, north)
    if not all(math.isfinite(value) for value in coords):
        raise ValueError("AOI coordinates must be finite numbers")
    if south >= north:
        raise ValueError("The AOI south edge must be smaller than the north edge")

    # Покрытие версии: тайлы с lat_ul из [ul_lat_min, ul_lat_max] покрывают
    # широты [ul_lat_min - 10, ul_lat_max].
    lat_low = max(south, version.ul_lat_min - TILE_SIZE_DEG, LAT_MIN)
    lat_high = min(north, version.ul_lat_max, LAT_MAX)
    if lat_low >= lat_high:
        raise ValueError(
            f"AOI is outside the coverage of {version.label}: "
            f"latitudes {south:g}…{north:g} do not intersect "
            f"{version.ul_lat_min - TILE_SIZE_DEG:g}…{version.ul_lat_max:g}"
        )

    lat_indices = _lat_ul_indices(lat_low, lat_high)
    lat_indices = range(
        max(lat_indices.start, int(version.ul_lat_min // TILE_SIZE_DEG)),
        min(lat_indices.stop - 1, int(version.ul_lat_max // TILE_SIZE_DEG)) + 1,
    )
    if len(lat_indices) == 0:
        raise ValueError(f"AOI is outside the coverage of {version.label}")

    tiles: List[Tile] = []
    for part_west, part_east in normalize_lon_interval(west, east):
        for i in _lon_indices(part_west, part_east):
            for m in lat_indices:
                tiles.append(Tile(int(TILE_SIZE_DEG) * i, int(TILE_SIZE_DEG) * m))
    return sorted(set(tiles))


@lru_cache(maxsize=None)
def known_tiles(version: DatasetVersion = DEFAULT_VERSION) -> FrozenSet[Tile]:
    """Тайлы, наличие которых подтверждено листингом хранилища.

    Для версий без проверенного инвентаря возвращает пустое множество —
    в этом случае наличие тайла определяется запросом (404 = «нет данных»).
    """
    if not version.inventory_verified:
        return frozenset()
    step = int(TILE_SIZE_DEG)
    lons = range(int(version.ul_lon_min), int(version.ul_lon_max) + 1, step)
    lats = range(int(version.ul_lat_min), int(version.ul_lat_max) + 1, step)
    return frozenset(Tile(lon, lat) for lon in lons for lat in lats)


def is_known_tile(tile: Tile, version: DatasetVersion = DEFAULT_VERSION) -> bool:
    """Есть ли тайл в инвентаре версии (неизвестный инвентарь — считаем, что есть)."""
    known = known_tiles(version)
    return tile in known if known else True


def tile_filename(tile: Tile, layer: str, version: DatasetVersion = DEFAULT_VERSION) -> str:
    """Имя файла тайла, например ``occurrence_40E_50N_v1_5_2024.tif``."""
    if layer not in LAYERS:
        raise ValueError(f"Unknown layer: {layer!r}; expected one of {sorted(LAYERS)}")
    return version.filename_template.format(layer=layer, tile=tile.name)


def tile_url(tile: Tile, layer: str, version: DatasetVersion = DEFAULT_VERSION) -> str:
    """Полный URL тайла в хранилище JRC."""
    return f"{version.base_url}/{layer}/{tile_filename(tile, layer, version)}"