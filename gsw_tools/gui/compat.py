"""Совместимость Qt5 и Qt6.

В PyQt5 перечисления лежат прямо в ``Qt`` (``Qt.AlignLeft``), в PyQt6 — внутри
подобъектов (``Qt.AlignmentFlag.AlignLeft``). Хелпер выбирает то, что доступно,
чтобы один код работал в QGIS 3.28 (Qt5) и 3.44 (Qt6).
"""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt


def qt_enum(scope: str, name: str):
    """Возвращает ``Qt.<scope>.<name>`` или ``Qt.<name>`` для Qt5."""
    holder = getattr(Qt, scope, None)
    if holder is not None and hasattr(holder, name):
        return getattr(holder, name)
    return getattr(Qt, name)


DOCK_LEFT_AREA = qt_enum("DockWidgetArea", "LeftDockWidgetArea")
DOCK_RIGHT_AREA = qt_enum("DockWidgetArea", "RightDockWidgetArea")
ALIGN_RIGHT = qt_enum("AlignmentFlag", "AlignRight")
ALIGN_BOTTOM = qt_enum("AlignmentFlag", "AlignBottom")
ALIGN_CENTER = qt_enum("AlignmentFlag", "AlignCenter")
ORIENTATION_HORIZONTAL = qt_enum("Orientation", "Horizontal")
SCROLLBAR_AS_NEEDED = qt_enum("ScrollBarPolicy", "ScrollBarAsNeeded")