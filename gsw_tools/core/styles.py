"""Стили слоёв GSW.

Здесь — подключение готовых ``.qml`` из ``resources/styles``. Сами палитры
и файлы стилей добавляются на шаге 5 плана; пока функция просто сообщает,
что стиля нет, и слой показывается со встроенной палитрой GeoTIFF.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .constants import LAYERS

STYLE_DIR = Path(__file__).resolve().parents[1] / "resources" / "styles"


def style_path(layer_key: str) -> Optional[Path]:
    """Путь к ``.qml`` слоя или ``None``, если стиля ещё нет."""
    if layer_key not in LAYERS:
        raise ValueError(f"Неизвестный слой: {layer_key!r}")
    path = STYLE_DIR / f"{layer_key}.qml"
    return path if path.exists() else None


def apply_to_layer(raster_layer, layer_key: str) -> bool:
    """Применяет стиль к растровому слою QGIS. ``True`` — стиль применён."""
    path = style_path(layer_key)
    if path is None:
        return False
    ok, _message = raster_layer.loadNamedStyle(str(path))
    return bool(ok)