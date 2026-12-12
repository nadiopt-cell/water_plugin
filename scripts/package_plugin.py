"""Собирает dist/gsw_tools.zip для «Управление плагинами → Установить из ZIP»."""

from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "gsw_tools"
DIST = ROOT / "dist"
ZIP_PATH = DIST / "gsw_tools.zip"

#: Каталоги и файлы, которые не нужны в установочном архиве.
EXCLUDE_DIRS = {"__pycache__", "tests", ".pytest_cache"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".ts", ".zip"}

REQUIRED_KEYS = (
    "name",
    "description",
    "version",
    "qgisMinimumVersion",
    "author",
    "email",
    "about",
)


def read_metadata() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (PLUGIN_DIR / "metadata.txt").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def check_metadata(meta: dict[str, str]) -> list[str]:
    problems = [f"не заполнено «{key}»" for key in REQUIRED_KEYS if not meta.get(key)]
    if "<" not in meta.get("about", ""):
        problems.append("«about» должен содержать HTML-разметку")
    if not (PLUGIN_DIR / "resources" / "icon.svg").exists():
        problems.append("нет resources/icon.svg")
    return problems


def collect_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(PLUGIN_DIR.rglob("*")):
        if path.is_dir():
            continue
        if any(part in EXCLUDE_DIRS for part in path.parts):
            continue
        if path.suffix in EXCLUDE_SUFFIXES:
            continue
        files.append(path)
    return files


def main() -> int:
    meta = read_metadata()
    problems = check_metadata(meta)
    if problems:
        print("metadata.txt не готов:")
        for problem in problems:
            print("  •", problem)
        return 1

    files = collect_files()
    DIST.mkdir(exist_ok=True)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, f"gsw_tools/{path.relative_to(PLUGIN_DIR).as_posix()}")
        for extra in ("LICENSE", "README.md"):
            source = ROOT / extra
            if source.exists():
                archive.write(source, f"gsw_tools/{extra}")

    size_kb = ZIP_PATH.stat().st_size / 1024
    print(f"версия {meta.get('version')}: {len(files)} файлов, {size_kb:.0f} КБ")
    print(f"архив: {ZIP_PATH}")

    translations = list((PLUGIN_DIR / "i18n").glob("*.qm"))
    if not translations:
        print("переводы: .qm нет — интерфейс на английском, русский перевод см. i18n/gsw_tools.pro")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())