"""Константы JRC Global Surface Water.

Значения проверены по официальным хранилищам JRC 2026-12-11 (см. ``docs/data_notes.md``).
Модуль не зависит от QGIS и может использоваться в обычных тестах.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

#: Сторона тайла, градусы.
TILE_SIZE_DEG = 10.0

#: Размер пикселя исходных данных, градусы (~30 м на экваторе).
PIXEL_SIZE_DEG = 0.00025

#: Сторона тайла, пиксели.
TILE_PIXELS = 40_000

#: CRS исходных данных.
DATASET_CRS = "EPSG:4326"

#: NoData для всех слоёв, кроме ``extent``.
NODATA = 255

#: ``extent``: 0 = «воды не было», отдельного NoData нет.
EXTENT_NODATA = 0

#: Имя подкаталога кэша в профиле QGIS.
CACHE_DIR_NAME = "gsw_cache"

#: Сколько тайлов скачиваем без подтверждения пользователя.
MAX_TILES_WITHOUT_CONFIRM = 4


@dataclass(frozen=True)
class DatasetVersion:
    """Версия датасета GSW.

    ``ul_*`` — допустимый диапазон координат верхнего левого угла тайла
    (именно по ним строится имя файла).
    """

    key: str
    label: str
    base_url: str
    #: Шаблон имени файла: ``{layer}`` и ``{tile}``.
    filename_template: str
    ul_lon_min: float
    ul_lon_max: float
    ul_lat_min: float
    ul_lat_max: float
    #: Инвентарь проверен по листингу хранилища.
    inventory_verified: bool = True
    #: Сжатие основного файла (для логов и диагностики).
    compression: str = ""


V1_5_2024 = DatasetVersion(
    key="v1_5_2024",
    label="V1.5 (1984–2024)",
    base_url=(
        "https://s3.waw4-1.cloudferro.com/swift/v1/global-surface-water"
        "/download2024/Aggregated/VER1-5"
    ),
    filename_template="{layer}_{tile}_v1_5_2024.tif",
    ul_lon_min=-180.0,
    ul_lon_max=170.0,
    ul_lat_min=-50.0,
    ul_lat_max=80.0,
    inventory_verified=True,
    compression="ZSTD (occurrence — Deflate)",
)

V1_4_2021 = DatasetVersion(
    key="v1_4_2021",
    label="V1.4 (1984–2021, deprecated)",
    base_url="https://storage.googleapis.com/global-surface-water/downloads2021",
    filename_template="{layer}_{tile}v1_4_2021.tif",
    ul_lon_min=-180.0,
    ul_lon_max=170.0,
    ul_lat_min=-50.0,
    ul_lat_max=80.0,
    inventory_verified=False,
    compression="LZW",
)

VERSIONS: Dict[str, DatasetVersion] = {v.key: v for v in (V1_5_2024, V1_4_2021)}

DEFAULT_VERSION = V1_5_2024


@dataclass(frozen=True)
class LayerInfo:
    """Описание слоя данных."""

    key: str
    name_ru: str
    name_en: str
    value_min: int
    value_max: int
    nodata: int
    #: Консервативная оценка размера «сухопутного» тайла, МБ (для оценки объёма).
    approx_mb: float
    #: Категориальный слой (палитра) или непрерывный (градиент).
    categorical: bool = False
    description_ru: str = ""
    description_en: str = ""


LAYERS: Dict[str, LayerInfo] = {
    "occurrence": LayerInfo(
        key="occurrence",
        name_ru="Повторяемость воды",
        name_en="Occurrence",
        value_min=0,
        value_max=100,
        nodata=NODATA,
        approx_mb=55.0,
        description_ru="Процент времени (1984–2024), когда в пикселе была вода.",
        description_en="Share of time (1984-2024) water was present in a pixel.",
    ),
    "change": LayerInfo(
        key="change",
        name_ru="Интенсивность изменений",
        name_en="Change intensity",
        value_min=0,
        value_max=200,
        nodata=NODATA,
        approx_mb=25.0,
        description_ru="Изменение occurrence между эпохами; 100 — без изменений.",
        description_en="Change in occurrence between epochs; 100 means no change.",
    ),
    "seasonality": LayerInfo(
        key="seasonality",
        name_ru="Сезонность",
        name_en="Seasonality",
        value_min=0,
        value_max=12,
        nodata=NODATA,
        approx_mb=8.0,
        categorical=True,
        description_ru="Сколько месяцев в году в пикселе была вода (0–12).",
        description_en="Number of months per year with water (0-12).",
    ),
    "recurrence": LayerInfo(
        key="recurrence",
        name_ru="Повторяемость по годам",
        name_en="Recurrence",
        value_min=0,
        value_max=100,
        nodata=NODATA,
        approx_mb=18.0,
        description_ru="Процент лет, в которые вода возвращалась.",
        description_en="Share of years in which water returned.",
    ),
    "transitions": LayerInfo(
        key="transitions",
        name_ru="Переходы классов воды",
        name_en="Transitions",
        value_min=0,
        value_max=10,
        nodata=NODATA,
        approx_mb=12.0,
        categorical=True,
        description_ru="Класс изменения между первой и последней эпохой.",
        description_en="Change class between the first and the last epoch.",
    ),
    "extent": LayerInfo(
        key="extent",
        name_ru="Максимальная площадь воды",
        name_en="Maximum water extent",
        value_min=0,
        value_max=1,
        nodata=EXTENT_NODATA,
        approx_mb=8.0,
        categorical=True,
        description_ru="1 — вода была хотя бы раз, 0 — не было.",
        description_en="1 - water detected at least once, 0 - never.",
    ),
}

LAYER_KEYS: Tuple[str, ...] = tuple(LAYERS)


@dataclass(frozen=True)
class TransitionClass:
    """Класс слоя ``transitions``."""

    code: int
    name_en: str
    name_ru: str
    color: str


#: Официальная таблица классов (GEE ``JRC/GSW1_4/GlobalSurfaceWater`` и ``transitions.qml`` JRC).
TRANSITIONS: Dict[int, TransitionClass] = {
    0: TransitionClass(0, "Not water", "Нет воды", "#ffffff"),
    1: TransitionClass(1, "Permanent", "Постоянная", "#0000dd"),
    2: TransitionClass(2, "New permanent", "Новая постоянная", "#22b14c"),
    3: TransitionClass(3, "Lost permanent", "Исчезнувшая постоянная", "#d12d3e"),
    4: TransitionClass(4, "Seasonal", "Сезонная", "#99d9ea"),
    5: TransitionClass(5, "New seasonal", "Новая сезонная", "#b5e61d"),
    6: TransitionClass(6, "Lost seasonal", "Исчезнувшая сезонная", "#e6a1aa"),
    7: TransitionClass(7, "Seasonal to permanent", "Сезонная → постоянная", "#ff7f27"),
    8: TransitionClass(8, "Permanent to seasonal", "Постоянная → сезонная", "#ffc90e"),
    9: TransitionClass(9, "Ephemeral permanent", "Эпизодическая (постоянная)", "#7f7f7f"),
    10: TransitionClass(10, "Ephemeral seasonal", "Эпизодическая (сезонная)", "#c3c3c3"),
}


def transition_name(code: int, lang: str = "ru") -> str:
    """Человекочитаемое имя класса ``transitions`` (для легенды и отчётов)."""
    cls = TRANSITIONS.get(int(code))
    if cls is None:
        return str(code)
    return cls.name_ru if lang == "ru" else cls.name_en