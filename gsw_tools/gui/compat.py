"""Совместимость Qt5 и Qt6 (QGIS 3.28 → 4.0).

В PyQt5 перечисления лежат прямо в ``Qt`` (``Qt.AlignLeft``), в PyQt6 — внутри
подобъектов (``Qt.AlignmentFlag.AlignLeft``). Здесь собраны все места, где
различаются Qt5/Qt6, а также типы полей ``QgsField``.
"""

from __future__ import annotations

from qgis.core import Qgis, QgsField, QgsMapLayer, QgsProcessingParameterFile, QgsWkbTypes
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMessageBox

try:  # QMetaType появился в PyQt5.15 и обязателен в PyQt6
    from qgis.PyQt.QtCore import QMetaType
except ImportError:  # pragma: no cover - старые сборки
    QMetaType = None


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
ALIGN_VCENTER = qt_enum("AlignmentFlag", "AlignVCenter")
ORIENTATION_HORIZONTAL = qt_enum("Orientation", "Horizontal")
SCROLLBAR_AS_NEEDED = qt_enum("ScrollBarPolicy", "ScrollBarAsNeeded")

#: Кнопки QMessageBox без обращения к перечислению (Qt5 и Qt6).
_MESSAGE_BUTTONS = getattr(QMessageBox, "StandardButton", QMessageBox)
MSG_YES = _MESSAGE_BUTTONS.Yes
MSG_NO = _MESSAGE_BUTTONS.No

#: Тип слоя и геометрии (Qgis.LayerType в новых версиях).
VECTOR_LAYER = (
    Qgis.LayerType.Vector if hasattr(Qgis, "LayerType") else QgsMapLayer.VectorLayer
)
POLYGON_GEOMETRY = (
    Qgis.GeometryType.Polygon
    if hasattr(Qgis, "GeometryType")
    else QgsWkbTypes.PolygonGeometry
)
FILE_PARAM_FOLDER = (
    QgsProcessingParameterFile.Behavior.Folder
    if hasattr(QgsProcessingParameterFile, "Behavior")
    else QgsProcessingParameterFile.Folder
)


def _supports_meta_types() -> bool:
    """Умеет ли ``QgsField`` принимать ``QMetaType`` вместо ``QVariant``."""
    if QMetaType is None:
        return False
    try:
        QgsField("probe", QMetaType.Type.Double)
        QgsField("probe", QMetaType.Type.QString)
    except Exception:  # pragma: no cover - зависит от версии QGIS
        return False
    return True


if _supports_meta_types():
    FIELD_STRING = QMetaType.Type.QString
    FIELD_DOUBLE = QMetaType.Type.Double
else:  # pragma: no cover - старые QGIS
    from qgis.PyQt.QtCore import QVariant

    FIELD_STRING = QVariant.String
    FIELD_DOUBLE = QVariant.Double