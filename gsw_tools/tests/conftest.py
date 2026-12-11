"""Общие фикстуры тестов.

Гарантирует, что корень проекта доступен для импорта ``gsw_tools`` даже без
установки пакета (запуск ``pytest`` из любой директории).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))