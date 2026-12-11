"""Панель плагина.

Заготовка: интерфейс выбора AOI, слоёв и запуска задач наполняется на шаге 7
(см. ``AGENTS.md`` §4.3). Пока панель показывает состояние и версию данных,
чтобы плагин был виден и проверяем сразу после установки.
"""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDockWidget, QLabel, QVBoxLayout, QWidget

from ..core.constants import DEFAULT_VERSION, LAYERS


class GswDockWidget(QDockWidget):
    """Боковая панель «GSW Tools»."""

    def __init__(self, iface, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.iface = iface
        self.setObjectName("gswToolsDock")
        self.setWindowTitle(self.tr("GSW Tools"))
        self.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )

        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)

        title = QLabel(self.tr("JRC Global Surface Water"), content)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)

        layout.addWidget(QLabel(self.tr("Данные: {version}").format(version=DEFAULT_VERSION.label), content))

        layers = ", ".join(layer.name_ru for layer in LAYERS.values())
        layers_label = QLabel(self.tr("Слои: {layers}").format(layers=layers), content)
        layers_label.setWordWrap(True)
        layout.addWidget(layers_label)

        hint = QLabel(
            self.tr(
                "Выбор области интереса, загрузка с обрезкой и расчёт площадей "
                "появятся в следующих версиях. Сейчас доступен только каркас плагина."
            ),
            content,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)

        self.setWidget(content)