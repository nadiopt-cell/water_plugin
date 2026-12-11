"""Сборка переводов: lupdate (извлечь строки) и lrelease (собрать .qm).

Ищет инструменты Qt в PATH и в установленном QGIS. Если lrelease нет —
печатает инструкцию: .qm можно собрать в Qt Linguist (File → Release As).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
I18N = ROOT / "i18n"
PRO_FILE = I18N / "gsw_tools.pro"

QGIS_ROOTS = sorted(
    Path(r"C:\Program Files").glob("QGIS *"), reverse=True
) if Path(r"C:\Program Files").exists() else []


def find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for root in QGIS_ROOTS:
        for candidate in (root / "bin", root / "apps" / "Qt5" / "bin", root / "apps" / "Qt6" / "bin"):
            for filename in (f"{name}.exe", f"{name}.bat", name):
                path = candidate / filename
                if path.exists():
                    return str(path)
    for candidate in (
        ROOT / ".cache" / "qt" / f"{name}.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return None


def run(tool: str, *args: str) -> int:
    print(f"→ {tool} {' '.join(args)}")
    result = subprocess.run([tool, *args], cwd=I18N)
    return result.returncode


def main() -> int:
    if not PRO_FILE.exists():
        print(f"нет файла проекта: {PRO_FILE}")
        return 1

    lupdate = find_tool("lupdate") or find_tool("pylupdate5")
    lrelease = find_tool("lrelease")

    if lupdate is None:
        print("Не найден lupdate/pylupdate: установите Qt Linguist или PyQt5-инструменты.")
        print("Файл проекта готов:", PRO_FILE)
        return 2
    code = run(lupdate, PRO_FILE.name)
    if code != 0:
        return code

    if lrelease is None:
        print()
        print("lrelease не найден. Соберите .qm в Qt Linguist (File → Release As) или")
        print("укажите путь к lrelease и повторите запуск.")
        print("Готовый файл положите в gsw_tools/i18n/gsw_tools_ru.qm")
        return 3

    return run(lrelease, PRO_FILE.name)


if __name__ == "__main__":
    sys.exit(main())