"""Столбчатая диаграмма площадей.

Используется QtCharts (есть в штатной сборке QGIS), иначе matplotlib,
иначе панель показывает подпись — плагин продолжает работать.
"""

from __future__ import annotations

from typing import Optional, Sequence

from qgis.PyQt.QtWidgets import QLabel, QVBoxLayout, QWidget

from .compat import ALIGN_BOTTOM

try:  # pragma: no cover - зависит от сборки QGIS
    from qgis.PyQt.QtCharts import QBarCategoryAxis, QBarSeries, QBarSet, QChart, QChartView

    _HAS_QTCHARTS = True
except ImportError:  # pragma: no cover
    _HAS_QTCHARTS = False

try:  # pragma: no cover
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure

    _HAS_MATPLOTLIB = True
except ImportError:  # pragma: no cover
    try:
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        _HAS_MATPLOTLIB = True
    except ImportError:
        _HAS_MATPLOTLIB = False


class BarChartWidget(QWidget):
    """Простая столбчатая диаграмма с подписями категорий."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel(self.tr("Данных пока нет"), self)
        self._placeholder.setWordWrap(True)
        self._layout.addWidget(self._placeholder)

    # ------------------------------------------------------------------

    def clear(self) -> None:
        self._empty(self.tr("Данных пока нет"))

    def set_data(
        self,
        labels: Sequence[str],
        values: Sequence[float],
        title: str = "",
    ) -> None:
        pairs = [(str(label), float(value)) for label, value in zip(labels, values)]
        pairs = [(label, value) for label, value in pairs if value > 0]
        if not pairs:
            self._empty(self.tr("Все значения нулевые"))
            return

        self._clear_layout()
        labels = [item[0] for item in pairs]
        values = [item[1] for item in pairs]

        if _HAS_QTCHARTS and self._build_qtcharts(labels, values, title):
            return
        if _HAS_MATPLOTLIB and self._build_matplotlib(labels, values):
            return
        self._empty(self.tr("Для графика нужен QtCharts или matplotlib"))

    # ------------------------------------------------------------------

    def _empty(self, text: str) -> None:
        self._clear_layout()
        self._placeholder = QLabel(text, self)
        self._placeholder.setWordWrap(True)
        self._layout.addWidget(self._placeholder)

    def _clear_layout(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _build_qtcharts(self, labels: Sequence[str], values: Sequence[float], title: str) -> bool:
        try:
            series = QBarSeries()
            bar_set = QBarSet(self.tr("км²"))
            for value in values:
                bar_set.append(value)
            series.append(bar_set)

            chart = QChart()
            chart.addSeries(series)
            if title:
                chart.setTitle(title)
            axis = QBarCategoryAxis()
            axis.append(list(labels))
            chart.addAxis(axis, ALIGN_BOTTOM)
            series.attachAxis(axis)
            chart.createDefaultAxes()
            chart.legend().setVisible(False)

            view = QChartView(chart, self)
            self._layout.addWidget(view)
            return True
        except Exception:  # pragma: no cover - защита от различий версий
            return False

    def _build_matplotlib(self, labels: Sequence[str], values: Sequence[float]) -> bool:
        try:
            figure = Figure(figsize=(3.4, 2.0), dpi=100)
            axes = figure.add_subplot(111)
            axes.bar(range(len(values)), values, color="#2f7fc1")
            axes.set_xticks(range(len(labels)))
            axes.set_xticklabels(labels, rotation=40, ha="right", fontsize=7)
            axes.set_ylabel(self.tr("км²"), fontsize=8)
            axes.tick_params(axis="y", labelsize=7)
            figure.tight_layout()

            canvas = FigureCanvasQTAgg(figure)
            self._layout.addWidget(canvas)
            return True
        except Exception:  # pragma: no cover
            return False