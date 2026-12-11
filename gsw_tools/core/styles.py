"""Стили слоёв GSW.

Готовые ``.qml`` лежат в ``resources/styles`` и генерируются скриптом
``scripts/build_styles.py`` (палитры — в нём, подписи классов — из
``core.constants``). Здесь только подключение стиля к растровому слою.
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
    """Применяет стиль к растровому слою QGIS. ``True`` — стиль применён.

    ``QgsMapLayer.loadNamedStyle`` возвращает пару ``(сообщение, успех)``
    (в старых версиях — просто ``bool``), поэтому проверяем оба варианта.
    """
    path = style_path(layer_key)
    if path is None:
        return False
    result = raster_layer.loadNamedStyle(str(path))
    if isinstance(result, tuple):
        return bool(result[-1])
    return bool(result)