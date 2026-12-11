"""Провайдер Processing: группа «GSW Tools» в панели инструментов обработки."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from qgis.core import Qgis, QgsMessageLog, QgsProcessingProvider
from qgis.PyQt.QtGui import QIcon

RESOURCES_DIR = Path(__file__).resolve().parents[1] / "resources"

#: (модуль, класс алгоритма) в порядке появления в панели.
_ALGORITHMS = (
    ("alg_download_clip", "DownloadClipAlgorithm"),
    ("alg_water_stats", "WaterStatsAlgorithm"),
)


class GswProcessingProvider(QgsProcessingProvider):
    """Провайдер алгоритмов плагина."""

    def id(self) -> str:  # noqa: A003 - имя требуется QGIS
        return "gswtools"

    def name(self) -> str:
        return "GSW Tools"

    def longName(self) -> str:  # noqa: N802 - имя требуется QGIS
        return "GSW Tools — JRC Global Surface Water"

    def icon(self) -> QIcon:  # noqa: A003 - имя требуется QGIS
        return QIcon(str(RESOURCES_DIR / "icon.svg"))

    def loadAlgorithms(self) -> None:  # noqa: N802 - имя требуется QGIS
        """Регистрирует реализованные алгоритмы.

        Модули, которых ещё нет (шаги 4 и 6 плана), молча пропускаются, чтобы
        нерабочие пункты не появлялись в панели обработки.
        """
        for module_name, class_name in _ALGORITHMS:
            try:
                module = import_module(f"{__package__}.{module_name}")
            except ImportError as exc:
                QgsMessageLog.logMessage(
                    f"Failed to load algorithm module {module_name}: {exc}",
                    "GSW Tools",
                    Qgis.Warning,
                )
                continue
            self.addAlgorithm(getattr(module, class_name)())