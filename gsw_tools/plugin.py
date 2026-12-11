"""Регистрация плагина в QGIS: пункт меню, панель и провайдер Processing."""

from __future__ import annotations

from pathlib import Path

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QCoreApplication, QLocale, QTranslator
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .gui.compat import DOCK_RIGHT_AREA
from .gui.dock import GswDockWidget
from .processing.provider import GswProcessingProvider

PLUGIN_DIR = Path(__file__).resolve().parent


class GswPlugin:
    """Жизненный цикл плагина: initGui()/unload()."""

    def __init__(self, iface) -> None:
        self.iface = iface
        self.provider: GswProcessingProvider | None = None
        self.dock: GswDockWidget | None = None
        self.action: QAction | None = None
        self._translator: QTranslator | None = None

    def initGui(self) -> None:  # noqa: N802 - имя требуется QGIS
        self._install_translator()

        icon = QIcon(str(PLUGIN_DIR / "resources" / "icon.svg"))
        self.action = QAction(icon, self.tr("GSW Tools panel"), self.iface.mainWindow())
        self.action.setObjectName("gswToolsAction")
        self.action.triggered.connect(self.show_dock)
        self.iface.addPluginToMenu("&GSW Tools", self.action)
        self.iface.addToolBarIcon(self.action)

        self.initProcessing()

        self.dock = GswDockWidget(self.iface, self.iface.mainWindow())
        self.iface.addDockWidget(DOCK_RIGHT_AREA, self.dock)

    def initProcessing(self) -> None:  # noqa: N802 - имя требуется QGIS
        """Регистрирует алгоритмы Processing.

        QGIS вызывает этот метод и без GUI (например, ``qgis_process``), поэтому
        провайдер регистрируется здесь, а не в ``initGui``.
        """
        if self.provider is None:
            self.provider = GswProcessingProvider()
            QgsApplication.processingRegistry().addProvider(self.provider)

    def unload(self) -> None:
        if self.action is not None:
            self.iface.removePluginMenu("&GSW Tools", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

        if self.dock is not None:
            self.dock.cleanup()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None

        self._remove_translator()

    def show_dock(self) -> None:
        if self.dock is not None:
            self.dock.show()
            self.dock.raise_()

    def tr(self, message: str) -> str:
        return QCoreApplication.translate("GswPlugin", message)

    def _install_translator(self) -> None:
        """Подхватывает перевод из i18n, если он собран (``.qm``)."""
        locale = QLocale().name()
        candidates = [locale, locale.split("_")[0]]
        for name in candidates:
            qm = PLUGIN_DIR / "i18n" / f"gsw_tools_{name}.qm"
            if not qm.exists():
                continue
            translator = QTranslator()
            if translator.load(str(qm)):
                QCoreApplication.installTranslator(translator)
                self._translator = translator
                return

    def _remove_translator(self) -> None:
        if self._translator is not None:
            QCoreApplication.removeTranslator(self._translator)
            self._translator = None
