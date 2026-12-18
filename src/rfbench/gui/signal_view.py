"""Live view of what a generator is producing: RF (illustrative carrier) with the pulse
gating, baseband I/Q, instantaneous frequency, the sweep/list plan, and key figures."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..core.output_model import OutputPreview, describe
from ..units import format_freq
from . import theme
from .components import label


def _freq_scale(values: np.ndarray) -> tuple[float, str]:
    finite = values[np.isfinite(values)] if values is not None else np.array([])
    peak = float(np.max(np.abs(finite))) if finite.size else 1.0
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if peak >= scale:
            return scale, unit
    return 1.0, "Hz"


def _time_scale(span_s: float) -> tuple[float, str]:
    for scale, unit in ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if span_s >= scale:
            return scale, unit
    return 1e-9, "ns"


class SignalView(QWidget):
    """Call :meth:`show_output` with the generator state; redraws are coalesced."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SignalPanel")
        p = theme.current()
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 12)
        v.setSpacing(10)

        head = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title_box.addWidget(label("Output", "eyebrow"))
        self.title = label("—", "h2")
        title_box.addWidget(self.title)
        head.addLayout(title_box, 1)
        v.addLayout(head)

        self.plots = pg.GraphicsLayoutWidget()
        self.plots.setBackground(p.plot_bg)
        self.plots.ci.setSpacing(6)
        self.p_rf = self._plot(0, "RF output", "illustrative carrier")
        self.p_iq = self._plot(1, "Baseband I / Q", "")
        self.p_f = self._plot(2, "Frequency", "")
        # No setXLink: linked pyqtgraph views notify each other while Qt destroys them, which
        # recursed until the stack overflowed at exit. The x ranges are set together in _redraw.
        rf_color = pg.mkColor(p.trace_2)
        rf_color.setAlpha(150)
        self.rf_curve = self.p_rf.plot(pen=pg.mkPen(rf_color, width=1))
        self.env_hi = self.p_rf.plot(pen=pg.mkPen(p.trace, width=1.6))
        self.env_lo = self.p_rf.plot(pen=pg.mkPen(p.trace, width=1.6))
        self.i_curve = self.p_iq.plot(pen=pg.mkPen(p.trace, width=1.3), name="I")
        self.q_curve = self.p_iq.plot(pen=pg.mkPen(p.trace_2, width=1.3), name="Q")
        self.f_curve = self.p_f.plot(pen=pg.mkPen(p.accent, width=1.6), connect="finite")
        self._spans: list[pg.LinearRegionItem] = []
        v.addWidget(self.plots, 1)

        self.plan_plot = pg.PlotWidget()
        theme.style_plot(self.plan_plot)
        self.plan_plot.setFixedHeight(120)
        self.plan_plot.setMouseEnabled(x=False, y=False)
        self.plan_title = label("Sweep / list plan", "eyebrow")
        self.plan_curve = self.plan_plot.plot(pen=pg.mkPen(p.accent, width=1.6), stepMode="center")
        self.plan_marker = pg.InfiniteLine(angle=90, pen=pg.mkPen(p.danger, width=1.2))
        self.plan_plot.addItem(self.plan_marker)
        self.plan_marker.setVisible(False)
        v.addWidget(self.plan_title)
        v.addWidget(self.plan_plot)

        self.metrics = QGridLayout()
        self.metrics.setHorizontalSpacing(18)
        self.metrics.setVerticalSpacing(4)
        mw = QWidget()
        mw.setLayout(self.metrics)
        v.addWidget(mw)
        self.notes = label("", "faint", wrap=True)
        v.addWidget(self.notes)

        self._pending: tuple | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._redraw)
        self.preview: OutputPreview | None = None

    def _plot(self, row: int, title: str, subtitle: str) -> pg.PlotItem:
        p = theme.current()
        item = self.plots.addPlot(row=row, col=0)
        item.setTitle(f'<span style="color:{p.text_muted};font-size:8.5pt;font-weight:600">{title}</span>'
                      + (f'<span style="color:{p.text_faint};font-size:8pt">&nbsp;&nbsp;{subtitle}</span>'
                         if subtitle else ""), justify="left")
        item.showGrid(x=True, y=True, alpha=0.5)
        item.setMenuEnabled(False)
        item.hideButtons()
        item.setMouseEnabled(x=False, y=False)
        for name in ("left", "bottom"):
            ax = item.getAxis(name)
            ax.setPen(pg.mkPen(p.border_strong))
            ax.setTextPen(pg.mkPen(p.text_muted))
            ax.setTickFont(theme.mono_font(8))
            ax.setStyle(tickLength=-4)
        item.getAxis("left").setWidth(52)
        return item

    # -- API ----------------------------------------------------------------------------
    def show_output(self, state, caps, waveform=None, plan=None) -> None:
        self._pending = (state, caps, waveform, plan)
        if not self._timer.isActive():
            self._timer.start()

    def mark_plan_time(self, t_s: float | None) -> None:
        self.plan_marker.setVisible(t_s is not None)
        if t_s is not None:
            self.plan_marker.setValue(t_s)

    def _redraw(self) -> None:
        if self._pending is None:
            return
        state, caps, waveform, plan = self._pending
        self._pending = None
        pv = describe(state, caps, waveform, plan=plan)
        self.preview = pv
        p = theme.current()
        self.title.setText(pv.title)

        span = float(pv.t_s[-1]) if len(pv.t_s) > 1 else 1e-6
        ts, tu = _time_scale(span)
        t = pv.t_s / ts
        self.rf_curve.setData(t, pv.rf)
        self.env_hi.setData(t, pv.envelope)
        self.env_lo.setData(t, -pv.envelope)
        self.p_rf.setYRange(-1.15, 1.15, padding=0)
        for item in self._spans:
            self.p_rf.removeItem(item)
        self._spans = []
        if 0 < len(pv.on_spans) <= 40 and not np.all(pv.envelope > 0.99):
            for a, b in pv.on_spans:
                r = pg.LinearRegionItem((a / ts, b / ts), movable=False,
                                        brush=pg.mkBrush(QColorAlpha(p.accent, 26)), pen=pg.mkPen(None))
                r.setZValue(-10)
                self.p_rf.addItem(r)
                self._spans.append(r)
        for item in (self.p_rf, self.p_iq, self.p_f):
            item.setLabel("bottom", units=None)
            item.getAxis("bottom").setLabel(f"time ({tu})", **{"color": p.text_faint, "font-size": "8pt"})

        has_iq = pv.i is not None
        self.p_iq.setVisible(has_iq)
        if has_iq:
            self.i_curve.setData(t, pv.i)
            self.q_curve.setData(t, pv.q)
            self.p_iq.setYRange(-1.15, 1.15, padding=0)

        if pv.freq_hz is not None and np.isfinite(pv.freq_hz).any():
            fs, fu = _freq_scale(pv.freq_hz)
            f = pv.freq_hz / fs
            self.f_curve.setData(t, f)
            lo, hi = np.nanmin(f), np.nanmax(f)
            pad = max((hi - lo) * 0.15, abs(hi) * 1e-6, 1e-9)
            self.p_f.setYRange(lo - pad, hi + pad, padding=0)
            self.p_f.getAxis("left").setLabel(fu, **{"color": p.text_faint, "font-size": "8pt"})
            self.p_f.setVisible(True)
        else:
            self.p_f.setVisible(False)
        x_end = t[-1] if len(t) else 1
        for item in (self.p_rf, self.p_iq, self.p_f):
            item.setXRange(0, x_end, padding=0)

        has_plan = pv.plan_t_s is not None
        self.plan_plot.setVisible(has_plan)
        self.plan_title.setVisible(has_plan)
        if has_plan:
            fs, fu = _freq_scale(pv.plan_freq_hz)
            self.plan_curve.setData(pv.plan_t_s, pv.plan_freq_hz[:-1] / fs)
            self.plan_plot.getPlotItem().setLabel("left", fu, **{"color": p.text_faint, "font-size": "8pt"})
            self.plan_plot.getPlotItem().setLabel("bottom", "time (s)", **{"color": p.text_faint, "font-size": "8pt"})

        while self.metrics.count():
            w = self.metrics.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        cols = 3
        for k, m in enumerate(pv.metrics):
            cell = QWidget()
            cv = QVBoxLayout(cell)
            cv.setContentsMargins(0, 0, 0, 0)
            cv.setSpacing(0)
            cap = label(m.label, "eyebrow")
            val = label(m.value, "value")
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if m.hint:
                cell.setToolTip(m.hint)
            cv.addWidget(cap)
            cv.addWidget(val)
            self.metrics.addWidget(cell, k // cols, k % cols)
        self.notes.setText("  ".join(pv.notes))


def QColorAlpha(hex_color: str, alpha: int):  # noqa: N802 - small helper mirroring Qt naming
    from PySide6.QtGui import QColor
    c = QColor(hex_color)
    c.setAlpha(alpha)
    return c
