# GSW Tools для QGIS

Плагин QGIS 3.28+ для работы с глобальными данными о поверхностных водах
**JRC Global Surface Water V1.5 (1984–2024)**: скачивание тайлов по области интереса,
обрезка и мозаика, а также расчёт площадей постоянной, сезонной, новой и потерянной воды.

Данные: EC JRC / Google, Pekel J.-F. et al. (2016), *Nature* 540, 418–422.
Данные распространяются бесплатно по Copernicus Regulation; при публикации указывайте
«Source: EC JRC/Google».

## Возможности

**Скачать и обрезать**
- AOI: текущий экстент карты, выбранные объекты слоя или нарисованный прямоугольник.
- Любой из шести слоёв: `occurrence`, `change`, `seasonality`, `recurrence`, `transitions`, `extent`.
- Два режима: скачать тайлы в кэш (с докачкой и проверкой размера) или читать по сети
  через `/vsicurl/` без полной загрузки.
- Мозаика и обрезка по контуру AOI, пиксельная сетка 0.00025° сохраняется без интерполяции.
- Готовый `.qml`-стиль для каждого слоя, слой добавляется в проект.

**Статистика воды**
- Площади по каждому полигону: постоянная, сезонная, эпизодическая, новая, потерянная,
  сезонная → постоянная, постоянная → сезонная, максимальная площадь воды (слой `extent`).
- Площадь пикселя считается точно на эллипсоиде WGS84 с поправкой на широту
  (на 60° пиксель почти вдвое меньше, чем на экваторе).
- Таблица, диаграмма, экспорт CSV и PNG, векторный слой с атрибутами в проекте.

## Установка

Через интерфейс QGIS: **Модули → Управление модулями → Установить из ZIP** и выбрать
`gsw_tools.zip`. Плагин появится в меню **Модули**, на панели инструментов и в
**Инструментах обработки** (группа «GSW Tools»).

Вручную: распаковать архив так, чтобы получился каталог
`<профиль QGIS>/python/plugins/gsw_tools/`, и перезапустить QGIS.

Требования: QGIS 3.28+ (Qt5 и Qt6), Python 3.9+, GDAL из состава QGIS. Ничего дополнительно
устанавливать не нужно.

## Быстрый старт

1. Открыть панель: **Модули → GSW Tools → Панель GSW Tools**.
2. Выбрать AOI (например, «Текущий экстент карты»).
3. Отметить слои (по умолчанию `occurrence` и `transitions`).
4. Посмотреть оценку: число тайлов и примерный объём.
5. «Скачать и обрезать» — слои добавятся в проект со стилем.
6. «Посчитать площади» — появится таблица, диаграмма и векторный слой; при необходимости
   экспортировать CSV или PNG.

Те же операции доступны как алгоритмы Processing: «Скачать и обрезать GSW» (`downloadclip`)
и «Статистика воды по полигонам» (`waterstats`).

## Ограничения и особенности

- Тайл JRC — 10°×10°, 40 000 × 40 000 пикселей. По умолчанию больше 4 тайлов требуют
  подтверждения: один слой на большой AOI может занять сотни мегабайт.
- Тайлов нет южнее 60° ю. ш. (Антарктика) — это «нет данных», а не ошибка.
- В V1.5 слой `seasonality` посчитан только за 2022–2024; для полной истории нужна склейка
  с V1.4 (плагин умеет читать V1.4 в режиме совместимости).
- `GDAL_NODATA` в исходных файлах не задан: плагин сам проставляет 255 при обрезке
  и трактует 255 как «нет данных».
- Кэш по умолчанию — `<профиль QGIS>/gsw_cache`; результаты — `<профиль QGIS>/gsw_output`.

## Методика статистики

«Постоянная» и «сезонная» — состояние **в конце** периода, поэтому они пересекаются
с «новой» и «потерянной» водой; полные определения — в `docs/decisions.md` (D-007).
Площадь зоны считается по маске полигона, доля воды — от площади зоны.

Проверка на Камском водохранилище (24 полигона OSM): расхождение площади с независимым
атрибутом `area_km2` составило в среднем 0.95 %.

## Разработка

```bash
python -m pytest gsw_tools/tests                     # без QGIS (GDAL-часть пропускается)
python-qgis-ltr.bat -m pytest gsw_tools/tests        # полный набор в QGIS-питоне
python-qgis-ltr.bat scripts/build_styles.py          # пересобрать .qml-стили
python scripts/package_plugin.py                     # собрать dist/gsw_tools.zip
```

Структура: `core/` — логика без GUI (тайлы, загрузка, мозаика, статистика), `processing/` —
алгоритмы Processing, `gui/` — панель и фоновые задачи, `resources/styles` — `.qml`,
`tests/` — тесты. Подробности о данных — `docs/data_notes.md`.

## Лицензия

Код — GNU GPL v2 или новее (как требуется для публикации в репозитории модулей QGIS).
Данные JRC GSW — Copernicus, свободное использование с указанием источника.

---

# GSW Tools for QGIS (English)

QGIS 3.28+ plugin for the JRC Global Surface Water V1.5 (1984–2024) dataset.

- **Download & clip**: pick an AOI (map extent, selected features or drawn rectangle), choose
  any of the six layers, download tiles into a resumable cache or stream them via `/vsicurl/`,
  mosaic, clip by the AOI outline and load the result with a ready `.qml` style.
- **Water statistics**: per-polygon areas of permanent, seasonal, ephemeral, new and lost water,
  seasonal↔permanent transitions and maximum water extent. Pixel area is computed exactly on the
  WGS84 ellipsoid with latitude correction. Results come as a table, a chart, a vector layer and
  CSV/PNG export.

Install: **Plugins → Manage and Install Plugins → Install from ZIP** and choose `gsw_tools.zip`.
Both operations are also available as Processing algorithms (`downloadclip`, `waterstats`).

Limitations: 10°×10° tiles of 40 000² pixels (a large AOI may be hundreds of MB), no data south
of 60°S, `seasonality` in V1.5 covers 2022–2024 only, V1.4 is available as a legacy option.

Attribution: Pekel J.-F., Cottam A., Gorelick N., Belward A.S. (2016), *Nature* 540, 418–422.
Source: EC JRC/Google. License: GPL-2.0-or-later.