"""Общие фикстуры тестов.

Гарантирует, что корень проекта доступен для импорта ``gsw_tools`` даже без
установки пакета (запуск ``pytest`` из любой директории).
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _gdal_without_exceptions():
    """Сбрасывает режим исключений GDAL: код рассчитан на коды возврата.

    Отдельные тесты могут включать ``gdal.UseExceptions()``, но не должны
    влиять на соседние тесты.
    """
    try:
        from osgeo import gdal
    except ImportError:
        yield
        return
    gdal.DontUseExceptions()
    yield
    gdal.DontUseExceptions()
