"""Собирает исходный код плагина в один файл для ревью.

Запуск: python scripts/bundle_code.py [--out build/gsw_tools_code_review.md]
"""

from __future__ import annotations

import argparse
import subprocess
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "gsw_tools"

#: Порядок разделов: как удобно читать, а не как лежит на диске.
SECTIONS = [
    ("Точка входа и метаданные", ["__init__.py", "metadata.txt", "plugin.py"]),
    ("Ядро: константы и тайлы", ["core/__init__.py", "core/constants.py", "core/tiles.py"]),
    ("Ядро: AOI", ["core/aoi.py"]),
    (
        "Ядро: загрузка, мозаика, конвейер",
        ["core/feedback.py", "core/download.py", "core/mosaic.py", "core/pipeline.py"],
    ),
    ("Ядро: статистика и стили", ["core/stats.py", "core/styles.py"]),
    (
        "Processing",
        [
            "processing/__init__.py",
            "processing/provider.py",
            "processing/alg_download_clip.py",
            "processing/alg_water_stats.py",
        ],
    ),
    (
        "Интерфейс",
        ["gui/__init__.py", "gui/compat.py", "gui/chart.py", "gui/tasks.py", "gui/dock.py"],
    ),
    ("Тесты", []),  # заполняется автоматически
    ("Скрипты разработчика", ["../scripts/build_styles.py", "../scripts/package_plugin.py",
                              "../scripts/build_i18n.py"]),
    ("Конфигурация", ["../pyproject.toml"]),
]

LANGUAGES = {".py": "python", ".toml": "toml", ".txt": "text", ".md": "markdown", ".qml": "xml"}


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:
        return "n/a"


def collect() -> list[tuple[str, Path]]:
    """Возвращает список (заголовок, путь) в порядке разделов."""
    items: list[tuple[str, Path]] = []
    used: set[Path] = set()

    tests = sorted((PLUGIN / "tests").glob("*.py"))
    for title, names in SECTIONS:
        files = tests if title == "Тесты" else [PLUGIN / name for name in names]
        for path in files:
            if path.exists():
                items.append((title, path))
                used.add(path.resolve())

    # на случай новых модулей — добиваем всё, что осталось из gsw_tools
    leftovers = [
        path
        for path in sorted(PLUGIN.rglob("*"))
        if path.is_file()
        and path.suffix in {".py", ".txt"}
        and "__pycache__" not in path.parts
        and path.resolve() not in used
    ]
    for path in leftovers:
        items.append(("Прочее", path))
    return items


def fence(path: Path) -> str:
    language = LANGUAGES.get(path.suffix, "text")
    return f"````{language}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build/gsw_tools_code_review.md")
    args = parser.parse_args()

    out_path = ROOT / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)

    items = collect()
    contents = [(title, path, path.read_text(encoding="utf-8")) for title, path in items]
    total_lines = sum(text.count("\n") + 1 for _t, _p, text in contents)

    lines: list[str] = []
    lines.append("# GSW Tools — исходный код для ревью\n")
    lines.append(f"- Версия: 0.1.0")
    lines.append(f"- Коммит: `{git_commit()}`")
    lines.append(f"- Дата: {date.today().isoformat()}")
    lines.append(f"- Файлов: {len(contents)}")
    lines.append(f"- Строк: {total_lines}")
    lines.append("")
    lines.append(
        "Сгенерированный `.qml`-стили и иконка не включены: это артефакты "
        "(`resources/styles/*.qml` собираются `scripts/build_styles.py`)."
    )
    lines.append("")
    lines.append("## Содержание\n")

    current_section = None
    for index, (title, path, _text) in enumerate(contents, 1):
        if title != current_section:
            if current_section is not None:
                lines.append("")
            current_section = title
            lines.append(f"**{title}**\n")
        relative = path.resolve().relative_to(ROOT).as_posix()
        count = _text.count("\n") + 1
        lines.append(f"{index}. `{relative}` — {count} стр.")
    lines.append("")

    for title, path, text in contents:
        relative = path.resolve().relative_to(ROOT).as_posix()
        count = text.count("\n") + 1
        lines.append("---\n")
        lines.append(f"## `{relative}`")
        lines.append("")
        lines.append(f"*{title} · {count} стр.*\n")
        lines.append(fence(path))
        lines.append(text.rstrip("\n"))
        lines.append("````")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(f"файлов: {len(contents)}, строк кода: {total_lines}")
    print(f"готово: {out_path} ({out_path.stat().st_size / 1024:.0f} КБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())