"""Плагин QGIS «GSW Tools»: загрузка и анализ JRC Global Surface Water."""


def classFactory(iface):  # noqa: N802 - имя требуется QGIS
    """Точка входа плагина QGIS."""
    from .plugin import GswPlugin

    return GswPlugin(iface)