"""Тесты сопоставления AOI и тайлов JRC GSW (не требуют QGIS/GDAL)."""

from __future__ import annotations

import math

import pytest

from gsw_tools.core.constants import V1_4_2021, V1_5_2024
from gsw_tools.core.tiles import (
    Tile,
    format_lat,
    format_lon,
    is_known_tile,
    known_tiles,
    normalize_lon_interval,
    parse_name,
    tile_filename,
    tile_url,
    tiles_for_bbox,
    wrap_longitude,
)


class TestTileNames:
    @pytest.mark.parametrize(
        ("tile", "expected"),
        [
            (Tile(40, 50), "40E_50N"),
            (Tile(0, 0), "0E_0N"),
            (Tile(-180, 10), "180W_10N"),
            (Tile(-10, -40), "10W_40S"),
            (Tile(170, -50), "170E_50S"),
        ],
    )
    def test_name(self, tile: Tile, expected: str) -> None:
        assert tile.name == expected

    @pytest.mark.parametrize("name", ["40E_50N", "0E_0N", "180W_10N", "10W_40S", "170E_50S"])
    def test_roundtrip(self, name: str) -> None:
        assert parse_name(name).name == name

    def test_parse_known_value(self) -> None:
        assert parse_name("40E_50N") == Tile(40, 50)
        assert parse_name(" 40E_50N ") == Tile(40, 50)

    @pytest.mark.parametrize("name", ["40_50N", "40E_50", "40e_50n", "abc", "", "40E50N"])
    def test_parse_invalid(self, name: str) -> None:
        with pytest.raises(ValueError):
            parse_name(name)

    def test_format_helpers(self) -> None:
        assert format_lon(0) == "0E"
        assert format_lon(-180) == "180W"
        assert format_lat(0) == "0N"
        assert format_lat(-40) == "40S"


class TestTileGeometry:
    def test_bounds(self) -> None:
        assert Tile(40, 50).bounds == (40.0, 40.0, 50.0, 50.0)
        assert Tile(-180, -50).bounds == (-180.0, -60.0, -170.0, -50.0)

    def test_rejects_non_multiple(self) -> None:
        with pytest.raises(ValueError):
            Tile(45, 50)

    def test_rejects_out_of_range(self) -> None:
        with pytest.raises(ValueError):
            Tile(180, 10)
        with pytest.raises(ValueError):
            Tile(0, 100)
        with pytest.raises(ValueError):
            Tile(0, -90)

    def test_rejects_non_int(self) -> None:
        with pytest.raises(TypeError):
            Tile(40.0, 50)  # type: ignore[arg-type]


class TestWrapLongitude:
    @pytest.mark.parametrize(
        ("lon", "expected"),
        [(0, 0.0), (180, -180.0), (-180, -180.0), (190, -170.0), (-190, 170.0), (540, -180.0)],
    )
    def test_wrap(self, lon: float, expected: float) -> None:
        result = wrap_longitude(lon)
        assert math.isclose(result, expected, abs_tol=1e-9)

    def test_rejects_nan(self) -> None:
        with pytest.raises(ValueError):
            wrap_longitude(float("nan"))


class TestNormalizeLonInterval:
    def test_plain(self) -> None:
        assert normalize_lon_interval(-10.0, 10.0) == [(-10.0, 10.0)]

    def test_antimeridian_west_gt_east(self) -> None:
        assert normalize_lon_interval(170.0, -170.0) == [(170.0, 180.0), (-180.0, -170.0)]

    def test_antimeridian_east_gt_180(self) -> None:
        assert normalize_lon_interval(170.0, 190.0) == [(170.0, 180.0), (-180.0, -170.0)]

    def test_whole_world(self) -> None:
        assert normalize_lon_interval(-180.0, 180.0) == [(-180.0, 180.0)]
        assert normalize_lon_interval(-540.0, 540.0) == [(-180.0, 180.0)]

    def test_longitudes_outside_range(self) -> None:
        assert normalize_lon_interval(-200.0, -150.0) == [(160.0, 180.0), (-180.0, -150.0)]

    def test_degenerate(self) -> None:
        with pytest.raises(ValueError):
            normalize_lon_interval(10.0, 10.0)


class TestTilesForBbox:
    def test_single_tile_inside(self) -> None:
        assert tiles_for_bbox(10.5, 10.5, 11.5, 11.5) == [Tile(10, 20)]

    def test_exact_tile_bounds_give_one_tile(self) -> None:
        assert tiles_for_bbox(10.0, 10.0, 20.0, 20.0) == [Tile(10, 20)]

    def test_crosses_tile_borders(self) -> None:
        tiles = tiles_for_bbox(9.0, 9.0, 11.0, 11.0)
        assert tiles == [Tile(0, 10), Tile(0, 20), Tile(10, 10), Tile(10, 20)]

    def test_zero_coordinate(self) -> None:
        tiles = tiles_for_bbox(-5.0, -5.0, 5.0, 5.0)
        names = [tile.name for tile in tiles]
        assert names == ["10W_0N", "10W_10N", "0E_0N", "0E_10N"]

    def test_southern_and_western_hemispheres(self) -> None:
        assert tiles_for_bbox(-170.0, -40.0, -160.0, -30.0) == [Tile(-170, -30)]

    def test_antimeridian_crossing(self) -> None:
        tiles = tiles_for_bbox(170.0, 0.0, -170.0, 10.0)
        assert [tile.name for tile in tiles] == ["180W_10N", "170E_10N"]

    def test_antimeridian_crossing_east_gt_180(self) -> None:
        assert tiles_for_bbox(170.0, 0.0, 190.0, 10.0) == tiles_for_bbox(170.0, 0.0, -170.0, 10.0)

    def test_whole_world_matches_inventory(self) -> None:
        tiles = tiles_for_bbox(-180.0, -90.0, 180.0, 90.0)
        assert len(tiles) == 504
        assert len(set(tiles)) == 504
        assert tiles == sorted(known_tiles(V1_5_2024))

    def test_north_of_coverage_is_clipped(self) -> None:
        tiles = tiles_for_bbox(10.0, 79.0, 20.0, 89.0)
        assert [tile.name for tile in tiles] == ["10E_80N"]

    def test_three_longitude_tiles(self) -> None:
        tiles = tiles_for_bbox(0.0, 0.0, 25.0, 5.0)
        assert [tile.name for tile in tiles] == ["0E_10N", "10E_10N", "20E_10N"]

    def test_outside_coverage_raises(self) -> None:
        with pytest.raises(ValueError):
            tiles_for_bbox(-180.0, -89.0, -170.0, -85.0)

    def test_inverted_latitude_raises(self) -> None:
        with pytest.raises(ValueError):
            tiles_for_bbox(0.0, 20.0, 10.0, 10.0)

    def test_non_finite_raises(self) -> None:
        with pytest.raises(ValueError):
            tiles_for_bbox(0.0, 0.0, float("inf"), 10.0)


class TestInventory:
    def test_v15_inventory_size(self) -> None:
        assert len(known_tiles(V1_5_2024)) == 504

    def test_v15_inventory_latitudes(self) -> None:
        lats = {tile.lat_ul for tile in known_tiles(V1_5_2024)}
        assert min(lats) == -50
        assert max(lats) == 80
        assert len(lats) == 14

    def test_antarctica_absent(self) -> None:
        assert not is_known_tile(Tile(0, -60), V1_5_2024)
        assert is_known_tile(Tile(0, -50), V1_5_2024)

    def test_unverified_version_has_no_inventory(self) -> None:
        assert known_tiles(V1_4_2021) == frozenset()
        assert is_known_tile(Tile(40, 50), V1_4_2021)


class TestUrls:
    def test_v15_url(self) -> None:
        assert tile_url(Tile(40, 50), "occurrence") == (
            "https://s3.waw4-1.cloudferro.com/swift/v1/global-surface-water"
            "/download2024/Aggregated/VER1-5/occurrence/occurrence_40E_50N_v1_5_2024.tif"
        )

    def test_v14_url(self) -> None:
        assert tile_url(Tile(40, 50), "transitions", V1_4_2021) == (
            "https://storage.googleapis.com/global-surface-water/downloads2021"
            "/transitions/transitions_40E_50Nv1_4_2021.tif"
        )

    def test_negative_longitude_filename(self) -> None:
        assert tile_filename(Tile(-180, 10), "extent") == "extent_180W_10N_v1_5_2024.tif"

    def test_unknown_layer(self) -> None:
        with pytest.raises(ValueError):
            tile_url(Tile(40, 50), "monthlyhistory")