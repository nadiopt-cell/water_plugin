# Проект переводов GSW Tools.
# Исходные строки в коде — английские, перевод на русский:
#   lupdate gsw_tools.pro   # обновить .ts
#   lrelease gsw_tools.pro  # собрать .qm рядом с .ts
# Готовый .qm кладём в gsw_tools/i18n/gsw_tools_ru.qm — плагин подхватит его
# при русской локали QGIS (см. plugin.py).

SOURCES = \
    ../gsw_tools/plugin.py \
    ../gsw_tools/gui/dock.py \
    ../gsw_tools/gui/chart.py \
    ../gsw_tools/gui/tasks.py \
    ../gsw_tools/processing/alg_download_clip.py \
    ../gsw_tools/processing/alg_water_stats.py \
    ../gsw_tools/processing/provider.py

TRANSLATIONS = gsw_tools_ru.ts

CODECFORTR = UTF-8