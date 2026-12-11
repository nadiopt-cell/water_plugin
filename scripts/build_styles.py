"""Генератор .qml-стилей для слоёв GSW.

Запуск под QGIS-питоном::

    python-qgis-ltr.bat scripts/build_styles.py

Скрипт создаёт по одному ``resources/styles/<слой>.qml``. Палитры подобраны
по официальной легенде JRC (см. ``docs/data_notes.md`` §5), но не являются
копией графики сайта.
"""

from __future__ import annotations

import sys
from pathlib import Path

from qgis.core import (
    QgsApplication,
    QgsColorRampShader,
    QgsPalettedRasterRenderer,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRasterTransparency,
    QgsSingleBandPseudoColorRenderer,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gsw_tools.core.constants import TRANSITIONS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STYLE_DIR = ROOT / "gsw_tools" / "resources" / "styles"
TEMP_RASTER = ROOT / ".cache" / "style_source.tif"

NODATA = 255


def _ramp(colors: list[str], count: int) -> list[str]:
    """Линейная интерполяция RGB между опорными цветами."""

    def parse(color: str) -> tuple[int, int, int]:
        value = color.lstrip("#")
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)

    stops = [parse(color) for color in colors]
    result: list[str] = []
    for index in range(count):
        position = index / max(1, count - 1) * (len(stops) - 1)
        left = int(position)
        right = min(left + 1, len(stops) - 1)
        fraction = position - left
        rgb = [
            round(stops[left][channel] + (stops[right][channel] - stops[left][channel]) * fraction)
            for channel in range(3)
        ]
        result.append("#{:02x}{:02x}{:02x}".format(*rgb))
    return result


def transparency(values: list[int]) -> QgsRasterTransparency:
    result = QgsRasterTransparency()
    pixels = []
    for value in values:
        item = QgsRasterTransparency.TransparentSingleValuePixel()
        # В QGIS 3.x поля структуры называются min/max, а не pixelValue.
        item.min = value
        item.max = value
        item.includeMinimum = True
        item.includeMaximum = True
        item.percentTransparent = 100.0
        pixels.append(item)
    result.setTransparentSingleValuePixelList(pixels)
    return result


def pseudocolor(layer, stops, minimum, maximum, hidden):
    from qgis.PyQt.QtGui import QColor

    shader_function = QgsColorRampShader(float(minimum), float(maximum))
    shader_function.setColorRampType(QgsColorRampShader.Interpolated)
    shader_function.setClassificationMode(QgsColorRampShader.Continuous)
    shader_function.setColorRampItemList(
        [
            QgsColorRampShader.ColorRampItem(value, QColor(color), label)
            for value, color, label in stops
        ]
    )
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(shader_function)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader)
    renderer.setClassificationMin(float(minimum))
    renderer.setClassificationMax(float(maximum))
    renderer.setRasterTransparency(transparency(hidden))
    return renderer


def paletted(layer, classes, hidden):
    from qgis.PyQt.QtGui import QColor

    items = [
        QgsPalettedRasterRenderer.Class(value, QColor(color), label)
        for value, color, label in classes
    ]
    renderer = QgsPalettedRasterRenderer(layer.dataProvider(), 1, items)
    renderer.setRasterTransparency(transparency(hidden))
    return renderer


def build_occurrence(layer):
    stops = [
        (1, "#eef7fc", "1 %"),
        (10, "#cfe7f7", "10 %"),
        (25, "#9dd0ee", "25 %"),
        (50, "#5fb0e0", "50 %"),
        (75, "#2f86c9", "75 %"),
        (100, "#0b3d78", "100 %"),
    ]
    return pseudocolor(layer, stops, 1, 100, [0, NODATA])


def build_recurrence(layer):
    stops = [
        (1, "#f2f8ef", "1 %"),
        (20, "#d6ecc4", "20 %"),
        (40, "#a9d78d", "40 %"),
        (60, "#6fbc5c", "60 %"),
        (80, "#3d8f4a", "80 %"),
        (100, "#14532d", "100 %"),
    ]
    return pseudocolor(layer, stops, 1, 100, [0, NODATA])


def build_seasonality(layer):
    colors = _ramp(["#d8eef9", "#7fc1e8", "#1f77b4", "#08306b"], 12)
    classes = [
        (
            months,
            colors[months - 1],
            "12 months (permanent)" if months == 12 else f"{months} mo.",
        )
        for months in range(1, 13)
    ]
    return paletted(layer, classes, [0, NODATA])


def build_change(layer):
    stops = [
        (0, "#67000d", "−100 % (сильно убыло)"),
        (50, "#d94841", "−50 %"),
        (100, "#ffffff", "0 (без изменений)"),
        (150, "#6ba3d6", "+50 %"),
        (200, "#08306b", "+100 % (сильно прибыло)"),
    ]
    # 0 = «воды не было ни в одну эпоху», 100 = «без изменений» — не рисуем.
    return pseudocolor(layer, stops, 0, 200, [100, NODATA])


def build_transitions(layer):
    classes = [
        (code, item.color, item.name_en)
        for code, item in sorted(TRANSITIONS.items())
        if code != 0
    ]
    return paletted(layer, classes, [0, NODATA])


def build_extent(layer):
    return paletted(layer, [(1, "#2f7fc1", "Water detected at least once")], [0, NODATA])


BUILDERS = {
    "occurrence": build_occurrence,
    "change": build_change,
    "seasonality": build_seasonality,
    "recurrence": build_recurrence,
    "transitions": build_transitions,
    "extent": build_extent,
}


def _make_temp_raster() -> str:
    from osgeo import gdal, osr

    TEMP_RASTER.parent.mkdir(parents=True, exist_ok=True)
    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(str(TEMP_RASTER), 256, 1, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform([0.0, 0.1, 0.0, 1.0, 0.0, -0.1])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    dataset.GetRasterBand(1).Fill(0)
    dataset.FlushCache()
    del dataset
    return str(TEMP_RASTER)


def main() -> int:
    app = QgsApplication([], False)
    app.initQgis()
    try:
        STYLE_DIR.mkdir(parents=True, exist_ok=True)
        raster_path = _make_temp_raster()
        layer = QgsRasterLayer(raster_path, "style_source")
        if not layer.isValid():
            raise SystemExit("Не удалось создать служебный растр для стилей")

        for key, builder in BUILDERS.items():
            layer.setRenderer(builder(layer))
            target = STYLE_DIR / f"{key}.qml"
            ok, message = layer.saveNamedStyle(str(target))
            if not ok:
                raise SystemExit(f"{key}: {message}")
            print(f"{key}: {target.name} ({target.stat().st_size} байт)")
        layer = None
    finally:
        app.exitQgis()
        try:
            TEMP_RASTER.unlink(missing_ok=True)
        except OSError:
            print("служебный растр занят, удалим позже:", TEMP_RASTER)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())