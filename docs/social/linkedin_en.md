A quarter of the Toktogul Reservoir's maximum water area is not water — it's the annual drawdown zone.

That's what the JRC Global Surface Water dataset shows when you look at it properly. It maps surface water across the whole planet from Landsat, 1984–2024, at 30 m, in six ready-made layers: occurrence, change, seasonality, recurrence, transitions and maximum extent. Free, under the Copernicus programme, published by EC JRC / Google.

The catch is the format: 10° × 10° tiles, 40,000 × 40,000 pixels each, hundreds of megabytes per layer. Downloading, mosaicking, clipping by your own AOI without breaking the pixel grid, and then computing areas correctly is an evening of work — every time.

So I built **GSW Tools**, a free QGIS plugin (GPL-2.0-or-later, QGIS 3.28+, Qt5/Qt6):

- AOI from the map extent, selected features or a drawn rectangle;
- resumable tile cache (HTTP Range, `.part` files) or streaming via `/vsicurl/` with no full download;
- mosaic + clip by the AOI outline, native 0.00025° grid, ready QML styles;
- per-polygon areas of permanent, seasonal, ephemeral, new and lost water, seasonal↔permanent transitions and maximum extent — with pixel area computed exactly on the WGS84 ellipsoid (at 60° a pixel is almost half the equatorial one, so "30 m × 30 m" is off by up to 50%);
- a dock panel with background tasks, progress and cancel, table and chart, CSV/PNG export;
- the same operations as Processing algorithms, usable in models and from `qgis_process`.

**Example: Toktogul Reservoir, Naryn River, Kyrgyzstan.**
Maximum water area 301 km². 67% permanent, 15% seasonal, 14% lost. The yellow and pink ring around the basin is the drawdown zone: 75 km², a quarter of the maximum area, flooded and exposed every year.

For contrast, the Kama Reservoir is 98% permanent water with 0.3% lost — stable and, frankly, boring.

**Validation:** on 24 OSM polygons of the Kama Reservoir, areas computed by the plugin differ from the independent OSM `area_km2` attribute by 0.95% on average (max 1.26%).

Install: download `gsw_tools.zip` from the release and use *Plugins → Manage and Install Plugins → Install from ZIP*. Nothing else to install.

Code: https://github.com/nadiopt-cell/water_plugin
Release: https://github.com/nadiopt-cell/water_plugin/releases/tag/v0.1.0
Poster: https://github.com/nadiopt-cell/water_plugin/blob/main/docs/poster/toktogul_water_dynamics.png

Data: Pekel J.-F., Cottam A., Gorelick N., Belward A.S. (2016), Nature 540, 418–422. Source: EC JRC/Google.

#QGIS #RemoteSensing #GIS #Water #OpenData #Landsat #JRC #Hydrology