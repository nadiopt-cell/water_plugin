# GSW Tools for QGIS

QGIS plugin for the **JRC Global Surface Water (V1.5, 1984–2024)** dataset: download tiles for
an area of interest, mosaic and clip them, and compute water areas per polygon with latitude-correct
pixel areas.

![QGIS](https://img.shields.io/badge/QGIS-3.28%2B-green)
![License](https://img.shields.io/badge/license-GPL--2.0--or--later-blue)
![Data](https://img.shields.io/badge/data-EC%20JRC%2FGoogle-0b3d78)

## Features

**Download & clip**
- Area of interest: current map extent, selected features of a layer, or a drawn rectangle.
- Any of the six layers: `occurrence`, `change`, `seasonality`, `recurrence`, `transitions`, `extent`.
- Two modes: download tiles into a resumable cache (`.part` files, HTTP Range, retries) or stream
  them over the network with `/vsicurl/` without a full download.
- Mosaic and clip by the AOI outline (cutline) or bbox; the native 0.00025° pixel grid is kept
  (no resampling), NoData is set to 255.
- Each result is loaded with a ready `.qml` style (JRC-like palettes, Russian data labels are not
  required — legends are in English).
- Tiles without data (ocean, Antarctica) are skipped silently.

**Water statistics**
- Per polygon: permanent, seasonal, ephemeral, new and lost water, seasonal → permanent and the
  reverse, maximum water extent, total zone area and water share.
- Pixel area is computed exactly on the WGS84 ellipsoid, so a pixel at 60° is almost half the
  equatorial one — no "30 m × 30 m" approximation.
- Results as a table, a bar chart, a vector layer with attributes, and CSV/PNG export.

**Panel and Processing**
- Dock panel with background `QgsTask` jobs, progress and cancel in the message bar, volume
  estimate before download, and a confirmation for large AOIs.
- The same operations are available as Processing algorithms, so they work in the toolbox,
  models and `qgis_process`.

## Requirements

- QGIS **3.28 or newer** (Qt5 and Qt6 builds).
- Nothing else: GDAL, NumPy and Qt come with QGIS. No `pip install` is needed.
- Internet access to the JRC storage for downloading tiles.

## Installation

1. Download `gsw_tools.zip` from the [releases page](https://github.com/nadiopt-cell/water_plugin/releases)
   (or build it with `python scripts/package_plugin.py`).
2. In QGIS: **Plugins → Manage and Install Plugins → Install from ZIP** → choose the archive.
3. The plugin appears in the **Plugins** menu, on the toolbar and in the **Processing Toolbox**
   (group *GSW Tools*).

Manual install: unpack so that `<QGIS profile>/python/plugins/gsw_tools/` exists, then restart QGIS.

## Quick start

1. Open **Plugins → GSW Tools → GSW Tools panel**.
2. Pick an area of interest, e.g. *Current map extent*.
3. Tick the layers you need (default: `occurrence` and `transitions`).
4. Check the estimate — number of tiles and approximate download size.
5. **Download and clip** — rasters are added to the project with styles.
6. **Compute areas** — a table, a chart and a vector layer appear; export CSV or PNG if needed.

Output files are named `gsw_<layer>_<aoi>.tif`; statistics attributes are `feature_id`,
`total_km2`, `water_km2`, `water_pct`, `perm_km2`, `seas_km2`, `ephem_km2`, `new_km2`, `lost_km2`,
`s2p_km2`, `p2s_km2`, `maxext_km2` (names stay within the 10-character Shapefile limit).

## Processing algorithms

| Algorithm | ID | Key parameters |
|---|---|---|
| Download and clip GSW | `gswtools:downloadclip` | AOI layer or extent, layers, dataset version, cache/`vsicurl` mode, cutline, cache and output folders, "add to project", "allow a large AOI" |
| Water statistics by polygons | `gswtools:waterstats` | polygon layer, optional ID field, `extent` layer switch, version, mode, cache folder, output vector layer, optional CSV |

Example from the command line:

```bash
qgis_process run gswtools:waterstats -- \
  POLYGONS=/data/aoi.gpkg WITH_EXTENT=false CACHE_DIR=/data/gsw_cache \
  OUTPUT=/data/stats.gpkg
```

## Statistics method

The `transitions` layer is categorical (0–10). Groups are defined as follows
(full rationale in `docs/decisions.md`, D-007):

| Attribute | Classes | Meaning |
|---|---|---|
| `perm_km2` | 1, 2, 7 | water permanent **at the end** of the period |
| `seas_km2` | 4, 5, 8 | water seasonal **at the end** of the period |
| `ephem_km2` | 9, 10 | ephemeral water |
| `new_km2` | 2, 5 | water appeared |
| `lost_km2` | 3, 6 | water disappeared |
| `s2p_km2` | 7 | seasonal → permanent |
| `p2s_km2` | 8 | permanent → seasonal |

`perm_km2` and `seas_km2` describe the end state, so they overlap with `new_km2` and `lost_km2`.
`water_km2` is the union of classes 1–10; `water_pct` is relative to the zone area.

Pixel area:

```
A(lat) = (Δλ / 360) · 2π a²(1−e²) · [F(φ₂) − F(φ₁)]
F(φ)  = sinφ / (2(1−e² sin²φ)) + ln((1+e sinφ)/(1−e sinφ)) / (4e)
```

with WGS84 `a`, `e`. Total ellipsoid area checks out at 510 065 622 km², and a pixel at the equator
is about 774 m².

## Data source

- Current version: **V1.5, 1984–2024**, hosted on OpenStack Swift:
  `https://s3.waw4-1.cloudferro.com/swift/v1/global-surface-water/download2024/Aggregated/VER1-5/`
- Legacy V1.4 (1984–2021) is still selectable in the plugin; it lives on Google Cloud Storage.
- Tiles are 10°×10°, 40 000 × 40 000 pixels, EPSG:4326, Byte, with overviews. The 2024 inventory
  has 504 tiles (lon −180…170, lat −50…80 step 10).
- `seasonality` in V1.5 covers 2022–2024 only; merge with V1.4 for the full history.

Details and measurements: `docs/data_notes.md`.

## Poster

![Toktogul Reservoir, surface water dynamics 1984-2024](docs/poster/toktogul_water_dynamics.png)

A print-ready poster (3200 × 2100 px) built from the plugin's own output: JRC GSW transitions for the
**Toktogul Reservoir** (Naryn River, Kyrgyzstan). A quarter of its maximum water area — 75 km² of
301 km² — is a drawdown zone (`Permanent to seasonal` plus `Lost seasonal`), which is what the yellow
and pink ring around the reservoir shows.

## Limitations

- A 10° tile is heavy: a large AOI with several layers can mean hundreds of megabytes. The plugin
  asks for confirmation above 4 tiles.
- No data south of 60°S (Antarctica) and for many ocean tiles.
- GeoTIFF files have no embedded `GDAL_NODATA`; the plugin sets 255 explicitly and treats it as
  NoData.
- The UI is English; a Russian translation is prepared as `i18n/gsw_tools_ru.ts` and needs
  `lrelease` to be compiled into `.qm`.

## Development

```bash
pytest gsw_tools/tests                            # plain Python (GDAL/QGIS parts skipped)
python-qgis-ltr.bat -m pytest gsw_tools/tests     # full suite inside QGIS Python (141 tests)
python-qgis-ltr.bat scripts/build_styles.py       # regenerate resources/styles/*.qml
python scripts/build_i18n.py                      # update translations
python scripts/package_plugin.py                  # build dist/gsw_tools.zip
python scripts/bundle_code.py                     # one file with the whole source for review
```

Layout:

```
gsw_tools/
  core/        tiles, download, mosaic, stats, pipeline, constants (no GUI)
  processing/  Processing algorithms and provider
  gui/         dock panel, background tasks, chart, Qt5/Qt6 helpers
  resources/   icon and .qml styles
  tests/       pytest suite
docs/          data notes and design decisions
scripts/       style generator, i18n and packaging helpers
```

The panel never touches QGIS layers from a background thread: it extracts WKT/bboxes on the main
thread and runs only GDAL/NumPy work in `QgsTask` (see D-009).

## Validation

On the Kama Reservoir (24 OSM riverbank polygons, one tile `50E_60N`), polygon areas computed by
the plugin differ from the independent OSM `area_km2` attribute by **0.95 % on average**
(median 0.97 %, max 1.26 %). Totals: 938.89 km² zone area, 929.23 km² water (98.96 %).

## Data attribution and license

Data: Pekel, J.-F., Cottam, A., Gorelick, N., Belward, A.S. (2016).
*High-resolution mapping of global surface water and its long-term changes.* Nature 540, 418–422.
<https://doi.org/10.1038/nature20584>

Source: **EC JRC / Google**. The data are produced under the Copernicus Programme and are free of
charge; publications must include the attribution *"Source: EC JRC/Google"*.

Code: **GNU GPL v2 or later** (see `LICENSE`), as required for plugins published in the QGIS
plugin repository.

---

## По-русски

Плагин QGIS 3.28+ для данных **JRC Global Surface Water V1.5 (1984–2024)**: скачивание тайлов по
области интереса (экстент карты, выбранные объекты, нарисованный прямоугольник), кэш с докачкой
или чтение по `/vsicurl/`, мозаика с обрезкой по контуру, готовые стили.

Отдельно — статистика по полигонам: постоянная, сезонная, эпизодическая, новая и потерянная вода,
переходы «сезонная ↔ постоянная», максимальная площадь воды (слой `extent`). Площадь пикселя
считается точно на эллипсоиде WGS84 с поправкой на широту.

**Установка:** `gsw_tools.zip` → *Модули → Управление модулями → Установить из ZIP*.

**Панель:** *Модули → GSW Tools → Панель GSW Tools*; те же операции есть в «Инструментах
обработки» (`gswtools:downloadclip`, `gswtools:waterstats`).

**Проверка:** на Камском водохранилище (24 полигона OSM) площади совпали с независимым атрибутом
`area_km2` в среднем на 0.95 %.

**Плакат:** тот же пример на русском —

![Динамика Токтогульского водохранилища, 1984–2024](docs/poster/toktogul_water_dynamics_ru.png)

Четверть максимальной площади (75 из 301 км²) — зона сработки: жёлтая и розовая кайма вокруг чаши.

Подробности — в `docs/data_notes.md` (данные) и `docs/decisions.md` (принятые решения).

Данные: EC JRC / Google, Pekel et al. (2016), Nature 540, 418–422.
Лицензия кода: GPL-2.0-or-later.