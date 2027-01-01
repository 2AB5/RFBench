"""Pulse calculator page: what the analyzer will show for a pulsed signal (spectrum and zero span)."""

from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.pulse_calc import PulseCalcInput, calculate
from ..units import format_freq
from .components import ElidedLabel, TimeEdit, button, divider, format_seconds, label, restyle
from .widgets import FreqEdit, level_spin


def _s(v: float | None) -> str:
    return "—" if v is None else format_seconds(float(f"{v:.6g}"))


def _dbm(v: float | None) -> str:
    return "—" if v is None else f"{v:.2f} dBm"


class PulseCalcView(QWidget):
    status = Signal(str)

    def __init__(self, generators: Callable[[], list], analyzers: Callable[[], list], parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self._generators = generators
        self._analyzers = analyzers
        self.out: dict[str, QLabel] = {}
        self._build()
        self.recalc()

    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Pulse calculator", "h1"))
        titles.addWidget(ElidedLabel("What a spectrum analyzer shows for a pulsed carrier: duty cycle and average power, "
                               "the spectrum peak with a flat-top RBW, and zero-span average power.", "faint"))
        head.addLayout(titles, 1)
        head.addWidget(button("Use connected instruments", on_click=self.from_instruments,
                              tooltip="Take level, on time and PRI from the generator and RBW from the analyzer"))

        # Inputs
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        self.sp_rf = level_spin(0.0, -150, 40, 1.0)
        self.sp_att = level_spin(75.0, 0, 150, 1.0, suffix=" dB")
        self.ed_on = TimeEdit(32e-6, minimum=1e-9, maximum=10.0)
        self.ed_pri = TimeEdit(533e-6, minimum=1e-9, maximum=100.0)
        self.ed_fs = FreqEdit(40e6, minimum=1e3, maximum=1e9, step_hz=1e6)
        self.ed_rbw = FreqEdit(10e3, minimum=1.0, maximum=1e8, step_hz=1e3)
        self.ed_sweep = TimeEdit(0.0, minimum=0.0, maximum=100.0)
        self.ed_sweep.setToolTip("Zero-span sweep time; 0 = 2 × PRI")
        self.sp_trig = QDoubleSpinBox()
        self.sp_trig.setRange(0, 100)
        self.sp_trig.setDecimals(1)
        self.sp_trig.setSuffix(" %")
        self.sp_trig.setValue(10.0)
        for w in (self.sp_rf, self.sp_att, self.sp_trig):
            w.valueChanged.connect(lambda _: self.recalc())
        for w in (self.ed_on, self.ed_pri, self.ed_fs, self.ed_rbw, self.ed_sweep):
            w.valueChanged.connect(lambda _: self.recalc())
        for text, w in (("RF in", self.sp_rf), ("Attenuation", self.sp_att), ("On time (Ton)", self.ed_on),
                        ("PRI", self.ed_pri), ("Sample rate", self.ed_fs), ("RBW", self.ed_rbw),
                        ("Sweep time (0 = 2 × PRI)", self.ed_sweep), ("Trigger position", self.sp_trig)):
            form.addRow(label(text, "muted"), w)
        inputs = QWidget()
        iv = QVBoxLayout(inputs)
        iv.setContentsMargins(16, 12, 16, 12)
        iv.addWidget(label("Inputs", "h2"))
        iv.addLayout(form)
        iv.addStretch(1)
        inputs.setFixedWidth(360)

        # Outputs
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        groups = (
            ("Pulse", (("duty", "Duty cycle"), ("prf", "PRF"), ("pulse", "Pulse power"), ("avg", "Average power"))),
            ("Spectrum (flat-top RBW)", (("nfft", "FFT size"), ("seg", "FFT segment"), ("bin", "Bin spacing"),
                                         ("h", "h = Ton / (2 × segment)"), ("r", "R = pulse share of window"),
                                         ("peak", "Spectrum peak"), ("delta", "Peak − pulse power"),
                                         ("minrbw", "Min RBW for full pulse power"))),
            ("Zero span (auto interval = whole sweep)", (("sweep", "Sweep used"), ("tstart", "First pulse at"),
                                                         ("onauto", "On time in sweep"), ("avgauto", "Average power"))),
            ("Zero span (manual interval = 10-90 % of the pulse)", (("gstart", "Interval start"),
                                                                     ("glen", "Interval length"),
                                                                     ("ongate", "On time in interval"),
                                                                     ("avggate", "Average power"))),
        )
        row = 0
        for title, items in groups:
            grid.addWidget(label(title, "h2"), row, 0, 1, 2)
            row += 1
            for key, text in items:
                grid.addWidget(label(text, "muted"), row, 0)
                v = label("—", "value")
                v.setTextInteractionFlags(Qt.TextSelectableByMouse)
                self.out[key] = v
                grid.addWidget(v, row, 1)
                row += 1
            grid.setRowMinimumHeight(row, 10)
            row += 1
        self.lbl_spec_note = label("", "faint", wrap=True)
        self.lbl_notes = label("", "warning", wrap=True)
        outputs = QWidget()
        ov = QVBoxLayout(outputs)
        ov.setContentsMargins(16, 12, 16, 12)
        ov.addLayout(grid)
        ov.addWidget(self.lbl_spec_note)
        ov.addWidget(self.lbl_notes)
        ov.addWidget(label("Model: pulses start at the trigger point and repeat every PRI. The spectrum peak "
                           "assumes an FFT analyzer with a flat-top window (ENBW 3.77 bins, MATLAB flattopwin "
                           "coefficients): N = 3.77 × fs / RBW, segment = 3.77 / RBW. With RBW < PRF the "
                           "analyzer resolves the line spectrum and the centre line is pulse + 20·log10(duty); "
                           "otherwise one pulse partly fills the window and the peak is pulse + 20·log10(R).",
                           "faint", wrap=True))
        ov.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(outputs)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(inputs)
        body.addWidget(divider(vertical=True))
        body.addWidget(scroll, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addLayout(body, 1)

    def inputs(self) -> PulseCalcInput:
        return PulseCalcInput(on_s=self.ed_on.value(), pri_s=self.ed_pri.value(), rf_in_dbm=self.sp_rf.value(),
                              atten_db=self.sp_att.value(), sample_rate_hz=self.ed_fs.value(),
                              rbw_hz=self.ed_rbw.value(), sweep_s=self.ed_sweep.value() or None,
                              trigger_pct=self.sp_trig.value())

    def recalc(self) -> None:
        o = self.out
        try:
            r = calculate(self.inputs())
        except ValueError as exc:
            for v in o.values():
                v.setText("—")
            self.lbl_notes.setText(str(exc))
            return
        o["duty"].setText(f"{r.duty * 100:.4f} %")
        o["prf"].setText(format_freq(r.prf_hz, 7))
        o["pulse"].setText(_dbm(r.pulse_dbm))
        o["avg"].setText(_dbm(r.average_dbm))
        o["nfft"].setText(f"{r.fft_size:,} points")
        o["seg"].setText(_s(r.segment_s))
        o["bin"].setText(format_freq(r.bin_hz, 7))
        o["h"].setText(f"{r.half_width_ratio:.4f}")
        o["r"].setText(f"{r.window_share:.4f}  ({20 * math.log10(r.window_share):.2f} dB)")
        o["peak"].setText(_dbm(r.spectrum_peak_dbm) if r.spectrum_peak_dbm is not None else "not modelled")
        o["delta"].setText("—" if r.peak_minus_pulse_db is None else f"{r.peak_minus_pulse_db:.2f} dB")
        o["minrbw"].setText(format_freq(r.min_rbw_hz, 7))
        o["sweep"].setText(_s(r.sweep_s))
        o["tstart"].setText(_s(r.t_start_s))
        o["onauto"].setText(_s(r.on_time_sweep_s))
        o["avgauto"].setText(_dbm(r.sweep_average_dbm) if r.sweep_average_dbm is not None else "no pulse in sweep")
        o["gstart"].setText(_s(r.gate_start_s))
        o["glen"].setText(_s(r.gate_length_s))
        o["ongate"].setText(_s(r.on_time_gate_s))
        o["avggate"].setText(_dbm(r.gate_average_dbm) if r.gate_average_dbm is not None else "no pulse in interval")
        self.lbl_spec_note.setText(r.spectrum_note)
        self.lbl_notes.setText("\n".join(r.notes))
        restyle(self.lbl_notes)

    def from_instruments(self) -> None:
        gens = [g for g in self._generators() if g.connected]
        sas = [a for a in self._analyzers() if a.connected]
        used = []
        if gens:
            st = gens[0].driver.state
            self.sp_rf.setValue(st.level_dbm)
            if st.pulse_enabled:
                self.ed_on.setValue(st.pulse_on_s)
                self.ed_pri.setValue(st.pulse_period_s)
            used.append(gens[0].title)
        if sas:
            self.ed_rbw.setValue(sas[0].settings.rbw_hz)
            self.ed_fs.setValue(sas[0].capabilities.max_iq_rate_hz or self.ed_fs.value())
            used.append(sas[0].title)
        self.recalc()
        self.status.emit("Pulse calculator: values from " + (", ".join(used) if used else "no connected instruments"))
