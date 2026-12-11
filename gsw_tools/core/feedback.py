"""Обратная связь для длительных операций.

Хелперы работают с любым объектом, совместимым с ``QgsProcessingFeedback``
(``setProgress``, ``isCanceled``, ``pushInfo``, ``pushWarning``), что позволяет
тестировать ядро без QGIS.
"""

from __future__ import annotations


def report(feedback, percent: float) -> None:
    """Сообщает прогресс 0–100, если объект это поддерживает."""
    if feedback is not None and hasattr(feedback, "setProgress"):
        feedback.setProgress(int(max(0.0, min(100.0, percent))))


def is_canceled(feedback) -> bool:
    """Запросил ли пользователь отмену."""
    return bool(feedback is not None and hasattr(feedback, "isCanceled") and feedback.isCanceled())


def push_info(feedback, message: str) -> None:
    """Пишет сообщение в лог, если объект это поддерживает."""
    if feedback is not None and hasattr(feedback, "pushInfo"):
        feedback.pushInfo(message)


def push_warning(feedback, message: str) -> None:
    """Пишет предупреждение, если объект это поддерживает."""
    if feedback is not None and hasattr(feedback, "pushWarning"):
        feedback.pushWarning(message)