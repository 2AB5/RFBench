"""Waterfall (spectrogram) of recent sweeps: frequency across, time down, colour = level."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg

from ..instruments.base import Trace
from . import theme

COLUMNS = 1001


def _colormap() -> pg.ColorMap:
    # Dark blue -> cyan -> yellow -> red, readable on both themes.
    stops = np.array([0.0, 0.35, 0.6, 0.82, 1.0])
    colors = np.array([[8, 10, 30], [20, 70, 150], [40, 180, 200], [240, 220, 40], [230, 60, 30]], dtype=np.ubyte)
    return pg.ColorMap(stops, colors)


class Waterfall(pg.PlotWidget):
    def __init__(self, rows: int = 200, parent=None):
        super().__init__(parent)
        theme.style_plot(self, y_label="Sweeps ago")
        self.getPlotItem().hideAxis("bottom")
        self.setMouseEnabled(x=False, y=False)
        self.rows = rows
        self.image = pg.ImageItem(axisOrder="row-major")
        self.image.setLookupTable(_colormap().getLookupTable(nPts=256))
        self.addItem(self.image)
        self.data = np.full((rows, COLUMNS), np.nan, dtype=np.float32)
        self._span: tuple[float, float] | None = None
        self.levels = (-110.0, -10.0)
        self.getPlotItem().invertY(True)
        self.setYRange(0, rows, padding=0)

    def clear_history(self) -> None:
        self.data[:] = np.nan
        self._redraw()

    def set_levels(self, low_dbm: float, high_dbm: float) -> None:
        self.levels = (low_dbm, high_dbm)
        self._redraw()

    def add(self, trace: Trace) -> None:
        span = (trace.start_hz, trace.stop_hz)
        if self._span is None or abs(span[0] - self._span[0]) > trace.bin_hz or abs(span[1] - self._span[1]) > trace.bin_hz:
            self._span = span
            self.data[:] = np.nan  # new frequency range: start over
        cols = np.linspace(span[0], span[1], COLUMNS)
        row = np.interp(cols, trace.freqs_hz, trace.max_dbm).astype(np.float32)
        self.data = np.roll(self.data, 1, axis=0)
        self.data[0] = row
        self._redraw()

    def _redraw(self) -> None:
        if self._span is None:
            return
        lo, hi = self.levels
        img = np.nan_to_num(self.data, nan=lo)
        self.image.setImage(img, levels=(lo, hi), autoLevels=False)
        x0, x1 = self._span
        self.image.setRect(x0, 0, x1 - x0, self.rows)
        self.setXRange(x0, x1, padding=0)
