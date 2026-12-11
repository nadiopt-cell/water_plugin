"""Тесты зональной статистики: геодезические площади и группировка классов."""

from __future__ import annotations

import numpy as np
import pytest

from gsw_tools.core import stats
from gsw_tools.core.constants import PIXEL_SIZE_DEG


class TestEllipsoidAreas:
    def test_total_globe_area(self) -> None:
        assert stats.zone_area_m2(-90.0, 90.0) / 1e6 == pytest.approx(510065621.7, rel=1e-4)

    def test_equator_pixel_area(self) -> None:
        # 0.00025° по широте ≈ 27.8 м → ≈ 774 м²
        assert stats.pixel_area_km2(0.0) == pytest.approx(7.74e-4, rel=0.01)

    def test_area_halves_at_60_degrees(self) -> None:
        ratio = stats.pixel_area_km2(60.0) / stats.pixel_area_km2(0.0)
        # на эллипсоиде отношение чуть больше cos(60°), но близко к 0.5
        assert ratio == pytest.approx(0.5, rel=0.02)
        assert 1.0 / ratio == pytest.approx(2.0, rel=0.02)

    def test_rows_shrink_towards_pole(self) -> None:
        areas = stats.row_areas_km2(60.0, PIXEL_SIZE_DEG, 500)
        # строки идут с севера на юг: к экватору площадь пикселя растёт
        assert areas[0] < areas[-1]
        assert np.all(np.diff(areas) > 0)

    def test_symmetry(self) -> None:
        north = stats.pixel_area_km2(45.0)
        south = stats.pixel_area_km2(-45.0)
        assert north == pytest.approx(south, rel=1e-12)


class TestClassAreas:
    def test_simple_window(self) -> None:
        classes = np.array([[1, 4], [3, 255]], dtype=np.uint8)
        rows = np.array([1.0, 2.0])

        areas, zone, pixels = stats.class_areas(classes, rows)

        assert areas == {1: 1.0, 4: 1.0, 3: 2.0}
        assert zone == 6.0
        assert pixels == 4

    def test_mask_limits_zone(self) -> None:
        classes = np.array([[1, 1], [1, 1]], dtype=np.uint8)
        rows = np.array([1.0, 1.0])
        mask = np.array([[True, False], [False, False]])

        areas, zone, pixels = stats.class_areas(classes, rows, mask)

        assert areas == {1: 1.0}
        assert zone == 1.0
        assert pixels == 1

    def test_bad_shape(self) -> None:
        with pytest.raises(ValueError):
            stats.class_areas(np.zeros((2, 2)), np.zeros(3))

    def test_bad_mask_shape(self) -> None:
        with pytest.raises(ValueError):
            stats.class_areas(np.zeros((2, 2)), np.zeros(2), np.zeros((3, 3)))


class TestSummarize:
    def test_groups_and_water_percent(self) -> None:
        classes = np.array([[1, 2], [3, 255]], dtype=np.uint8)
        rows = np.array([10.0, 10.0])

        result = stats.summarize(classes, rows)

        assert result.zone_km2 == pytest.approx(40.0)
        assert result.water_km2 == pytest.approx(30.0)
        assert result.water_pct == pytest.approx(75.0)
        assert result.water_pixels == 3
        # perm — состояние в конце периода: классы 1 и 2
        assert result.groups["perm_km2"] == pytest.approx(20.0)
        assert result.groups["new_km2"] == pytest.approx(10.0)
        assert result.groups["lost_km2"] == pytest.approx(10.0)
        assert result.groups["seas_km2"] == pytest.approx(0.0)
        assert result.group_pct("perm_km2") == pytest.approx(50.0)

    def test_empty_zone(self) -> None:
        result = stats.summarize(np.full((2, 2), 255, dtype=np.uint8), np.ones(2))
        assert result.zone_km2 == pytest.approx(4.0)
        assert result.water_km2 == 0.0
        assert result.water_pct == 0.0

    def test_seasonal_classes(self) -> None:
        classes = np.array([[4, 5, 8, 7]], dtype=np.uint8)
        rows = np.array([1.0])

        result = stats.summarize(classes, rows)

        assert result.groups["seas_km2"] == pytest.approx(3.0)  # 4, 5, 8
        assert result.groups["s2p_km2"] == pytest.approx(1.0)  # 7
        assert result.groups["perm_km2"] == pytest.approx(1.0)  # 7 тоже постоянная


class TestExtentArea:
    def test_only_water_cells(self) -> None:
        values = np.array([[1, 0], [1, 1]], dtype=np.uint8)
        rows = np.array([2.0, 2.0])
        assert stats.extent_area(values, rows) == pytest.approx(6.0)

    def test_mask(self) -> None:
        values = np.array([[1, 1]], dtype=np.uint8)
        rows = np.array([5.0])
        assert stats.extent_area(values, rows, np.array([[False, True]])) == pytest.approx(5.0)


class TestGroupsDefinition:
    def test_new_and_lost_are_disjoint(self) -> None:
        assert set(stats.TRANSITION_GROUPS["new_km2"]).isdisjoint(
            stats.TRANSITION_GROUPS["lost_km2"]
        )

    def test_perm_and_seas_cover_all_water(self) -> None:
        perm = set(stats.TRANSITION_GROUPS["perm_km2"])
        seas = set(stats.TRANSITION_GROUPS["seas_km2"])
        ephem = set(stats.TRANSITION_GROUPS["ephem_km2"])
        lost = set(stats.TRANSITION_GROUPS["lost_km2"])
        # perm/seas/ephem — состояние в конце периода, lost — вода ушла
        assert perm | seas | ephem | lost == set(stats.WATER_CODES)