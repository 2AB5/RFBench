"""Spectrum analyzer tab: live plot, markers and sweep controls."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QSizePolicy,
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..core import export
from ..core.controllers import AnalyzerController
from ..core.measurements import (
    LimitLine, Peak, TraceMode, TraceProcessor, channel_power_dbm, find_peaks, harmonics_from_trace, level_at,
    occupied_bandwidth,
)
from ..instruments.base import AnalyzerSettings, Detector, RbwWindow, SweepSpeed, Trace
from . import tasks
from ..units import format_freq, nice_rbw
from . import theme
from .corrections_box import CorrectionsBox
from .components import Led, Section, button, divider, icon, label, restyle, segmented
from .time_view import TimeView
from .waterfall import Waterfall
from .widgets import FreqEdit, level_spin

log = logging.getLogger(__name__)

def MARKER_COLORS():  # noqa: N802 - palette lookup at draw time
    return theme.current().markers


class _TraceBridge(QObject):
    """Moves traces from the worker thread to the GUI thread, dropping stale frames."""

    trace = Signal()
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.latest: Trace | None = None

    def push(self, trace: Trace) -> None:  # worker thread
        pending = self.latest is not None
        self.latest = trace
        if not pending:
            self.trace.emit()

    def take(self) -> Trace | None:  # GUI thread
        t, self.latest = self.latest, None
        return t


class AnalyzerView(QWidget):
    status = Signal(str)

    def __init__(self, controller: AnalyzerController, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.caps = controller.capabilities
        self._loading = False
        self.processor = TraceProcessor()
        self.last_trace: Trace | None = None
        self.last_raw: Trace | None = None
        self.markers: list[float | None] = [None] * 4
        self.active_marker = 0
        self._sweep_times: list[float] = []
        self._bridge = _TraceBridge()
        self._bridge.trace.connect(self._on_trace)
        self._bridge.error.connect(self._on_loop_error)
        self._configure_later = tasks.Debouncer(0.15, self._apply_settings, f"Configure {controller.title}")
        self._build_ui()
        self._load_settings(controller.settings)

    # ---- UI -------------------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.setObjectName("Page")
        p = theme.current()
        self.plot = pg.PlotWidget()
        theme.style_plot(self.plot, x_label="Frequency", x_units="Hz", y_label="Level", y_units="dBm")
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        # Zoom: drag a box or use the wheel over the plot; the analyzer retunes to what is shown.
        # Double-click goes back. The level axis stays fixed (it follows the reference level).
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.getViewBox().setMouseMode(pg.ViewBox.RectMode)
        self.plot.getViewBox().sigRangeChangedManually.connect(self._on_plot_zoom)
        self._zoom_stack: list[tuple[float, float]] = []
        self._zoom_pending = False
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.setInterval(350)  # let the wheel settle before retuning
        self._zoom_timer.timeout.connect(self._apply_plot_zoom)
        self.curve_min = self.plot.plot(pen=pg.mkPen(p.text_faint, width=1))
        self.curve = self.plot.plot(pen=pg.mkPen(p.trace, width=1.2))
        self.marker_items = []
        for i, color in enumerate(MARKER_COLORS()):
            dot = pg.ScatterPlotItem(size=11, symbol="t", brush=pg.mkBrush(color), pen=pg.mkPen(p.plot_bg))
            text = pg.TextItem(color=color, anchor=(0.5, 1.6))
            text.setFont(theme.mono_font(8.5))
            self.plot.addItem(dot)
            self.plot.addItem(text)
            self.marker_items.append((dot, text))
        self.overload_text = pg.TextItem("ADC OVERLOAD · raise the reference level", color=p.danger, anchor=(0, 0))
        self.overload_text.setFont(theme.mono_font(9))
        self.overload_text.setVisible(False)
        self.plot.addItem(self.overload_text)
        self.plot.scene().sigMouseClicked.connect(self._on_plot_click)

        # Header: identity | run controls.
        header = QHBoxLayout()
        header.setContentsMargins(22, 16, 22, 10)
        self.led = Led("ok")
        header.addWidget(self.led, 0, Qt.AlignVCenter)
        ident = QVBoxLayout()
        ident.setSpacing(0)
        info = self.ctl.info
        ident.addWidget(label(self.ctl.title, "h1"))
        sub = " · ".join(x for x in (info.vendor if info else "", str(info.address) if info else "",
                                    f"API {info.api_version}" if info and info.api_version else "") if x)
        ident.addWidget(label(sub, "faint"))
        header.addSpacing(8)
        header.addLayout(ident, 1)
        self.rate_label = label("stopped", "faint")
        header.addWidget(self.rate_label, 0, Qt.AlignVCenter)
        header.addSpacing(12)
        self.btn_run = button("Run", icon_name="play", checkable=True, tooltip="Sweep continuously (F5)")
        self.btn_run.toggled.connect(self._on_run_toggled)
        self.btn_single = button("Single", icon_name="step", tooltip="One sweep (F6)", on_click=self.single)
        header.addWidget(segmented(self.btn_run, self.btn_single), 0, Qt.AlignVCenter)

        # Instrument-style annotation around the graticule (click a value to edit it).
        self.annot = {k: label("", "annot") for k in ("ref", "bw", "center", "span", "markers")}
        for key, target in (("ref", lambda: self.sp_ref), ("bw", lambda: self.ed_rbw),
                            ("center", lambda: self.ed_center), ("span", lambda: self.ed_span)):
            lbl = self.annot[key]
            lbl.setCursor(Qt.PointingHandCursor)
            lbl.mousePressEvent = lambda _e, t=target: (t().setFocus(), t().selectAll() if hasattr(t(), "selectAll") else None)
        top = QHBoxLayout()
        top.setContentsMargins(10, 6, 10, 2)
        top.addWidget(self.annot["ref"])
        top.addStretch(1)
        top.addWidget(self.annot["bw"])
        bottom = QHBoxLayout()
        bottom.setContentsMargins(10, 2, 10, 2)
        bottom.addWidget(self.annot["center"])
        bottom.addStretch(1)
        self.zoom_hint = label("Drag or scroll to zoom · double-click to go back", "faint")
        bottom.addWidget(self.zoom_hint)
        bottom.addStretch(1)
        bottom.addWidget(self.annot["span"])
        for lay_ in (top, bottom):
            pass
        self.annot["markers"].setTextFormat(Qt.RichText)

        self.readout = QLabel()
        self.readout.setTextFormat(Qt.RichText)
        self.readout.setProperty("role", "annot")
        self.readout.setContentsMargins(10, 0, 10, 6)
        # Long marker lists must not widen the window: let the line shrink (it is clipped).
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.readout.setMinimumWidth(0)
        self.waterfall = Waterfall()
        self.waterfall.setVisible(False)
        plots = QSplitter(Qt.Vertical)
        plots.setHandleWidth(1)
        plots.addWidget(self.plot)
        plots.addWidget(self.waterfall)
        plots.setSizes([600, 260])
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        for lay_ in (top,):
            box_ = QWidget()
            box_.setLayout(lay_)
            box_.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            lv.addWidget(box_)
        lv.addWidget(plots, 1)
        box_ = QWidget()
        box_.setLayout(bottom)
        box_.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        lv.addWidget(box_)
        lv.addWidget(self.readout)

        controls = QWidget()
        controls.setObjectName("Inspector")
        cv = QVBoxLayout(controls)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self._freq_box())
        cv.addWidget(self._level_box())
        cv.addWidget(self._bw_box())
        cv.addWidget(self._trace_box())
        cv.addWidget(self._marker_box())
        cv.addWidget(self._measure_box())
        cv.addWidget(self._limit_box())
        self.corr_box = CorrectionsBox(self.ctl.corrections, "analyzer", lambda: self.ed_center.value())
        self.corr_box.changed.connect(self._on_corrections)
        cv.addWidget(self.corr_box)
        cv.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("Inspector")
        scroll.setWidget(controls)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(300)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(left)
        split.addWidget(scroll)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 340])
        self.time_view = TimeView(self.ctl)
        self.time_view.status.connect(self.status)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(split, "Spectrum")
        self.tabs.addTab(self.time_view, "Time / pulse")
        if not self.ctl.can_capture_iq:
            self.tabs.setTabEnabled(1, False)
            self.tabs.setTabToolTip(1, "This analyzer cannot capture IQ")
        self.tabs.currentChanged.connect(self._on_tab)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(header)
        lay.addWidget(divider())
        lay.addWidget(self.tabs, 1)

    def _on_tab(self, index: int) -> None:
        if index == 1:
            self.stop()  # one acquisition at a time
            if not self.time_view.capture:
                self.time_view.ed_center.setValue(self.ed_center.value())
        else:
            self.time_view.stop()

    def _update_chips(self, s: AnalyzerSettings) -> None:
        div = self.sp_range.value() / 10 if hasattr(self, "sp_range") else 10
        corr = self.ctl.corrections.at(s.center_hz)
        extra = f"   corr {corr:+.2f} dB" if self.ctl.corrections.active else ""
        self.annot["ref"].setText(f"Ref {s.ref_level_dbm + corr:.1f} dBm   {div:g} dB/div{extra}")
        self.annot["bw"].setText(f"RBW {format_freq(s.rbw_hz)}   VBW {format_freq(s.effective_vbw_hz)}")
        self.annot["center"].setText(f"Center {format_freq(s.center_hz, 10)}")
        self.annot["span"].setText(f"Span {format_freq(s.span_hz)}")

    def _freq_box(self) -> Section:
        box = Section("Frequency")
        f = box.form
        c = self.caps
        self.ed_center = FreqEdit(minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.ed_span = FreqEdit(minimum=c.min_span_hz, maximum=c.max_span_hz)
        self.ed_start = FreqEdit(minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.ed_stop = FreqEdit(minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        for w in (self.ed_center, self.ed_span, self.ed_start, self.ed_stop):
            w.valueChanged.connect(self._on_freq_edit)
        f.addRow("Center", self.ed_center)
        f.addRow("Span", self.ed_span)
        f.addRow("Start", self.ed_start)
        f.addRow("Stop", self.ed_stop)
        full = QPushButton("Full span")
        full.clicked.connect(lambda: self._set_freq(start=c.min_freq_hz, stop=c.max_freq_hz))
        zoom = QPushButton("Zoom to M1")
        zoom.clicked.connect(self._zoom_to_marker)
        h = QHBoxLayout()
        h.addWidget(full)
        h.addWidget(zoom)
        f.addRow(h)
        return box

    def _level_box(self) -> Section:
        box = Section("Amplitude")
        f = box.form
        c = self.caps
        self.sp_ref = level_spin(-10, c.min_ref_level_dbm, c.max_ref_level_dbm, 5, decimals=1)
        self.sp_ref.valueChanged.connect(self._changed)
        f.addRow("Reference", self.sp_ref)
        self.cb_atten = QComboBox()
        self.cb_atten.addItem("Auto", None)
        for a in c.atten_steps_db:
            self.cb_atten.addItem(f"{a:g} dB", float(a))
        self.cb_atten.setEnabled(bool(c.atten_steps_db))
        if not c.atten_steps_db:
            self.cb_atten.setToolTip("This analyzer sets attenuation from the reference level.")
        self.cb_atten.currentIndexChanged.connect(self._changed)
        f.addRow("Attenuation", self.cb_atten)
        self.sp_range = QSpinBox()
        self.sp_range.setRange(20, 200)
        self.sp_range.setSingleStep(10)
        self.sp_range.setValue(100)
        self.sp_range.setSuffix(" dB")
        self.sp_range.valueChanged.connect(self._update_y_range)
        f.addRow("Display range", self.sp_range)
        self.chk_presel = QCheckBox("Preselector (< 645 MHz)")
        self.chk_presel.setVisible(c.has_preselector)
        self.chk_presel.toggled.connect(self._changed)
        f.addRow(self.chk_presel)
        return box

    def _bw_box(self) -> Section:
        box = Section("Bandwidth / detector")
        f = box.form
        c = self.caps
        self.ed_rbw = FreqEdit(minimum=c.min_rbw_hz, maximum=c.max_rbw_hz, step_hz=1e3)
        self.ed_rbw.valueChanged.connect(lambda _: (self.chk_auto_rbw.setChecked(False), self._changed()))
        self.chk_auto_rbw = QCheckBox("Auto")
        self.chk_auto_rbw.setChecked(True)
        self.chk_auto_rbw.toggled.connect(self._changed)
        h = QHBoxLayout()
        h.addWidget(self.ed_rbw, 1)
        h.addWidget(self.chk_auto_rbw)
        f.addRow("RBW", h)
        self.ed_vbw = FreqEdit(minimum=c.min_rbw_hz, maximum=c.max_rbw_hz, step_hz=1e3)
        self.ed_vbw.valueChanged.connect(lambda _: (self.chk_auto_vbw.setChecked(False), self._changed()))
        self.chk_auto_vbw = QCheckBox("= RBW")
        self.chk_auto_vbw.setChecked(True)
        self.chk_auto_vbw.toggled.connect(self._changed)
        h = QHBoxLayout()
        h.addWidget(self.ed_vbw, 1)
        h.addWidget(self.chk_auto_vbw)
        f.addRow("VBW", h)
        self.cb_detector = QComboBox()
        self.cb_detector.addItem("Min / Max (peak)", Detector.MIN_MAX.value)
        self.cb_detector.addItem("Average (RMS)", Detector.AVERAGE.value)
        self.cb_detector.currentIndexChanged.connect(self._changed)
        f.addRow("Detector", self.cb_detector)
        self.cb_window = QComboBox()
        self.cb_window.addItem("Flat top (amplitude)", RbwWindow.FLATTOP.value)
        self.cb_window.addItem("Nuttall (selectivity)", RbwWindow.NUTTALL.value)
        self.cb_window.currentIndexChanged.connect(self._changed)
        f.addRow("RBW shape", self.cb_window)
        self.cb_speed = QComboBox()
        for s in SweepSpeed:
            self.cb_speed.addItem(s.value.capitalize(), s.value)
        self.cb_speed.setVisible(c.has_sweep_speed)
        self.cb_speed.currentIndexChanged.connect(self._changed)
        if c.has_sweep_speed:
            f.addRow("Sweep speed", self.cb_speed)
        self.chk_spur = QCheckBox("Spur rejection (slower)")
        self.chk_spur.toggled.connect(self._changed)
        f.addRow(self.chk_spur)
        return box

    def _trace_box(self) -> Section:
        box = Section("Trace")
        f = box.form
        self.cb_mode = QComboBox()
        for mode, label in ((TraceMode.CLEAR_WRITE, "Clear / write"), (TraceMode.MAX_HOLD, "Max hold"),
                            (TraceMode.MIN_HOLD, "Min hold"), (TraceMode.AVERAGE, "Average")):
            self.cb_mode.addItem(label, mode.value)
        self.cb_mode.currentIndexChanged.connect(self._on_trace_mode)
        self.sp_avg = QSpinBox()
        self.sp_avg.setRange(2, 1000)
        self.sp_avg.setValue(10)
        self.sp_avg.valueChanged.connect(self._on_trace_mode)
        f.addRow("Mode", self.cb_mode)
        f.addRow("Averages", self.sp_avg)
        self.chk_show_min = QCheckBox("Show min trace")
        self.chk_show_min.toggled.connect(lambda on: self.curve_min.setVisible(on))
        self.chk_show_min.setChecked(False)
        self.curve_min.setVisible(False)
        f.addRow(self.chk_show_min)
        self.chk_waterfall = QCheckBox("Waterfall")
        self.chk_waterfall.setToolTip("Show recent sweeps over time below the spectrum")
        self.chk_waterfall.toggled.connect(self._on_waterfall)
        f.addRow(self.chk_waterfall)
        reset = QPushButton("Restart hold / average")
        reset.clicked.connect(self.processor.reset)
        f.addRow(reset)
        return box

    def _on_waterfall(self, on: bool) -> None:
        self.waterfall.setVisible(on)
        if on:
            self.waterfall.clear_history()

    def _marker_box(self) -> Section:
        box = Section("Markers")
        v = box.form
        h = QHBoxLayout()
        self.cb_marker = QComboBox()
        for i in range(4):
            self.cb_marker.addItem(f"M{i + 1}")
        self.cb_marker.currentIndexChanged.connect(lambda i: setattr(self, "active_marker", i))
        peak = QPushButton("Peak")
        peak.clicked.connect(self.peak_search)
        nxt = QPushButton("Next peak")
        nxt.clicked.connect(self.next_peak)
        off = QPushButton("Off")
        off.clicked.connect(self._marker_off)
        for w in (self.cb_marker, peak, nxt, off):
            h.addWidget(w)
        v.addRow(h)
        h2 = QHBoxLayout()
        self.chk_track = QCheckBox("Track peak")
        self.chk_track.setToolTip("Move the active marker to the highest peak on every sweep")
        multi = QPushButton("Mark 4 peaks")
        multi.clicked.connect(self.mark_peaks)
        self.chk_delta = QCheckBox("Δ to M1")
        self.chk_delta.setToolTip("Show M2-M4 relative to M1 (frequency and level differences)")
        self.chk_delta.toggled.connect(lambda _: self._update_markers())
        h2.addWidget(self.chk_track)
        h2.addWidget(self.chk_delta)
        h2.addWidget(multi)
        v.addRow(h2)
        self.marker_table = QTableWidget(4, 3)
        self.marker_table.setHorizontalHeaderLabels(["", "Frequency", "Level"])
        self.marker_table.verticalHeader().setVisible(False)
        self.marker_table.horizontalHeader().setStretchLastSection(True)
        self.marker_table.setColumnWidth(0, 30)
        self.marker_table.setColumnWidth(1, 130)
        self.marker_table.setFixedHeight(130)
        self.marker_table.setEditTriggers(QTableWidget.NoEditTriggers)
        v.addRow(self.marker_table)
        v.addRow(label("Click the plot to place the active marker.", "faint"))
        return box

    def _measure_box(self) -> Section:
        box = Section("Measurement")
        f = box.form
        self.cb_measure = QComboBox()
        for text, key in (("Off", ""), ("Channel power + OBW", "chpow"), ("Harmonics (of M1 or peak)", "harm")):
            self.cb_measure.addItem(text, key)
        self.cb_measure.currentIndexChanged.connect(lambda _: self._update_measurement())
        self.chk_chpow = QCheckBox("Enable")  # kept for sessions/scripts; mirrors the combo box
        self.chk_chpow.setVisible(False)
        self.chk_chpow.toggled.connect(lambda on: self.cb_measure.setCurrentIndex(1 if on else 0))
        f.addRow("Show", self.cb_measure)
        self.ed_ch_bw = FreqEdit(1e6, minimum=1, maximum=1e10, step_hz=100e3)
        self.ed_ch_bw.valueChanged.connect(lambda _: self._update_measurement())
        self.ch_region = pg.LinearRegionItem(brush=pg.mkBrush(64, 196, 255, 30), movable=False)
        self.ch_region.setVisible(False)
        self.plot.addItem(self.ch_region)
        self.lbl_chpow = QLabel("—")
        self.sp_harm = QSpinBox()
        self.sp_harm.setRange(2, 10)
        self.sp_harm.setValue(5)
        self.sp_harm.valueChanged.connect(lambda _: self._update_measurement())
        self.lbl_chpow.setProperty("role", "value")
        self.lbl_chpow.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("Channel BW", self.ed_ch_bw)
        f.addRow("Harmonics", self.sp_harm)
        f.addRow(self.lbl_chpow)
        return box

    def _limit_box(self) -> Section:
        box = Section("Limit line", expanded=False)
        f = box.form
        self.cb_limit = QComboBox()
        for text, key in (("Off", ""), ("Upper (fail above)", "upper"), ("Lower (fail below)", "lower")):
            self.cb_limit.addItem(text, key)
        self.cb_limit.currentIndexChanged.connect(lambda _: self._limit_changed())
        self.ed_limit = QPlainTextEdit("-30")
        self.ed_limit.setFixedHeight(70)
        self.ed_limit.setToolTip("One level (a flat line), or one 'frequency, level' point per line:\n"
                                 "900M, -40\n915M, -20\n930M, -40")
        self.ed_limit.textChanged.connect(self._limit_changed)
        self.lbl_limit = label("—", "value")
        f.addRow("Line", self.cb_limit)
        f.addRow(self.ed_limit)
        f.addRow(self.lbl_limit)
        p = theme.current()
        self.limit_curve = self.plot.plot(pen=pg.mkPen(p.danger, width=1.2, style=Qt.DashLine))
        self.limit: LimitLine | None = None
        return box

    def _limit_changed(self) -> None:
        mode = self.cb_limit.currentData()
        self.limit = None
        if mode:
            try:
                self.limit = LimitLine.parse(self.ed_limit.toPlainText(), upper=mode == "upper")
                self.ed_limit.setProperty("invalid", False)
            except ValueError as exc:
                self.lbl_limit.setText(str(exc))
                self.ed_limit.setProperty("invalid", True)
        restyle(self.ed_limit)
        self._update_limit()

    def _update_limit(self) -> None:
        if self.limit is None:
            self.limit_curve.setData([], [])
            if not self.cb_limit.currentData():
                self.lbl_limit.setText("—")
                self.lbl_limit.setProperty("role", "value")
                restyle(self.lbl_limit)
            return
        x0, x1 = self.ed_start.value(), self.ed_stop.value()
        xs = np.array(sorted({x0, x1, *[f for f, _ in self.limit.points if x0 <= f <= x1]}))
        self.limit_curve.setData(xs, self.limit.level_at(xs))
        if self.last_trace is None:
            return
        r = self.limit.check(self.last_trace)
        if r.passed:
            self.lbl_limit.setText(f"PASS   margin {r.margin_db:.2f} dB")
        else:
            self.lbl_limit.setText(f"FAIL   by {-r.margin_db:.2f} dB at {format_freq(r.worst_freq_hz)}")
        self.lbl_limit.setProperty("role", "pass" if r.passed else "fail")
        restyle(self.lbl_limit)

    # ---- settings <-> widgets ----------------------------------------------------------
    def _load_settings(self, s: AnalyzerSettings) -> None:
        self._update_chips(s)
        self._loading = True
        try:
            self.ed_center.setValue(s.center_hz)
            self.ed_span.setValue(s.span_hz)
            self.ed_start.setValue(s.start_hz)
            self.ed_stop.setValue(s.stop_hz)
            self.ed_rbw.setValue(s.rbw_hz)
            self.ed_vbw.setValue(s.effective_vbw_hz)
            self.chk_auto_vbw.setChecked(s.vbw_hz is None)
            self.sp_ref.setValue(s.ref_level_dbm)
            idx = self.cb_atten.findData(s.atten_db) if s.atten_db is not None else 0
            self.cb_atten.setCurrentIndex(max(idx, 0))
            self.cb_detector.setCurrentIndex(max(0, self.cb_detector.findData(Detector(s.detector).value)))
            self.cb_window.setCurrentIndex(max(0, self.cb_window.findData(RbwWindow(s.window).value)))
            self.cb_speed.setCurrentIndex(max(0, self.cb_speed.findData(SweepSpeed(s.sweep_speed).value)))
            self.chk_spur.setChecked(s.spur_reject)
            self.chk_presel.setChecked(s.preselector)
            self.ed_ch_bw.setValue(min(self.ed_ch_bw.value(), s.span_hz))
        finally:
            self._loading = False
        self.plot.setXRange(s.start_hz, s.stop_hz, padding=0)
        self._update_y_range()

    def settings_from_widgets(self) -> AnalyzerSettings:
        span = self.ed_span.value()
        rbw = nice_rbw(span) if self.chk_auto_rbw.isChecked() else self.ed_rbw.value()
        rbw = min(max(rbw, self.caps.min_rbw_hz), self.caps.max_rbw_hz)
        return replace(
            self.ctl.settings,
            center_hz=self.ed_center.value(), span_hz=span, rbw_hz=rbw,
            vbw_hz=None if self.chk_auto_vbw.isChecked() else self.ed_vbw.value(),
            ref_level_dbm=self.sp_ref.value(), atten_db=self.cb_atten.currentData(),
            detector=Detector(self.cb_detector.currentData()),
            window=RbwWindow(self.cb_window.currentData()),
            sweep_speed=SweepSpeed(self.cb_speed.currentData() or SweepSpeed.AUTO.value),
            spur_reject=self.chk_spur.isChecked(), preselector=self.chk_presel.isChecked(),
        )

    def _set_freq(self, center=None, span=None, start=None, stop=None) -> None:
        if start is not None and stop is not None:
            center, span = (start + stop) / 2, abs(stop - start)
        c = self.caps
        span = min(max(span if span is not None else self.ed_span.value(), c.min_span_hz), c.max_span_hz)
        center = center if center is not None else self.ed_center.value()
        center = min(max(center, c.min_freq_hz + span / 2), c.max_freq_hz - span / 2)
        self._loading = True
        try:
            self.ed_center.setValue(center)
            self.ed_span.setValue(span)
            self.ed_start.setValue(center - span / 2)
            self.ed_stop.setValue(center + span / 2)
        finally:
            self._loading = False
        self._changed()

    def _on_freq_edit(self, _value: float) -> None:
        if self._loading:
            return
        sender = self.sender()
        if sender in (self.ed_start, self.ed_stop):
            start, stop = self.ed_start.value(), self.ed_stop.value()
            if stop <= start:
                stop = start + self.caps.min_span_hz
            self._set_freq(start=start, stop=stop)
        else:
            self._set_freq(center=self.ed_center.value(), span=self.ed_span.value())

    def _changed(self, *_args) -> None:
        if getattr(self, "_loading", False):
            return
        self._configure_later.trigger()

    async def _apply_settings(self) -> None:
        applied = await self.ctl.configure(self.settings_from_widgets())
        self._load_settings(applied)
        self.processor.reset()
        self.status.emit(f"{self.ctl.title}: RBW {format_freq(applied.rbw_hz)}, span {format_freq(applied.span_hz)}")

    async def apply(self, settings: AnalyzerSettings) -> None:
        """Load settings (e.g. from a session) and send them to the instrument."""
        self._load_settings(settings)
        self.chk_auto_rbw.setChecked(False)
        await self._apply_settings()

    def display_ref(self) -> float:
        """Top of the screen: the reference level referred to the DUT."""
        return self.sp_ref.value() + self.ctl.corrections.at(self.ed_center.value())

    def _on_corrections(self) -> None:
        self.processor.reset()
        if self.last_raw is not None and not self.btn_run.isChecked():
            self.last_raw = None  # a held single sweep was taken with the old corrections
        self._update_y_range()
        self.status.emit(f"{self.ctl.title}: corrections {self.ctl.corrections.describe()}")

    def _update_y_range(self) -> None:
        if hasattr(self, "corr_box"):
            self.corr_box.update_readout()
        ref = self.display_ref()
        self.plot.setYRange(ref - self.sp_range.value(), ref, padding=0)
        self._update_graticule()
        self.waterfall.set_levels(ref - self.sp_range.value(), ref)
        self._update_chips(self.ctl.settings)

    def _update_graticule(self) -> None:
        ref = self.display_ref()
        theme.graticule(self.plot, self.ed_start.value(), self.ed_stop.value(), ref - self.sp_range.value(), ref)

    def _on_trace_mode(self) -> None:
        self.processor.mode = TraceMode(self.cb_mode.currentData())
        self.processor.average_count = self.sp_avg.value()
        self.processor.reset()

    # ---- acquisition -------------------------------------------------------------------
    def _on_run_toggled(self, on: bool) -> None:
        if on:
            self.btn_run.setText("Stop")
            self.btn_run.setIcon(icon("stop"))  # checked buttons use the normal text colour
            self.led.set_state("busy")
            self.ctl.start_continuous(self._bridge.push, lambda e: self._bridge.error.emit(str(e)))
        else:
            self.btn_run.setText("Run")
            self.btn_run.setIcon(icon("play"))
            self.led.set_state("ok")
            self.ctl.stop_continuous()
            self.rate_label.setText("stopped")

    def start(self) -> None:
        self.btn_run.setChecked(True)

    def stop(self) -> None:
        self.btn_run.setChecked(False)

    def single(self) -> None:
        self.stop()
        tasks.run(self._single(), f"Sweep {self.ctl.title}")

    async def _single(self) -> None:
        trace = await self.ctl.sweep()
        self._show(trace)

    def _on_loop_error(self, message: str) -> None:
        self.btn_run.setChecked(False)
        tasks.errors.failed.emit(f"Sweeping {self.ctl.title}", message)

    def _on_trace(self) -> None:
        trace = self._bridge.take()
        if trace is not None:
            self._show(trace)

    def show_trace(self, trace: Trace) -> None:
        """Display a trace taken outside the view's own acquisition (e.g. by a generator sweep).
        The settings shown follow the controller, which the sweep has retuned."""
        s = self.ctl.settings
        if (abs(self.ed_center.value() - s.center_hz) > 1e-3 or abs(self.ed_span.value() - s.span_hz) > 1e-3
                or abs(self.sp_ref.value() - s.ref_level_dbm) > 1e-6):
            self._load_settings(s)
            self.chk_auto_rbw.blockSignals(True)  # no reconfigure: the sweep owns the analyzer now
            self.chk_auto_rbw.setChecked(False)
            self.chk_auto_rbw.blockSignals(False)
            self.processor.reset()
        self._show(trace)

    def _show(self, raw: Trace) -> None:
        now = time.monotonic()
        self._sweep_times = [t for t in self._sweep_times if now - t < 2.0] + [now]
        if self.btn_run.isChecked() and len(self._sweep_times) > 1:
            rate = (len(self._sweep_times) - 1) / (self._sweep_times[-1] - self._sweep_times[0] + 1e-9)
            self.rate_label.setText(f"{rate:.1f} sweeps/s · {len(raw)} pts")
        self.last_raw = raw
        trace = self.processor.process(raw)
        self.last_trace = trace
        f = trace.freqs_hz
        self.curve.setData(f, trace.max_dbm)
        if raw.min_dbm is not None and self.chk_show_min.isChecked():
            self.curve_min.setData(f, raw.min_dbm)
        vb = self.plot.getViewBox()
        (x0, x1), _ = vb.viewRange()
        if not self._zoom_pending and (abs(x0 - f[0]) > trace.bin_hz or abs(x1 - f[-1]) > trace.bin_hz):
            self.plot.setXRange(f[0], f[-1], padding=0)
        self.overload_text.setVisible(raw.overload)
        if raw.overload:
            self.overload_text.setPos(f[0], self.display_ref())
        if self.chk_track.isChecked():
            peaks = find_peaks(trace, 1)
            if peaks:
                self.markers[self.active_marker] = peaks[0].freq_hz
        self._update_markers()
        self._update_measurement()
        if self.waterfall.isVisible():
            self.waterfall.add(trace)
        if self.limit is not None:
            self._update_limit()

    # ---- markers -----------------------------------------------------------------------
    def _peaks(self, count: int = 8) -> list[Peak]:
        return find_peaks(self.last_trace, count) if self.last_trace is not None else []

    def peak_search(self) -> None:
        peaks = self._peaks(1)
        if peaks:
            self.markers[self.active_marker] = peaks[0].freq_hz
            self._update_markers()

    def next_peak(self) -> None:
        current = self.markers[self.active_marker]
        peaks = self._peaks(16)
        if not peaks:
            return
        if current is None:
            self.markers[self.active_marker] = peaks[0].freq_hz
        else:
            cur_level = level_at(self.last_trace, current)
            lower = [p for p in peaks if p.level_dbm < cur_level - 1e-6 and abs(p.freq_hz - current) > self.last_trace.bin_hz]
            if lower:
                self.markers[self.active_marker] = lower[0].freq_hz
        self._update_markers()

    def mark_peaks(self) -> None:
        peaks = self._peaks(4)
        self.markers = [p.freq_hz for p in peaks] + [None] * (4 - len(peaks))
        self._update_markers()

    def _marker_off(self) -> None:
        self.markers[self.active_marker] = None
        self._update_markers()

    # ---- zoom ---------------------------------------------------------------------------
    def _on_plot_zoom(self, *_args) -> None:
        """The user dragged a box or scrolled: retune once they stop."""
        if not self._zoom_pending:
            self._zoom_stack.append((self.ed_start.value(), self.ed_stop.value()))
            del self._zoom_stack[:-20]
        self._zoom_pending = True
        self._zoom_timer.start()

    def _apply_plot_zoom(self) -> None:
        (x0, x1), _ = self.plot.getViewBox().viewRange()
        self._zoom_pending = False
        lo, hi = max(x0, self.caps.min_freq_hz), min(x1, self.caps.max_freq_hz)
        if hi - lo < self.caps.min_span_hz:
            c = (lo + hi) / 2
            lo, hi = c - self.caps.min_span_hz / 2, c + self.caps.min_span_hz / 2
        self._set_freq(start=lo, stop=hi)

    def zoom_back(self) -> None:
        """Back to the frequency range before the last plot zoom."""
        self._zoom_timer.stop()
        self._zoom_pending = False
        if self._zoom_stack:
            start, stop = self._zoom_stack.pop()
            self._set_freq(start=start, stop=stop)

    def _on_plot_click(self, event) -> None:
        if event.button() == Qt.LeftButton and event.double():
            self.zoom_back()
            return
        if self.last_trace is None or event.button() != Qt.LeftButton:
            return
        pos = self.plot.getViewBox().mapSceneToView(event.scenePos())
        t = self.last_trace
        if t.start_hz <= pos.x() <= t.stop_hz:
            # Snap to the local maximum near the click so markers land on signals.
            i = int(round((pos.x() - t.start_hz) / t.bin_hz))
            w = max(2, len(t) // 200)
            lo, hi = max(0, i - w), min(len(t), i + w + 1)
            j = lo + int(np.argmax(t.max_dbm[lo:hi]))
            self.markers[self.active_marker] = t.start_hz + j * t.bin_hz
            self._update_markers()

    def _zoom_to_marker(self) -> None:
        if self.markers[0] is not None:
            self._set_freq(center=self.markers[0], span=max(self.ed_span.value() / 10, self.caps.min_span_hz))

    def marker_values(self) -> list[tuple[float, float]]:
        if self.last_trace is None:
            return []
        return [(f, level_at(self.last_trace, f)) for f in self.markers if f is not None]

    def _update_markers(self) -> None:
        t = self.last_trace
        rows = []
        for i, ((dot, label), f) in enumerate(zip(self.marker_items, self.markers)):
            visible = f is not None and t is not None and t.start_hz <= f <= t.stop_hz
            dot.setVisible(visible)
            label.setVisible(visible)
            if not visible:
                self._set_marker_row(i, "", "")
                continue
            lvl = level_at(t, f)
            dot.setData([f], [lvl])
            label.setText(f"M{i + 1}")
            label.setPos(f, lvl)
            m1 = self.markers[0]
            if i > 0 and self.chk_delta.isChecked() and m1 is not None and t.start_hz <= m1 <= t.stop_hz:
                df, dl = f - m1, lvl - level_at(t, m1)
                sign = "+" if df >= 0 else "−"
                ftxt, ltxt = f"Δ {sign}{format_freq(abs(df))}", f"Δ {dl:+.2f} dB"
            else:
                ftxt, ltxt = format_freq(f), f"{lvl:.2f} dBm"
            self._set_marker_row(i, ftxt, ltxt)
            rows.append(f'<span style="color:{MARKER_COLORS()[i]}">M{i + 1}</span> {ftxt}  {ltxt}')
        if t is not None:
            peak = float(np.max(t.max_dbm))
            info = f"Peak {peak:.1f} dBm"
            if self.processor.mode != TraceMode.CLEAR_WRITE:
                info += f" · {self.processor.mode.value.replace('_', ' ')} ({self.processor.count})"
            self.readout.setText(" &nbsp; | &nbsp; ".join([info] + rows))

    def _set_marker_row(self, i: int, freq: str, level: str) -> None:
        for col, text in enumerate((f"M{i + 1}", freq, level)):
            item = QTableWidgetItem(text)
            if col == 0:
                item.setForeground(pg.mkColor(MARKER_COLORS()[i]))
            self.marker_table.setItem(i, col, item)

    def _update_measurement(self) -> None:
        mode = self.cb_measure.currentData()
        t = self.last_trace
        self.ch_region.setVisible(mode == "chpow" and t is not None)
        self.ed_ch_bw.setEnabled(mode == "chpow")
        self.sp_harm.setEnabled(mode == "harm")
        if not mode or t is None:
            self.lbl_chpow.setText("—")
            return
        if mode == "chpow":
            center = self.markers[0] if self.markers[0] is not None else self.ed_center.value()
            bw = self.ed_ch_bw.value()
            self.ch_region.setRegion((center - bw / 2, center + bw / 2))
            try:
                p = channel_power_dbm(t, center, bw)
                obw, _, _ = occupied_bandwidth(t)
                self.lbl_chpow.setText(f"{p:.2f} dBm in {format_freq(bw)}\n99 % OBW {format_freq(obw, 5)}")
            except ValueError as exc:
                self.lbl_chpow.setText(str(exc))
            return
        f0 = self.markers[0]
        if f0 is None:
            peaks = find_peaks(t, 1)
            f0 = peaks[0].freq_hz if peaks else None
        if not f0:
            self.lbl_chpow.setText("No fundamental: place M1 or run a sweep")
            return
        hs = harmonics_from_trace(t, f0, self.sp_harm.value())
        lines = [f"H1 {format_freq(hs[0].freq_hz)}  {hs[0].level_dbm:.2f} dBm"] if hs else []
        lines += [f"H{h.order} {format_freq(h.freq_hz)}  {h.dbc:.1f} dBc" for h in hs[1:]]
        if len(hs) < self.sp_harm.value():
            lines.append(f"(H{len(hs) + 1}+ outside the span: widen it to {format_freq(self.sp_harm.value() * f0 * 1.05)})")
        self.lbl_chpow.setText("\n".join(lines))

    # ---- session state -----------------------------------------------------------------
    def view_state(self) -> dict:
        """Display and analysis settings that are not instrument settings (for sessions)."""
        tv = self.time_view
        return {
            "display_range_db": self.sp_range.value(),
            "show_min": self.chk_show_min.isChecked(),
            "waterfall": self.chk_waterfall.isChecked(),
            "markers": list(self.markers),
            "marker_delta": self.chk_delta.isChecked(),
            "measure": self.cb_measure.currentData(),
            "channel_bw_hz": self.ed_ch_bw.value(),
            "harmonics": self.sp_harm.value(),
            "limit": {"mode": self.cb_limit.currentData(), "text": self.ed_limit.toPlainText()},
            "time": {"center_hz": tv.ed_center.value(), "rate_hz": tv.cb_rate.currentData(),
                     "length_s": tv.ed_len.value(), "ref_dbm": tv.sp_ref.value()},
        }

    def restore_view_state(self, d: dict) -> None:
        if not d:
            return
        if "display_range_db" in d:
            self.sp_range.setValue(int(d["display_range_db"]))
        self.chk_show_min.setChecked(bool(d.get("show_min", False)))
        self.chk_waterfall.setChecked(bool(d.get("waterfall", False)))
        markers = list(d.get("markers") or [])[:4]
        self.markers = [None if m is None else float(m) for m in markers] + [None] * (4 - len(markers))
        self.chk_delta.setChecked(bool(d.get("marker_delta", False)))
        if "channel_bw_hz" in d:
            self.ed_ch_bw.setValue(float(d["channel_bw_hz"]))
        if "harmonics" in d:
            self.sp_harm.setValue(int(d["harmonics"]))
        self.cb_measure.setCurrentIndex(max(0, self.cb_measure.findData(d.get("measure", ""))))
        lim = d.get("limit") or {}
        if "text" in lim:
            self.ed_limit.setPlainText(lim["text"])
        self.cb_limit.setCurrentIndex(max(0, self.cb_limit.findData(lim.get("mode", ""))))
        t = d.get("time") or {}
        tv = self.time_view
        if "center_hz" in t:
            tv.ed_center.setValue(float(t["center_hz"]))
        if t.get("rate_hz") is not None:
            tv.cb_rate.setCurrentIndex(max(0, tv.cb_rate.findData(float(t["rate_hz"]))))
        if "length_s" in t:
            tv.ed_len.setValue(float(t["length_s"]))
        if "ref_dbm" in t:
            tv.sp_ref.setValue(float(t["ref_dbm"]))
        self._update_markers()

    # ---- export ------------------------------------------------------------------------
    def export_csv(self, path: str | None = None) -> Path | None:
        if self.last_trace is None:
            raise RuntimeError("No trace yet: run a sweep first")
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, "Export trace as CSV", "trace.csv", "CSV (*.csv)")
            if not path:
                return None
        meta = {"settings": self.ctl.settings.to_dict(), "trace_mode": self.processor.mode.value,
                "markers": [{"freq_hz": f, "level_dbm": l} for f, l in self.marker_values()],
                "corrections": self.ctl.corrections.to_dict() if self.ctl.corrections.active else None}
        extra = {}
        if self.last_raw is not None and self.processor.mode != TraceMode.CLEAR_WRITE:
            extra["raw_dbm"] = self.last_raw.max_dbm
        out = export.save_trace_csv(self.last_trace, path, meta, extra)
        log.info("Saved %s", out)
        return out

    def export_image(self, path: str | None = None) -> Path | None:
        if self.last_trace is None:
            raise RuntimeError("No trace yet: run a sweep first")
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, "Export plot", "spectrum.png",
                                                  "PNG image (*.png);;JPEG image (*.jpg *.jpeg)")
            if not path:
                return None
            if not Path(path).suffix:
                path += ".png"
        notes = []
        if self.processor.mode != TraceMode.CLEAR_WRITE:
            notes.append(f"{self.processor.mode.value.replace('_', ' ')} ×{self.processor.count}")
        if self.cb_measure.currentData() and self.lbl_chpow.text() != "—":
            notes.append(self.lbl_chpow.text().replace("\n", " · "))
        out = export.save_trace_image(self.last_trace, path, ref_level_dbm=self.display_ref(),
                                      range_db=self.sp_range.value(), markers=self.marker_values(),
                                      notes=notes)
        log.info("Saved %s", out)
        return out

    def save_screenshot(self, path: str) -> None:
        self.plot.grab().save(path)
