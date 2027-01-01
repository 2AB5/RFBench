"""Time-domain view of an analyzer: IQ capture, pulse measurements, IQ recording."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QScrollArea,
    QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..core import iqfile, pulse
from ..core.controllers import AnalyzerController
from ..instruments.base import IQCapture
from ..units import format_freq
from . import tasks, theme
from .components import PlotMessage, Section, TimeEdit, button, format_seconds, label, restyle
from .widgets import FreqEdit, level_spin

log = logging.getLogger(__name__)

RATES = (40e6, 20e6, 10e6, 5e6, 2.5e6, 1.25e6, 625e3, 312.5e3, 156.25e3)
MAX_SAMPLES = 8_000_000
DISPLAY_POINTS = 6000


def _fmt_s(v: float | None) -> str:
    return "—" if v is None else format_seconds(float(f"{v:.4g}"))


def _envelope(t: np.ndarray, p_dbm: np.ndarray, points: int = DISPLAY_POINTS) -> tuple[np.ndarray, np.ndarray]:
    """Peak-preserving decimation for display (keeps short pulses visible)."""
    n = len(p_dbm)
    if n <= points * 2:
        return t, p_dbm
    k = n // points
    m = (n // k) * k
    blocks = p_dbm[:m].reshape(-1, k)
    return t[:m:k], blocks.max(axis=1)  # peak per bucket: pulses stay visible, noise stays thin


#: Pulse table columns: (attribute, header, format).
PULSE_COLUMNS = (
    ("index", "#", "int"), ("start_s", "Start", "s"), ("width_s", "Width", "s"), ("pri_s", "PRI", "s"),
    ("peak_dbm", "Peak", "dbm"), ("top_dbm", "Top", "dbm"), ("on_power_dbm", "On power", "dbm"),
    ("rise_s", "Rise", "s"), ("fall_s", "Fall", "s"), ("overshoot_pct", "Overshoot", "pct"),
    ("droop_pct", "Droop", "pct"), ("ripple_pct", "Ripple", "pct"), ("freq_offset_hz", "Freq offset", "hz"),
    ("chirp_bw_hz", "Chirp BW", "hz"), ("modulation", "Modulation", "str"),
)


def _fmt_hz(v: float) -> str:
    sign = "−" if v < 0 else "+"
    return f"{sign}{format_freq(abs(v))}"


def _cell(v, kind: str) -> str:
    if v is None:
        return "—"
    if kind == "int":
        return str(v)
    if kind == "str":
        return v or "—"
    if kind == "s":
        return _fmt_s(v)
    if kind == "dbm":
        return f"{v:.2f} dBm"
    if kind == "db":
        return f"{v:.2f} dB"
    if kind == "pct":
        return f"{v:.2f} %"
    if kind == "hz":
        return _fmt_hz(v)
    return str(v)


class TimeView(QWidget):
    """Captures IQ from the analyzer and shows the power envelope and pulse measurements."""

    status = Signal(str)

    def __init__(self, controller: AnalyzerController, parent=None):
        super().__init__(parent)
        self.ctl = controller
        #: Set by the main window: returns the connected generator controllers.
        self.generators: Callable[[], list] = lambda: []
        self.capture: IQCapture | None = None
        self.report: pulse.PulseReport | None = None
        self._repeat = False
        self._busy = False
        self._build()

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        p = theme.current()
        self.plot = pg.PlotWidget()
        theme.style_plot(self.plot, x_label="Time", x_units="s", y_label="Power", y_units="dBm")
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        self.plot.setMouseEnabled(x=True, y=False)
        self.curve = self.plot.plot(pen=pg.mkPen(p.trace, width=1))
        self.thr_line = pg.InfiniteLine(angle=0, pen=pg.mkPen(p.text_faint, width=1, style=Qt.DashLine))
        self.plot.addItem(self.thr_line)
        self.empty = PlotMessage(self.plot, "Capture to see the signal in time.")
        self.empty.show_message()
        self.plot.setXRange(0, 1, padding=0)
        self.plot.setYRange(-100, 0, padding=0)
        sel = pg.mkColor(p.accent)
        sel.setAlpha(45)
        self.sel_region = pg.LinearRegionItem(brush=pg.mkBrush(sel), movable=False)
        self.sel_region.setVisible(False)
        self.plot.addItem(self.sel_region)
        gate = pg.mkColor(p.success)
        gate.setAlpha(40)
        self.gate_region = pg.LinearRegionItem(brush=pg.mkBrush(gate), pen=pg.mkPen(p.success))
        self.gate_region.setVisible(False)
        self.gate_region.sigRegionChangeFinished.connect(self._gate_dragged)
        self.plot.addItem(self.gate_region)
        self.plot.scene().sigMouseClicked.connect(self._on_plot_click)

        # Lower area: pulse table, statistics, and a zoom on the selected pulse.
        self.table = QTableWidget(0, len(PULSE_COLUMNS))
        self.table.setHorizontalHeaderLabels([c[1] for c in PULSE_COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_row)
        self.stats_table = QTableWidget(0, 6)
        self.stats_table.setHorizontalHeaderLabels(["Metric", "Mean", "Std dev", "Min", "Max", "Pulses"])
        self.stats_table.verticalHeader().setVisible(False)
        self.stats_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.stats_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.zoom = pg.PlotWidget()
        theme.style_plot(self.zoom, x_label="Time from pulse start", x_units="s", y_label="Amplitude", y_units="%")
        self.zoom.setMouseEnabled(x=False, y=False)
        self.zoom_curve = self.zoom.plot(pen=pg.mkPen(p.trace, width=1.3))
        self.ref_lines = [pg.InfiniteLine(angle=0, pen=pg.mkPen(p.text_faint, width=1, style=Qt.DotLine),
                                          label=f"{v} %", labelOpts={"color": p.text_faint, "position": 0.97})
                          for v in (10, 50, 90)]
        for line in self.ref_lines:
            self.zoom.addItem(line)
        self.freq = pg.PlotWidget()
        theme.style_plot(self.freq, x_label="Time from pulse start", x_units="s", y_label="Frequency offset",
                         y_units="Hz")
        self.freq.setMouseEnabled(x=False, y=False)
        self.freq_curve = self.freq.plot(pen=pg.mkPen(p.trace_2, width=1.2))
        self.zoom_msg = PlotMessage(self.zoom, "The selected pulse, 0–100 % of its top level")
        self.freq_msg = PlotMessage(self.freq, "Frequency during the selected pulse")
        self._show_pulse_placeholders(True)
        zoom_box = QWidget()
        zl = QHBoxLayout(zoom_box)
        zl.setContentsMargins(0, 0, 0, 0)
        zl.setSpacing(1)
        zl.addWidget(self.zoom, 1)
        zl.addWidget(self.freq, 1)
        self.lower = QTabWidget()
        self.lower.setDocumentMode(True)
        self.lower.addTab(zoom_box, "Selected pulse")
        self.lower.addTab(self.table, "Pulse table")
        self.lower.addTab(self.stats_table, "Statistics")
        self.selected = 0

        head = QHBoxLayout()
        head.setContentsMargins(10, 6, 10, 4)
        self.lbl_left = label("", "annot")
        self.lbl_right = label("", "annot")
        head.addWidget(self.lbl_left)
        head.addStretch(1)
        head.addWidget(self.lbl_right)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        lv.addLayout(head)
        vsplit = QSplitter(Qt.Vertical)
        vsplit.setHandleWidth(1)
        vsplit.addWidget(self.plot)
        vsplit.addWidget(self.lower)
        vsplit.setSizes([520, 300])
        lv.addWidget(vsplit, 1)

        inspector = QWidget()
        inspector.setObjectName("Inspector")
        iv = QVBoxLayout(inspector)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(0)
        iv.addWidget(self._capture_box())
        iv.addWidget(self._results_box())
        iv.addWidget(self._settings_box())
        iv.addWidget(self._gate_box())
        iv.addWidget(self._record_box())
        iv.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("Inspector")
        scroll.setWidget(inspector)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(400)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(left)
        split.addWidget(scroll)
        split.setStretchFactor(0, 1)
        split.setSizes([860, 400])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)

    def _capture_box(self) -> Section:
        box = Section("Capture")
        c = self.ctl.capabilities
        self.ed_center = FreqEdit(self.ctl.settings.center_hz, minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.cb_rate = QComboBox()
        for r in RATES:
            if r <= c.max_iq_rate_hz * 1.0001:
                self.cb_rate.addItem(f"{format_freq(r)}/s  (BW {format_freq(0.8 * r)})", r)
        self.cb_rate.setCurrentIndex(max(0, self.cb_rate.findData(10e6)))
        self.ed_len = TimeEdit(5e-3, minimum=10e-6, maximum=10.0)
        self.sp_ref = level_spin(self.ctl.settings.ref_level_dbm, -130, 20, 1.0, decimals=1)
        box.row("Center", self.ed_center)
        box.row("Sample rate", self.cb_rate)
        box.row("Length", self.ed_len)
        box.row("Reference", self.sp_ref)
        row = QHBoxLayout()
        self.btn_capture = button("Capture", icon_name="step", variant="primary", on_click=self.capture_once)
        self.btn_repeat = button("Repeat", icon_name="play", checkable=True,
                                 tooltip="Capture again as soon as each capture is analysed")
        self.btn_repeat.toggled.connect(self._on_repeat)
        row.addWidget(self.btn_capture, 1)
        row.addWidget(self.btn_repeat, 1)
        box.add(self._wrap(row))
        self.btn_follow = button("Match the generator", on_click=self.follow_generator,
                                 tooltip="Set centre, reference, sample rate and length from the connected "
                                         "generator's frequency, level and pulse settings")
        box.add(self.btn_follow)
        if not self.ctl.can_capture_iq:
            box.add(label("This analyzer cannot capture IQ.", "warning"))
            self.btn_capture.setEnabled(False)
            self.btn_repeat.setEnabled(False)
        return box

    @staticmethod
    def _wrap(layout) -> QWidget:
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        return w

    def _results_box(self) -> Section:
        box = Section("Pulse measurements")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(3)
        self.values: dict[str, QLabel] = {}
        self.compare: dict[str, QLabel] = {}
        rows = (("count", "Pulses"), ("width", "Width"), ("period", "PRI"), ("prf", "PRF"),
                ("duty", "Duty cycle"), ("peak", "Peak power"), ("on", "On power"), ("avg", "Average power"),
                ("rise", "Rise time"), ("fall", "Fall time"), ("overshoot", "Overshoot"), ("droop", "Droop"),
                ("freq", "Frequency offset"), ("mod", "Modulation"))
        grid.addWidget(label("Measured", "faint"), 0, 1)
        grid.addWidget(label("Set", "faint"), 0, 2)
        for i, (key, text) in enumerate(rows, 1):
            grid.addWidget(label(text, "muted"), i, 0)
            v = label("—", "value")
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.values[key] = v
            grid.addWidget(v, i, 1)
            cmp_ = label("", "faint")
            self.compare[key] = cmp_
            grid.addWidget(cmp_, i, 2)
        box.add(self._wrap(grid))
        self.lbl_note = label("", "faint", wrap=True)
        box.add(self.lbl_note)
        return box

    def _settings_box(self) -> Section:
        box = Section("Analysis settings", expanded=False)

        def spin(lo, hi, val, suffix, tip="", dec=1):
            sb = QDoubleSpinBox()
            sb.setRange(lo, hi)
            sb.setDecimals(dec)
            sb.setValue(val)
            sb.setSuffix(suffix)
            sb.setToolTip(tip)
            sb.setKeyboardTracking(False)
            sb.valueChanged.connect(lambda _: self._analyze())
            return sb

        self.cb_detect = QComboBox()
        self.cb_detect.addItem("Relative to peak", "rel")
        self.cb_detect.addItem("Absolute level", "abs")
        self.cb_detect.currentIndexChanged.connect(self._detect_mode)
        self.sp_thr = spin(-60, -0.5, -6.0, " dB", "A pulse is where the power is above this, relative to the peak "
                                                  "power (-6 dB = half the peak amplitude)")
        self.sp_abs = spin(-150, 30, -50.0, " dBm", "A pulse is where the power is above this level")
        self.sp_abs.setVisible(False)
        self.sp_width = spin(1, 99, 50, " %", "Pulse width is measured where the amplitude crosses this share of "
                                            "the way from base to top (IEEE 181 mesial level: 50 %)", 0)
        self.sp_rlo = spin(1, 49, 10, " %", "Rise / fall times start (end) at this amplitude level", 0)
        self.sp_rhi = spin(51, 99, 90, " %", "Rise / fall times end (start) at this amplitude level", 0)
        self.ed_dropout = TimeEdit(0.0, minimum=0.0, maximum=1.0)
        self.ed_dropout.setToolTip("A dip below the detection level shorter than this does not end the pulse")
        self.ed_dropout.valueChanged.connect(lambda _: self._analyze())
        self.ed_minw = TimeEdit(0.0, minimum=0.0, maximum=10.0)
        self.ed_minw.setToolTip("Discard pulses narrower than this (0 = keep all)")
        self.ed_minw.valueChanged.connect(lambda _: self._analyze())
        self.ed_maxw = TimeEdit(0.0, minimum=0.0, maximum=10.0)
        self.ed_maxw.setToolTip("Discard pulses wider than this (0 = no limit)")
        self.ed_maxw.valueChanged.connect(lambda _: self._analyze())
        self.chk_intra = QCheckBox("Frequency, chirp and phase code")
        self.chk_intra.setChecked(True)
        self.chk_intra.toggled.connect(lambda _: self._analyze())
        box.row("Detect", self.cb_detect)
        box.row("Threshold", self.sp_thr)
        box.row("Level", self.sp_abs)
        box.form.labelForField(self.sp_abs).setVisible(False)
        box.row("Width at", self.sp_width)
        box.row("Rise / fall low", self.sp_rlo)
        box.row("Rise / fall high", self.sp_rhi)
        box.row("Ignore dropouts", self.ed_dropout)
        box.row("Min width", self.ed_minw)
        box.row("Max width", self.ed_maxw)
        box.add(self.chk_intra)
        self.settings_box = box
        return box

    def _detect_mode(self) -> None:
        absolute = self.cb_detect.currentData() == "abs"
        f = self.settings_box.form
        self.sp_thr.setVisible(not absolute)
        f.labelForField(self.sp_thr).setVisible(not absolute)
        self.sp_abs.setVisible(absolute)
        f.labelForField(self.sp_abs).setVisible(absolute)
        self._analyze()

    def pulse_settings(self) -> pulse.PulseSettings:
        maxw = self.ed_maxw.value()
        return pulse.PulseSettings(
            threshold_db=self.sp_thr.value(),
            threshold_dbm=self.sp_abs.value() if self.cb_detect.currentData() == "abs" else None,
            width_pct=self.sp_width.value(), rise_low_pct=self.sp_rlo.value(), rise_high_pct=self.sp_rhi.value(),
            ignore_dropout_s=self.ed_dropout.value(), min_width_s=self.ed_minw.value(),
            max_width_s=maxw if maxw > 0 else float("inf"), intrapulse=self.chk_intra.isChecked())

    def _gate_box(self) -> Section:
        box = Section("Gated power", expanded=False)
        self.chk_gate = QCheckBox("Measure inside a time gate")
        self.chk_gate.setToolTip("Average power over a window you choose (drag its edges on the plot). "
                                 "Without a gate the average covers the whole capture.")
        self.chk_gate.toggled.connect(self._gate_toggled)
        self.ed_gstart = TimeEdit(0.0, minimum=0.0, maximum=10.0)
        self.ed_glen = TimeEdit(1e-6, minimum=1e-9, maximum=10.0)
        self.ed_gstart.valueChanged.connect(lambda _: self._gate_from_fields())
        self.ed_glen.valueChanged.connect(lambda _: self._gate_from_fields())
        fit = button("Fit to pulse (10-90 %)", on_click=self.gate_to_pulse,
                     tooltip="Gate from 10 % to 90 % of the selected pulse's width: the on-pulse power")
        self.lbl_gate = label("—", "value")
        self.lbl_gate.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.add(self.chk_gate)
        box.row("Start", self.ed_gstart)
        box.row("Length", self.ed_glen)
        box.add(fit)
        box.add(self.lbl_gate)
        return box

    def _gate_toggled(self, on: bool) -> None:
        self.gate_region.setVisible(on)
        if on and self.capture is not None and self.ed_glen.value() <= 1e-9:
            self.gate_to_pulse()
        self._update_gate()

    def gate_to_pulse(self) -> None:
        rep = self.report
        if rep is None or not rep.pulses:
            return
        p = rep.pulses[min(self.selected, len(rep.pulses) - 1)]
        self.ed_gstart.setValue(p.start_s + 0.1 * p.width_s)
        self.ed_glen.setValue(0.8 * p.width_s)
        if not self.chk_gate.isChecked():
            self.chk_gate.setChecked(True)
        self._gate_from_fields()

    def _gate_from_fields(self) -> None:
        a = self.ed_gstart.value()
        self.gate_region.blockSignals(True)
        self.gate_region.setRegion((a, a + self.ed_glen.value()))
        self.gate_region.blockSignals(False)
        self._update_gate()

    def _gate_dragged(self) -> None:
        a, b = self.gate_region.getRegion()
        self.ed_gstart.setValue(max(0.0, a))
        self.ed_glen.setValue(max(b - a, 1e-9))
        self._update_gate()

    def _update_gate(self) -> None:
        cap = self.capture
        if cap is None or not self.chk_gate.isChecked():
            self.lbl_gate.setText("—" if cap is None else f"Whole capture: {self.report.average_dbm:.2f} dBm"
                                  if self.report else "—")
            return
        fs = cap.sample_rate_hz
        i0 = int(max(0, round(self.ed_gstart.value() * fs)))
        i1 = int(min(len(cap.iq), round((self.ed_gstart.value() + self.ed_glen.value()) * fs)))
        if i1 <= i0:
            self.lbl_gate.setText("The gate is outside the capture")
            return
        pw = np.abs(cap.iq[i0:i1].astype(np.complex128)) ** 2
        on_s = 0.0
        if self.report is not None:
            a, b = i0 / fs, i1 / fs
            on_s = sum(max(0.0, min(b, p.stop_s) - max(a, p.start_s)) for p in self.report.pulses)
        self.lbl_gate.setText(f"Average {10 * np.log10(pw.mean() + 1e-20):.2f} dBm\n"
                              f"Peak {10 * np.log10(pw.max() + 1e-20):.2f} dBm\n"
                              f"On time in gate {_fmt_s(on_s)} of {_fmt_s((i1 - i0) / fs)}")

    def _record_box(self) -> Section:
        box = Section("Recording")
        row = QHBoxLayout()
        self.btn_save = button("Save capture…", icon_name="save", on_click=self.save_capture,
                               tooltip="SigMF (sample rate, frequency and level kept), WAV or NumPy")
        self.btn_save.setEnabled(False)
        btn_open = button("Open recording…", icon_name="folder", on_click=self.open_recording,
                          tooltip="Analyse an IQ file instead of a live capture")
        row.addWidget(self.btn_save)
        row.addWidget(btn_open)
        box.add(self._wrap(row))
        box.add(label("To play a recording on a generator, choose Waveform → IQ file in the generator's "
                      "Signal tab.", "faint", wrap=True))
        return box

    # ---- actions --------------------------------------------------------------------------
    def follow_generator(self) -> None:
        gens = self.generators()
        if not gens:
            self.status.emit("No generator connected")
            return
        g = gens[0]
        st = g.driver.state
        self.ed_center.setValue(st.frequency_hz)
        self.sp_ref.setValue(min(20.0, round(st.level_dbm + 5)))
        if st.pulse_enabled and st.pulse_period_s > 0:
            # At least ~20 periods, with enough samples per pulse to see the edges.
            self.ed_len.setValue(min(max(20 * st.pulse_period_s, 1e-3), 1.0))
            need = 100 / max(st.pulse_on_s, 1e-9)  # ~100 samples per pulse
            for i in range(self.cb_rate.count() - 1, -1, -1):
                if self.cb_rate.itemData(i) >= need or i == 0:
                    rate_ok = self.cb_rate.itemData(i) * self.ed_len.value() <= MAX_SAMPLES
                    if rate_ok or i == 0:
                        self.cb_rate.setCurrentIndex(i)
                        break
        self.status.emit(f"Tuned to {g.title}: {format_freq(st.frequency_hz)}")

    def _on_repeat(self, on: bool) -> None:
        self._repeat = on
        if on and not self._busy:
            self.capture_once()

    def stop(self) -> None:
        self.btn_repeat.setChecked(False)

    def capture_once(self) -> None:
        if self._busy:
            return
        rate = float(self.cb_rate.currentData())
        n = int(min(self.ed_len.value() * rate, MAX_SAMPLES))
        self._busy = True
        self.btn_capture.setEnabled(False)

        async def go():
            try:
                return await self.ctl.capture_iq(self.ed_center.value(), rate, n, ref_level_dbm=self.sp_ref.value())
            finally:
                self._busy = False
                self.btn_capture.setEnabled(True)

        def done(cap: IQCapture) -> None:
            self.show_capture(cap)
            if self._repeat and self.isVisible():
                self.capture_once()

        task = tasks.run(go(), f"Capture IQ on {self.ctl.title}", on_done=done)
        task.add_done_callback(lambda t: (not t.cancelled() and t.exception() is not None)
                               and self.btn_repeat.setChecked(False))

    def show_capture(self, cap: IQCapture) -> None:
        self.capture = cap
        self.btn_save.setEnabled(True)
        self.empty.clear()
        self._analyze()

    def _analyze(self) -> None:
        cap = self.capture
        if cap is None:
            return
        p_dbm = cap.power_dbm()
        t = cap.times_s
        tt, pp = _envelope(t, p_dbm)
        self.curve.setData(tt, pp)
        rep = pulse.analyze(cap, settings=self.pulse_settings())
        self.report = rep
        top = np.ceil((rep.peak_dbm + 5) / 10) * 10
        self.plot.setYRange(top - 100, top, padding=0)
        theme.graticule(self.plot, 0, cap.duration_s, top - 100, top)
        self.plot.setXRange(0, cap.duration_s, padding=0)
        self.thr_line.setPos(rep.threshold_dbm)
        self.lbl_left.setText(f"{format_freq(cap.center_hz)} · {format_freq(cap.sample_rate_hz)}/s · "
                              f"{format_seconds(cap.duration_s)}")
        self.lbl_right.setText(f"{cap.source} · {time.strftime('%H:%M:%S', time.localtime(cap.timestamp))}"
                               + (" · SAMPLE LOSS" if cap.sample_loss else ""))
        v = self.values
        v["count"].setText(str(rep.count))
        v["width"].setText(_fmt_s(rep.width_s))
        v["period"].setText(_fmt_s(rep.period_s))
        v["prf"].setText("—" if rep.prf_hz is None else f"{format_freq(rep.prf_hz)}")
        v["duty"].setText("—" if rep.duty_cycle is None else f"{rep.duty_cycle * 100:.2f} %")
        v["peak"].setText(f"{rep.peak_dbm:.2f} dBm")
        v["on"].setText("—" if rep.on_power_dbm is None else f"{rep.on_power_dbm:.2f} dBm")
        v["avg"].setText(f"{rep.average_dbm:.2f} dBm")
        one = 1 / cap.sample_rate_hz
        for key, val in (("rise", rep.rise_s), ("fall", rep.fall_s)):
            v[key].setText(f"< {_fmt_s(one)}" if val is not None and val < one else _fmt_s(val))
        st = rep.stats()
        v["overshoot"].setText(f"{st['overshoot_pct'].mean:.1f} %" if "overshoot_pct" in st else "—")
        v["droop"].setText(f"{st['droop_pct'].mean:.1f} %" if "droop_pct" in st else "—")
        v["freq"].setText(_fmt_hz(st["freq_offset_hz"].mean) if "freq_offset_hz" in st else "—")
        mod = rep.modulation
        if mod == "LFM" and "chirp_bw_hz" in st:
            mod += f", {format_freq(st['chirp_bw_hz'].mean)} chirp"
        v["mod"].setText(mod or "—")
        self._compare(rep)
        self._fill_tables(rep)
        self.selected = min(self.selected, max(rep.count - 1, 0))
        first_full = next((i for i, x in enumerate(rep.pulses) if not x.partial), 0)
        self._select(self.selected if self.selected else first_full)
        self._update_gate()
        if rep.count == 0:
            note = "No pulses: the signal is continuous or below the threshold."
            if rep.discarded:
                note = f"{rep.discarded} pulses were outside the min / max width."
        elif rep.duty_cycle is None:
            note = "Fewer than two complete pulses: capture longer to measure the period."
        else:
            note = ""
        fs = cap.sample_rate_hz
        if rep.rise_s is not None and rep.rise_s < 3 / fs:
            note += (" " if note else "") + (f"Edges are faster than the sample rate resolves "
                                             f"({format_seconds(1 / fs)} per sample): rise/fall are upper limits.")
        self.lbl_note.setText(note)
        self.status.emit(f"{self.ctl.title}: {rep.count} pulses" +
                         (f", duty {rep.duty_cycle * 100:.2f} %" if rep.duty_cycle is not None else ""))

    def _fill_tables(self, rep: pulse.PulseReport) -> None:
        self.table.setRowCount(0)
        rows = rep.pulses[:2000]
        self.table.setRowCount(len(rows))
        for r, pu in enumerate(rows):
            for c, (attr, _hdr, kind) in enumerate(PULSE_COLUMNS):
                val = getattr(pu, attr)
                item = QTableWidgetItem(_cell(val, kind) + (" *" if attr == "index" and pu.partial else ""))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if pu.partial:
                    item.setForeground(pg.mkColor(theme.current().text_faint))
                    item.setToolTip("Cut by the start or end of the capture: not in the statistics")
                self.table.setItem(r, c, item)
        self.stats_table.setRowCount(0)
        st = rep.stats()
        for attr, lbl, unit in pulse.METRICS:
            s_ = st.get(attr)
            if s_ is None:
                continue
            r = self.stats_table.rowCount()
            self.stats_table.insertRow(r)
            kind = {"s": "s", "dBm": "dbm", "%": "pct", "Hz": "hz"}[unit]
            for c, text in enumerate((lbl, _cell(s_.mean, kind), _cell(s_.std, kind if kind != "dbm" else "db"),
                                      _cell(s_.minimum, kind), _cell(s_.maximum, kind), str(s_.count))):
                item = QTableWidgetItem(text)
                if c:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.stats_table.setItem(r, c, item)

    def _on_row(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self._select(rows[0].row(), from_table=True)

    def _on_plot_click(self, event) -> None:
        if self.report is None or not self.report.pulses:
            return
        vb = self.plot.getViewBox()
        if not vb.sceneBoundingRect().contains(event.scenePos()):
            return
        t = vb.mapSceneToView(event.scenePos()).x()
        idx = min(range(len(self.report.pulses)),
                  key=lambda i: abs(self.report.pulses[i].start_s + self.report.pulses[i].width_s / 2 - t))
        self._select(idx)

    def _show_pulse_placeholders(self, empty: bool, text: str | None = None) -> None:
        """Before a pulse is selected: a note instead of empty axes and stray 10/50/90 % labels."""
        for line in self.ref_lines:
            line.setVisible(not empty)
        for msg in (self.zoom_msg, self.freq_msg):
            if empty:
                msg.show_message(text)
            else:
                msg.clear()

    def _select(self, idx: int, from_table: bool = False) -> None:
        rep, cap = self.report, self.capture
        if rep is None or cap is None or not rep.pulses:
            self.sel_region.setVisible(False)
            self.zoom_curve.setData([], [])
            self.freq_curve.setData([], [])
            self._show_pulse_placeholders(True, "No pulses in this capture" if cap is not None else None)
            return
        self._show_pulse_placeholders(False)
        idx = max(0, min(idx, len(rep.pulses) - 1))
        self.selected = idx
        pu = rep.pulses[idx]
        self.sel_region.setRegion((pu.start_s, pu.stop_s))
        self.sel_region.setVisible(True)
        if not from_table:
            self.table.blockSignals(True)
            self.table.selectRow(idx)
            self.table.blockSignals(False)
        fs = cap.sample_rate_hz
        pad = 0.25 * pu.width_s
        i0 = int(max(0, (pu.start_s - pad) * fs))
        i1 = int(min(len(cap.iq), (pu.stop_s + pad) * fs) + 1)
        seg = cap.iq[i0:i1].astype(np.complex128)
        if len(seg) < 3:
            return
        t = np.arange(i0, i1) / fs - pu.start_s
        amp = np.abs(seg)
        top = np.sqrt(10 ** (pu.top_dbm / 10)) if pu.top_dbm is not None else float(np.median(amp))
        base = np.sqrt(10 ** (rep.base_dbm / 10)) if rep.base_dbm is not None else 0.0
        pct = (amp - base) / max(top - base, 1e-30) * 100
        self.zoom_curve.setData(t, pct)
        cfg = rep.settings
        for line, v in zip(self.ref_lines, (cfg.rise_low_pct, cfg.width_pct, cfg.rise_high_pct)):
            line.setPos(v)
            line.label.setFormat(f"{v:g} %")
        self.zoom.setYRange(-5, max(115, float(np.nanmax(pct)) + 5), padding=0)
        self.zoom.setXRange(t[0], t[-1], padding=0)
        # Frequency vs time where the pulse is on (phase derivative, lightly smoothed).
        on = amp[1:] > 0.5 * top
        dph = np.angle(seg[1:] * np.conj(seg[:-1])) * fs / (2 * np.pi)
        k = max(1, len(dph) // 200)
        if k > 1:
            dph = np.convolve(dph, np.ones(k) / k, mode="same")
        f = np.where(on, dph, np.nan)
        self.freq_curve.setData(t[1:], f, connect="finite")
        if np.isfinite(f).any():
            lo, hi = np.nanpercentile(f, 1), np.nanpercentile(f, 99)
            margin = max((hi - lo) * 0.15, fs / max(len(seg), 1), 1.0)
            self.freq.setYRange(lo - margin, hi + margin, padding=0)
        self.freq.setXRange(t[0], t[-1], padding=0)
        extra = f" · {pu.modulation}" if pu.modulation else ""
        self.lower.setTabText(0, f"Selected pulse #{pu.index}{extra}")

    def _compare(self, rep: pulse.PulseReport) -> None:
        for lbl in self.compare.values():
            lbl.setText("")
        cap = self.capture
        gens = [g for g in self.generators() if g.connected]
        if cap is None or not gens:
            return
        g = min(gens, key=lambda x: abs(x.driver.state.frequency_hz - cap.center_hz))
        st = g.driver.state
        if abs(st.frequency_hz - cap.center_hz) > cap.sample_rate_hz / 2:
            return
        c = self.compare
        if st.pulse_enabled:
            c["width"].setText(_fmt_s(st.pulse_on_s))
            c["period"].setText(_fmt_s(st.pulse_period_s))
            c["prf"].setText(format_freq(1 / st.pulse_period_s))
            c["duty"].setText(f"{st.duty_cycle * 100:.2f} %")
            if rep.duty_cycle is not None:
                err = (rep.duty_cycle - st.duty_cycle) * 100
                c["duty"].setToolTip(f"Measured minus set: {err:+.2f} percentage points")
        c["peak"].setText(f"{st.level_dbm:.2f} dBm")
        c["avg"].setText(f"{st.level_dbm + 10 * np.log10(max(st.duty_cycle, 1e-9)):.2f} dBm")

    def save_capture(self) -> None:
        if self.capture is None:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.capture.timestamp))
        path, filt = QFileDialog.getSaveFileName(
            self, "Save IQ capture", f"capture-{stamp}.sigmf-meta",
            "SigMF recording (*.sigmf-meta);;SigMF archive (*.sigmf);;WAV, stereo I/Q (*.wav);;NumPy (*.npy)")
        if not path:
            return
        if path.endswith(".wav") or "WAV" in filt:
            out = iqfile.save_wav(self.capture, path if path.endswith(".wav") else path + ".wav")
        elif path.endswith(".npy") or "NumPy" in filt:
            out = Path(path if path.endswith(".npy") else path + ".npy")
            np.save(out, self.capture.iq)
        else:
            if "archive" in filt and not path.endswith(".sigmf"):
                path = path.removesuffix(".sigmf-meta") + ".sigmf"
            anns = iqfile.pulse_annotations(self.report, self.capture) if self.report is not None else None
            out = iqfile.save_sigmf(self.capture, path, annotations=anns)
        self.status.emit(f"Saved {out}")
        log.info("Saved IQ capture %s (%d samples)", out, len(self.capture))

    def open_recording(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open IQ recording", "", iqfile.FILE_FILTER)
        if not path:
            return
        try:
            rec = iqfile.load(path)
            if rec.sample_rate_hz <= 0:
                rec.sample_rate_hz = float(self.cb_rate.currentData())
                self.status.emit(f"{Path(path).name} has no sample rate: assuming {format_freq(rec.sample_rate_hz)}/s")
        except Exception as exc:  # noqa: BLE001
            tasks.errors.failed.emit("Open recording", str(exc))
            return
        cap = rec.to_capture()
        if not rec.calibrated:
            cap.source = f"{cap.source} (uncalibrated)"
        self.show_capture(cap)
