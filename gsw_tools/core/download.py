"""Загрузка тайлов JRC GSW в кэш: докачка по Range, повторы, отмена.

Модуль не зависит от QGIS. Обратная связь передаётся любым объектом, совместимым
с ``QgsProcessingFeedback`` (``setProgress``, ``isCanceled``, ``pushInfo``,
``pushWarning``), либо ``None``.
"""

from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .constants import DEFAULT_VERSION, LAYERS, MAX_TILES_WITHOUT_CONFIRM, DatasetVersion
from .feedback import is_canceled as _is_canceled
from .feedback import push_info as _info
from .feedback import push_warning as _warn
from .feedback import report as _report
from .tiles import Tile, tile_filename, tile_url

USER_AGENT = "GSW-Tools-QGIS/0.1 (+https://github.com/nadiopt-cell)"

#: Размер блока чтения при скачивании.
CHUNK_SIZE = 1 << 20

#: Таймаут соединения и чтения, секунды.
CONNECT_TIMEOUT = 30.0

#: Сколько раз повторяем запрос при сетевой ошибке.
MAX_RETRIES = 3

#: Пауза перед повтором, секунды (умножается на номер попытки).
RETRY_BACKOFF = 1.5

STATUS_CACHED = "cached"
STATUS_DOWNLOADED = "downloaded"
STATUS_MISSING = "missing"
STATUS_FAILED = "failed"

#: HTTP-коды, означающие «тайла нет» (океан, нет покрытия).
_MISSING_CODES = (403, 404, 410)


class DownloadError(RuntimeError):
    """Сетевая или файловая ошибка при загрузке тайла."""


class DownloadCanceled(RuntimeError):
    """Загрузка отменена пользователем."""


@dataclass(frozen=True)
class DownloadOutcome:
    """Итог скачивания одного файла."""

    status: str
    message: str = ""


@dataclass(frozen=True)
class TileFetchResult:
    """Результат получения одного тайла одного слоя."""

    tile: Tile
    layer: str
    path: Optional[Path]
    status: str
    size: int = 0
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status in (STATUS_CACHED, STATUS_DOWNLOADED)


# ---------------------------------------------------------------------------
# обратная связь
# ---------------------------------------------------------------------------


def human_mb(value_mb: float) -> str:
    """Human-readable size: ``850 MB`` or ``1.4 GB``."""
    if value_mb >= 1024.0:
        return f"{value_mb / 1024.0:.1f} GB"
    return f"{value_mb:.0f} MB"


# ---------------------------------------------------------------------------
# пути и оценка
# ---------------------------------------------------------------------------


def cache_path(
    cache_dir: Path,
    tile: Tile,
    layer: str,
    version: DatasetVersion = DEFAULT_VERSION,
) -> Path:
    """Путь тайла в кэше: ``<кэш>/<версия>/<слой>/<файл>``."""
    return Path(cache_dir) / version.key / layer / tile_filename(tile, layer, version)


def estimate_size_mb(tiles: Sequence[Tile], layers: Sequence[str]) -> float:
    """Грубая оценка объёма загрузки, МБ (по ``LayerInfo.approx_mb``)."""
    return float(len(tiles)) * float(sum(LAYERS[layer].approx_mb for layer in layers))


def needs_confirmation(tile_count: int) -> bool:
    """Нужно ли подтверждение пользователя (слишком много тайлов)."""
    return tile_count > MAX_TILES_WITHOUT_CONFIRM


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def remote_size(url: str, timeout: float = CONNECT_TIMEOUT) -> Optional[int]:
    """Размер файла в хранилище или ``None``, если файла нет."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            return int(length) if length is not None else None
    except urllib.error.HTTPError as exc:
        if exc.code in _MISSING_CODES:
            return None
        raise DownloadError(f"HTTP {exc.code} for {url}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DownloadError(f"Could not request {url}: {exc}") from exc


def _remote_size_with_retry(url: str, timeout: float, retries: int) -> Optional[int]:
    """Размер тайла с повторами: HEAD тоже может отвалиться по сети."""
    last_error: Optional[DownloadError] = None
    for attempt in range(retries + 1):
        try:
            return remote_size(url, timeout=timeout)
        except DownloadError as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(RETRY_BACKOFF * (attempt + 1))
    if last_error is not None:
        raise last_error
    return None


def download_tile(
    url: str,
    dest: Path,
    *,
    timeout: float = CONNECT_TIMEOUT,
    retries: int = MAX_RETRIES,
    progress: Optional[Callable[[float], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> DownloadOutcome:
    """Скачивает тайл в ``dest`` с докачкой и повторами.

    Незавершённая загрузка остаётся в ``<dest>.part`` и продолжается при следующем
    вызове. При отмене ``.part`` удаляется.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    expected = _remote_size_with_retry(url, timeout, retries)
    if expected is None:
        return DownloadOutcome(STATUS_MISSING, "file is missing in the storage")

    if dest.exists() and dest.stat().st_size == expected:
        if progress is not None:
            progress(1.0)
        return DownloadOutcome(STATUS_CACHED)

    last_error = ""
    for attempt in range(1, retries + 2):
        offset = part.stat().st_size if part.exists() else 0
        if offset == expected:
            # файл докачан полностью, но не был переименован
            os.replace(part, dest)
            if progress is not None:
                progress(1.0)
            return DownloadOutcome(STATUS_DOWNLOADED)
        if offset > expected:
            part.unlink(missing_ok=True)
            offset = 0

        headers = {"User-Agent": USER_AGENT}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=headers)

        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                append = offset > 0 and getattr(response, "status", 200) == 206
                written = offset if append else 0
                with open(part, "ab" if append else "wb") as handle:
                    while True:
                        if should_cancel is not None and should_cancel():
                            handle.close()
                            part.unlink(missing_ok=True)
                            raise DownloadCanceled(f"Download canceled: {url}")
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        handle.write(chunk)
                        written += len(chunk)
                        if progress is not None and expected:
                            progress(min(1.0, written / expected))

            actual = part.stat().st_size
            if actual != expected:
                raise DownloadError(f"Incomplete download {dest.name}: {actual} of {expected} bytes")

            os.replace(part, dest)
            if progress is not None:
                progress(1.0)
            return DownloadOutcome(STATUS_DOWNLOADED)

        except DownloadCanceled:
            raise
        except DownloadError as exc:
            last_error = str(exc)
        except urllib.error.HTTPError as exc:
            if exc.code in _MISSING_CODES:
                part.unlink(missing_ok=True)
                return DownloadOutcome(STATUS_MISSING, f"HTTP {exc.code}")
            if exc.code == 416:  # Range не совпал с локальным файлом — качаем заново
                part.unlink(missing_ok=True)
                last_error = f"HTTP 416 while resuming {url}"
                continue
            last_error = f"HTTP {exc.code} while downloading {url}"
        except (urllib.error.URLError, OSError) as exc:
            last_error = f"Network error while downloading {url}: {exc}"

        if attempt <= retries:
            time.sleep(RETRY_BACKOFF * attempt)

    return DownloadOutcome(STATUS_FAILED, last_error)


# ---------------------------------------------------------------------------
# пакетная загрузка
# ---------------------------------------------------------------------------


def fetch_tiles(
    tiles: Sequence[Tile],
    layers: Sequence[str],
    cache_dir: Path,
    version: DatasetVersion = DEFAULT_VERSION,
    *,
    timeout: float = CONNECT_TIMEOUT,
    retries: int = MAX_RETRIES,
    feedback=None,
    progress_start: float = 0.0,
    progress_span: float = 100.0,
) -> List[TileFetchResult]:
    """Скачивает все тайлы всех слоёв в кэш, сообщая прогресс в ``feedback``."""
    total = max(1, len(tiles) * len(layers))
    done = 0
    results: List[TileFetchResult] = []

    for layer in layers:
        for tile in tiles:
            if _is_canceled(feedback):
                raise DownloadCanceled("Download canceled")
            path = cache_path(cache_dir, tile, layer, version)
            url = tile_url(tile, layer, version)

            def on_progress(fraction: float, _done: int = done) -> None:
                _report(feedback, progress_start + (_done + fraction) / total * progress_span)

            def canceled() -> bool:
                return _is_canceled(feedback)

            try:
                outcome = download_tile(
                    url,
                    path,
                    timeout=timeout,
                    retries=retries,
                    progress=on_progress,
                    should_cancel=canceled,
                )
                status, message = outcome.status, outcome.message
            except DownloadCanceled:
                raise
            except DownloadError as exc:
                status, message = STATUS_FAILED, str(exc)

            if status == STATUS_MISSING:
                _info(feedback, f"{layer}: tile {tile.name} is missing in the storage — skipped")
                results.append(TileFetchResult(tile, layer, None, STATUS_MISSING, message=message))
            elif status == STATUS_FAILED:
                _warn(feedback, f"{layer}: tile {tile.name} was not downloaded — {message}")
                results.append(TileFetchResult(tile, layer, None, STATUS_FAILED, message=message))
            else:
                size = path.stat().st_size
                results.append(TileFetchResult(tile, layer, path, status, size=size))
                if status == STATUS_DOWNLOADED:
                    _info(feedback, f"{layer}: {tile.name} downloaded ({human_mb(size / 1048576)})")

            done += 1
            _report(feedback, progress_start + done / total * progress_span)

    return results


def group_paths(results: Sequence[TileFetchResult]) -> Dict[str, List[Path]]:
    """Группирует успешно полученные тайлы по слою."""
    grouped: Dict[str, List[Path]] = {}
    for result in results:
        if result.ok and result.path is not None:
            grouped.setdefault(result.layer, []).append(result.path)
    return grouped