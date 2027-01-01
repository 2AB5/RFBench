"""Generator page: instrument header with the RF switch, frequency/level readouts,
Signal / Sweep & list / Pulse controls on the left and the live signal view on the right."""

from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSpinBox,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from ..core.controllers import GeneratorController
from ..core.waveforms import KINDS, LABELS, Waveform, WaveformSpec, build, spectrum_db
from ..units import format_freq
from . import tasks, theme
from .corrections_box import CorrectionsBox
from .components import (
    Led, PlotMessage, Readout, Section, TimeEdit, button, format_seconds, label, restyle,
)
from .signal_view import SignalView
from .sweep_panel import SweepPanel
from .widgets import FreqEdit

log = logging.getLogger(__name__)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(widget)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return area


class GeneratorView(QWidget):
    status = Signal(str)
    #: Emitted whenever the generator's output changed (for the instrument rail).
    changed = Signal()

    def __init__(self, controller: GeneratorController, parent=None, analyzers=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.ctl = controller
        self.caps = controller.capabilities
        self._analyzers = analyzers
        self.param_widgets: dict[str, QWidget] = {}
        self.preview: Waveform | None = None
        self._build_ui()
        self._sync_from_state()

    # ---- mixer ownership --------------------------------------------------------------
    def set_mixer_role(self, role: str | None, open_mixer=None) -> None:
        """Show (role = "IF" / "LO") or hide the banner saying the mixer drives this generator."""
        if not hasattr(self, "_banner"):
            from PySide6.QtWidgets import QFrame
            self._banner = QFrame()
            self._banner.setObjectName("Banner")
            h = QHBoxLayout(self._banner)
            h.setContentsMargins(12, 6, 8, 6)
            self._banner_text = label("", wrap=True)
            h.addWidget(self._banner_text, 1)
            self._banner_btn = button("Open mixer", on_click=lambda: self._open_mixer and self._open_mixer())
            h.addWidget(self._banner_btn)
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(16, 8, 16, 0)
            wl.addWidget(self._banner)
            self._banner_wrap = wrap
            self._outer.insertWidget(0, wrap)
        self._banner_wrap.setVisible(role is not None)
        if role is None:
            return
        what = "IF (it carries the signal)" if role == "IF" else "LO (it moves the signal to RF)"
        self._banner_text.setText(f"The mixer uses this generator as its {what}. Set the RF output on the "
                                  f"Mixer page: changes made here change the mixer's output too.")
        self._open_mixer = open_mixer
        self._banner_btn.setVisible(open_mixer is not None)

    # ---- layout -----------------------------------------------------------------------
    def _build_ui(self) -> None:
        c = self.caps
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._outer = outer

        # Header: identity on the left, RF switch on the right.
        header = QHBoxLayout()
        header.setContentsMargins(22, 16, 22, 10)
        self.led = Led("off")
        header.addWidget(self.led, 0, Qt.AlignVCenter)
        ident = QVBoxLayout()
        ident.setSpacing(0)
        info = self.ctl.info
        self.title = label(self.ctl.title, "h1")
        sub = " · ".join(x for x in (info.vendor if info else "", str(info.address) if info else "",
                                    f"API {info.api_version}" if info and info.api_version else "") if x)
        ident.addWidget(self.title)
        ident.addWidget(label(sub, "faint"))
        header.addSpacing(8)
        header.addLayout(ident, 1)
        self.btn_rf = button("RF OFF", checkable=True, tooltip="Switch the RF output (Ctrl+R). F12 turns every "
                                                                "generator off.")
        self.btn_rf.setObjectName("RfSwitch")
        self.btn_rf.setIcon(theme_icon("power"))
        self.btn_rf.toggled.connect(self._on_rf_toggled)
        header.addWidget(self.btn_rf, 0, Qt.AlignVCenter)
        outer.addLayout(header)

        # Hero readouts.
        hero = QHBoxLayout()
        hero.setContentsMargins(22, 0, 22, 12)
        hero.setSpacing(28)
        self.ed_freq = Readout("freq", 1e9, minimum=c.min_freq_hz, maximum=c.max_freq_hz, resolution=1.0,
                               caption="Frequency")
        self.ed_freq.valueChanged.connect(lambda hz: tasks.run(self._set_freq(hz), f"Set frequency on {self.ctl.title}"))
        self.sp_level = Readout("level", -30, minimum=c.min_level_dbm, maximum=c.max_level_dbm,
                                resolution=c.level_step_db or 0.01, caption="Level")
        self.sp_level.valueChanged.connect(lambda v: tasks.run(self._set_level(v), f"Set level on {self.ctl.title}"))
        hero.addWidget(self.ed_freq)
        hero.addWidget(self.sp_level)
        hero.addStretch(1)
        side = QVBoxLayout()
        side.setSpacing(4)
        side.addWidget(label("Level means", "eyebrow"))
        self.cb_ref = QComboBox()
        self.cb_ref.addItem("Peak envelope", "peak")
        self.cb_ref.addItem("Average power", "average")
        self.cb_ref.setToolTip("For modulated or pulsed signals: 'Average power' raises the instrument level by the "
                               "peak-to-average ratio so the mean output equals the set level.")
        self.cb_ref.currentIndexChanged.connect(lambda _: tasks.run(self._set_level(self.sp_level.value()), "Set level"))
        side.addWidget(self.cb_ref)
        self.lbl_actual = label("—", "faint")
        side.addWidget(self.lbl_actual)
        side.addStretch(1)
        hero.addLayout(side)
        outer.addLayout(hero)
        line = QFrame()
        line.setObjectName("Divider")
        outer.addWidget(line)

        # Body: controls | live signal view.
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(_scroll(self._signal_tab()), "Signal")
        self.tabs.addTab(self._sweep_tab(), "Sweep && list")
        self.tabs.addTab(_scroll(self._pulse_tab()), "Pulse")
        self.tabs.currentChanged.connect(lambda _: self._refresh_signal())
        self.tabs.setMinimumWidth(360)
        self.signal = SignalView()
        split.addWidget(self.tabs)
        split.addWidget(self.signal)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([400, 700])
        outer.addWidget(split, 1)

    def _signal_tab(self) -> QWidget:
        c = self.caps
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        sec = Section("Modulation")
        self.cb_kind = QComboBox()
        for kind in KINDS:
            self.cb_kind.addItem(LABELS.get(kind, kind), kind)
        self.cb_kind.insertSeparator(self.cb_kind.count())
        self.cb_kind.addItem("IQ file / recording", "file")
        self.cb_kind.setItemData(self.cb_kind.count() - 1,
                                 "Play an IQ recording (SigMF, WAV, CSV, .npy, raw cf32), e.g. one captured on "
                                 "the analyzer's Time / pulse tab", Qt.ToolTipRole)
        self.cb_kind.currentIndexChanged.connect(self._rebuild_params)
        sec.row("Waveform", self.cb_kind)
        self.ed_rate = FreqEdit(10e6, minimum=c.min_sample_rate_hz or 1.0, maximum=c.max_sample_rate_hz or 1e9,
                                step_hz=1e6)
        sec.row("Sample rate", self.ed_rate)
        self.params_box = QWidget()
        self.params_form = QFormLayout(self.params_box)
        self.params_form.setContentsMargins(0, 0, 0, 0)
        self.params_form.setVerticalSpacing(8)
        self.params_form.setHorizontalSpacing(12)
        sec.add(self.params_box)
        row = QHBoxLayout()
        self.btn_preview = button("Preview", on_click=self._on_preview)
        self.btn_load = button("Load && play", icon_name="play", variant="primary", on_click=self._on_load)
        self.btn_cw = button("Plain CW", on_click=lambda: tasks.run(self._cw(), f"CW on {self.ctl.title}"))
        for b in (self.btn_preview, self.btn_load, self.btn_cw):
            row.addWidget(b)
        holder = QWidget()
        holder.setLayout(row)
        sec.add(holder)
        self.lbl_wave = label("CW (no modulation)", "muted", wrap=True)
        sec.add(self.lbl_wave)
        v.addWidget(sec)

        spec_sec = Section("Spectrum preview")
        p = theme.current()
        self.preview_plot = pg.PlotWidget()
        theme.style_plot(self.preview_plot, x_label="offset", x_units="Hz", y_label="dB")
        self.preview_plot.setFixedHeight(150)
        self.preview_plot.setMouseEnabled(x=False, y=False)
        self.preview_curve = self.preview_plot.plot(pen=pg.mkPen(p.trace, width=1.3))
        self.preview_msg = PlotMessage(self.preview_plot, "CW: a single spectral line.\n"
                                                          "Preview or load a waveform to see its spectrum.")
        self.preview_msg.show_message()
        self.const_plot = pg.PlotWidget()
        theme.style_plot(self.const_plot)
        self.const_plot.setAspectLocked(True)
        self.const_plot.setFixedHeight(170)
        self.const_plot.setMouseEnabled(x=False, y=False)
        self.const_scatter = pg.ScatterPlotItem(size=3, brush=pg.mkBrush(p.trace), pen=None)
        self.const_plot.addItem(self.const_scatter)
        self.const_plot.setVisible(False)
        spec_sec.add(self.preview_plot)
        spec_sec.add(self.const_plot)
        v.addWidget(spec_sec)

        if not c.has_iq:
            for wdg in (self.cb_kind, self.ed_rate, self.params_box, self.btn_preview, self.btn_load):
                wdg.setEnabled(False)
            sec.set_expanded(False)
            spec_sec.setVisible(False)
            note = Section("Output")
            note.add(label(f"{c.model or 'This generator'} outputs a CW carrier. Use the Pulse tab for pulse "
                           "modulation and Sweep & list for frequency and level stepping.", "muted", wrap=True))
            v.insertWidget(0, note)
        self.corr_box = CorrectionsBox(self.ctl.corrections, "generator", lambda: self.ctl.driver.state.frequency_hz)
        self.corr_box.changed.connect(self._on_corrections)
        v.addWidget(self.corr_box)
        v.addStretch(1)
        self._rebuild_params()
        return w

    def _sweep_tab(self) -> QWidget:
        self.sweep = SweepPanel(self.ctl, self._analyzers)
        self.sweep.setFlat(True)
        self.sweep.step_applied.connect(self._sync_from_state)
        self.sweep.running_changed.connect(self._on_sweep_running)
        self.sweep.plan_changed.connect(self._refresh_signal)
        self.sweep.step_time.connect(lambda t: self.signal.mark_plan_time(t))
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 8)
        v.addWidget(_scroll(self.sweep), 1)
        controls = self.sweep.controls
        controls.setContentsMargins(14, 0, 14, 0)
        v.addWidget(controls)
        return w

    def _pulse_tab(self) -> QWidget:
        c = self.caps
        st = self.ctl.driver.state
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        sec = Section("Pulse modulation")
        self.chk_pulse = QCheckBox("Pulse the output")
        self.chk_pulse.setChecked(st.pulse_enabled)
        self.chk_pulse.toggled.connect(lambda _: self._apply_pulse())
        sec.add(self.chk_pulse)
        lo = c.pulse_min_s or 50e-9
        self.ed_on = TimeEdit(st.pulse_on_s, minimum=lo, maximum=c.pulse_max_s or 1.0)
        self.ed_period = TimeEdit(st.pulse_period_s, minimum=lo, maximum=c.pulse_max_s or 1.0)
        for ed in (self.ed_on, self.ed_period):
            ed.valueChanged.connect(lambda _: self._pulse_inputs_changed())
        sec.row("Pulse width", self.ed_on)
        sec.row("Period (PRI)", self.ed_period)
        self.sp_duty = QDoubleSpinBox()
        self.sp_duty.setRange(0.001, 99.9)
        self.sp_duty.setDecimals(3)
        self.sp_duty.setSuffix(" %")
        self.sp_duty.setKeyboardTracking(False)
        self.sp_duty.setToolTip("Set the duty cycle directly: the pulse width follows, the period stays")
        self.sp_duty.valueChanged.connect(self._duty_edited)
        sec.row("Duty cycle", self.sp_duty)
        self.lbl_pulse_figures = label("", "value", wrap=True)
        sec.add(self.lbl_pulse_figures)
        source = ("Made by the instrument's pulse modulator." if c.has_hw_pulse else
                  "This generator has no pulse modulator: the output is gated in the IQ waveform "
                  "(resolution one sample; long periods lower the sample rate)." if c.has_iq else
                  "This generator cannot pulse its output.")
        sec.add(label(source, "faint", wrap=True))
        if not c.can_pulse:
            for wdg in (self.chk_pulse, self.ed_on, self.ed_period, self.sp_duty):
                wdg.setEnabled(False)
        v.addWidget(sec)
        v.addStretch(1)
        self._update_pulse_figures()
        return w

    # ---- waveform parameters ----------------------------------------------------------
    def _rebuild_params(self) -> None:
        while self.params_form.rowCount():
            self.params_form.removeRow(0)
        self.param_widgets.clear()
        kind = self.cb_kind.currentData()
        self.ed_rate.setEnabled(kind != "file" and self.caps.has_iq)
        if kind == "file":
            self._file_params()
            return
        for p in KINDS[kind]:
            if p.choices:
                w: QWidget = QComboBox()
                for ch in p.choices:
                    w.addItem(str(ch), ch)
                w.setCurrentIndex(max(0, w.findData(p.default)))
            elif p.kind == "freq":
                w = FreqEdit(p.default, minimum=0, maximum=1e10, step_hz=abs(p.default) / 10 or 1e3,
                             allow_negative=True)
            elif p.kind == "int":
                w = QSpinBox()
                w.setRange(1, 1_000_000)
                w.setValue(int(p.default))
            else:
                w = QDoubleSpinBox()
                w.setDecimals(6)
                w.setRange(-1e9, 1e9)
                w.setValue(float(p.default))
                w.setSingleStep(abs(float(p.default)) / 10 or 0.1)
            self.param_widgets[p.name] = w
            text = p.label + (f" ({p.unit})" if p.unit and p.kind != "freq" else "")
            self.params_form.addRow(label(text, "muted"), w)

    def _file_params(self) -> None:
        row = QHBoxLayout()
        self.ed_file = QLineEdit(getattr(self, "_file_path", ""))
        self.ed_file.setPlaceholderText("Choose a recording…")
        self.ed_file.editingFinished.connect(lambda: self._set_file(self.ed_file.text()))
        row.addWidget(self.ed_file, 1)
        row.addWidget(button("Browse…", on_click=self._browse_file))
        holder = QWidget()
        row.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(row)
        self.params_form.addRow(label("File", "muted"), holder)
        self.ed_file_rate = FreqEdit(getattr(self, "_file_rate", 0.0), minimum=0, maximum=1e10, step_hz=1e6)
        self.ed_file_rate.setToolTip("Sample rate of the recording. Leave 0 to use the rate stored in the file "
                                     "(SigMF, WAV); raw files and .npy need it.")
        self.ed_file_rate.valueChanged.connect(lambda v: self._set_file(self.ed_file.text(), v))
        self.params_form.addRow(label("File rate", "muted"), self.ed_file_rate)
        self.lbl_file = label("", "faint", wrap=True)
        self.params_form.addRow(self.lbl_file)
        if getattr(self, "_file_path", ""):
            self._set_file(self._file_path, self._file_rate)

    def _browse_file(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        from ..core import iqfile
        path, _ = QFileDialog.getOpenFileName(self, "Open IQ recording", "", iqfile.FILE_FILTER)
        if path:
            self.ed_file.setText(path)
            self._set_file(path)

    def _set_file(self, path: str, file_rate: float | None = None) -> None:
        from ..core import iqfile
        self._file_path = path.strip()
        if file_rate is not None:
            self._file_rate = file_rate
        if not self._file_path:
            self.lbl_file.setText("")
            return
        try:
            rec = iqfile.load(self._file_path, getattr(self, "_file_rate", 0.0) or None)
        except Exception as exc:  # noqa: BLE001
            self.lbl_file.setText(f"Cannot read the file: {exc}")
            self.lbl_file.setProperty("role", "danger")
            restyle(self.lbl_file)
            return
        self.lbl_file.setProperty("role", "faint")
        restyle(self.lbl_file)
        if rec.sample_rate_hz <= 0:
            self.lbl_file.setText(f"{len(rec.iq):,} samples · enter the file's sample rate")
            return
        c = self.caps
        target = min(max(rec.sample_rate_hz, c.min_sample_rate_hz or 0), c.max_sample_rate_hz or rec.sample_rate_hz)
        self.ed_rate.setValue(target)
        note = f"{len(rec.iq):,} samples @ {format_freq(rec.sample_rate_hz)}/s ({rec.duration_s * 1e3:.4g} ms loop)"
        if target != rec.sample_rate_hz:
            note += f" · resampled to {format_freq(target)}/s for this generator"
        if rec.center_hz:
            note += f" · recorded at {format_freq(rec.center_hz)}"
        self.lbl_file.setText(note)

    def spec_from_widgets(self) -> WaveformSpec:
        if self.cb_kind.currentData() == "file":
            return WaveformSpec("file", self.ed_rate.value(), {"path": getattr(self, "_file_path", ""),
                                                               "file_rate_hz": getattr(self, "_file_rate", 0.0)})
        params: dict[str, Any] = {}
        for name, w in self.param_widgets.items():
            params[name] = w.currentData() if isinstance(w, QComboBox) else w.value()
        return WaveformSpec(self.cb_kind.currentData(), self.ed_rate.value(), params)

    def load_spec(self, spec: WaveformSpec) -> None:
        if spec.kind == "file":
            self._file_path = spec.params.get("path", "")
            self._file_rate = float(spec.params.get("file_rate_hz") or 0.0)
        self.cb_kind.setCurrentIndex(max(0, self.cb_kind.findData(spec.kind)))
        self.ed_rate.setValue(spec.sample_rate_hz)
        for name, value in spec.params.items():
            w = self.param_widgets.get(name)
            if isinstance(w, QComboBox):
                w.setCurrentIndex(max(0, w.findData(value)))
            elif w is not None:
                w.setValue(value)

    # ---- state -----------------------------------------------------------------------
    def _on_sweep_running(self, running: bool) -> None:
        """While a sweep runs it owns frequency and level; RF on/off stays available."""
        for w in (self.ed_freq, self.sp_level, self.cb_ref, self.cb_kind, self.ed_rate, self.params_box,
                  self.btn_load, self.btn_cw):
            w.setEnabled(not running and (w not in (self.cb_kind, self.ed_rate, self.params_box, self.btn_load)
                                          or self.caps.has_iq))
        if not running:
            self.signal.mark_plan_time(None)
        self.status.emit(f"{self.ctl.title}: sweep {'running' if running else 'stopped'}")

    def _on_corrections(self) -> None:
        self._update_level_range()
        tasks.run(self._set_level(self.sp_level.value()), f"Apply corrections on {self.ctl.title}")

    def _update_level_range(self) -> None:
        """The level box is the level at the DUT: shift its limits by the path loss."""
        loss = self.ctl.corrections.at(self.ctl.driver.state.frequency_hz)
        self.sp_level.minimum = self.caps.min_level_dbm - loss
        self.sp_level.maximum = self.caps.max_level_dbm - loss

    def _sync_from_state(self) -> None:
        s = self.ctl.driver.state
        if hasattr(self, "corr_box"):
            self.corr_box.update_readout()
            self._update_level_range()
        for w in (self.ed_freq, self.sp_level, self.btn_rf):
            w.blockSignals(True)
        self.ed_freq.setValue(s.frequency_hz)
        if self.ctl.level_reference == "peak" or self.ctl.waveform is None:
            self.sp_level.setValue(self.ctl.requested_level_dbm)
        self.btn_rf.setChecked(s.rf_on)
        self._style_rf(s.rf_on)
        for w in (self.ed_freq, self.sp_level, self.btn_rf):
            w.blockSignals(False)
        mode = "IQ" if s.mode == "iq" else "CW"
        extra = f" · pulsed {s.duty_cycle * 100:.3g} %" if s.pulse_enabled else ""
        corr = (f" · corr {self.ctl.corrections.at(s.frequency_hz):+.2f} dB"
                if self.ctl.corrections.active else "")
        self.lbl_actual.setText(f"Instrument: {s.level_dbm:.2f} dBm · {mode}{extra}{corr}")
        if hasattr(self, "lbl_pulse_figures"):
            self._update_pulse_figures()
        self._refresh_signal()
        self.changed.emit()

    def _refresh_signal(self) -> None:
        plan = None
        if self.tabs.currentIndex() == 1 or self.sweep.is_running:
            try:
                plan = self.sweep.plan()
            except ValueError:
                plan = None
        self.signal.show_output(self.ctl.driver.state, self.caps, self.ctl.waveform, plan)

    def _style_rf(self, on: bool) -> None:
        self.btn_rf.setText("RF ON" if on else "RF OFF")
        self.btn_rf.setIcon(theme_icon("power", "#ffffff" if on else None))
        self.led.set_state("rf" if on else "ok")

    def _on_rf_toggled(self, on: bool) -> None:
        self._style_rf(on)
        tasks.run(self._set_rf(on), f"RF {'on' if on else 'off'} on {self.ctl.title}")

    async def _set_rf(self, on: bool) -> None:
        try:
            await self.ctl.set_rf(on)
            log.info("%s RF %s", self.ctl.title, "ON" if on else "off")
        finally:
            self._sync_from_state()

    def toggle_rf(self) -> None:
        self.btn_rf.toggle()

    async def rf_off(self) -> None:
        await self.ctl.set_rf(False)
        self._sync_from_state()

    async def _set_freq(self, hz: float) -> None:
        await self.ctl.set_frequency(hz)
        self._sync_from_state()

    async def _set_level(self, dbm: float) -> None:
        await self.ctl.set_level(dbm, self.cb_ref.currentData())
        self._sync_from_state()

    async def apply(self, frequency_hz: float, level_dbm: float, reference: str,
                    spec: WaveformSpec | None) -> None:
        """Restore settings from a session (RF stays off)."""
        self.cb_ref.blockSignals(True)
        self.cb_ref.setCurrentIndex(max(0, self.cb_ref.findData(reference)))
        self.cb_ref.blockSignals(False)
        self.ctl.level_reference = reference
        self.ctl.requested_level_dbm = level_dbm
        await self.ctl.set_frequency(frequency_hz)
        if spec is not None and self.caps.has_iq:
            self.load_spec(spec)
            await self._load(spec)
        else:
            await self._cw()
        self.sp_level.blockSignals(True)
        self.sp_level.setValue(level_dbm)
        self.sp_level.blockSignals(False)
        self._sync_from_state()

    def pulse_state(self) -> dict:
        return {"on_s": self.ed_on.value(), "period_s": self.ed_period.value(),
                "enabled": self.chk_pulse.isChecked()}

    async def restore_pulse(self, d: dict | None) -> None:
        """Restore pulse settings from a session (after the waveform, so IQ pulsing gates it)."""
        if not d:
            return
        for w in (self.ed_on, self.ed_period, self.chk_pulse):
            w.blockSignals(True)
        self.ed_on.setValue(float(d.get("on_s", self.ed_on.value())))
        self.ed_period.setValue(float(d.get("period_s", self.ed_period.value())))
        self.chk_pulse.setChecked(bool(d.get("enabled", False)))
        for w in (self.ed_on, self.ed_period, self.chk_pulse):
            w.blockSignals(False)
        self._update_pulse_figures()
        enabled = self.chk_pulse.isChecked()
        if (enabled or self.ctl.driver.state.pulse_enabled) and self.caps.can_pulse:
            await self._set_pulse(self.ed_on.value(), self.ed_period.value(), enabled)

    # ---- pulse -------------------------------------------------------------------------
    def _pulse_inputs_changed(self) -> None:
        self._update_pulse_figures()
        if self.chk_pulse.isChecked():
            self._apply_pulse()

    def _duty_edited(self, percent: float) -> None:
        on = self.ed_period.value() * percent / 100
        self.ed_on.setValue(on)
        self._pulse_inputs_changed()

    def _update_pulse_figures(self) -> None:
        on, period = self.ed_on.value(), self.ed_period.value()
        valid = 0 < on < period
        self.ed_on.setProperty("invalid", not valid)
        restyle(self.ed_on)
        if not valid:
            self.lbl_pulse_figures.setText("Pulse width must be shorter than the period.")
            return
        duty = on / period
        self.sp_duty.blockSignals(True)
        self.sp_duty.setValue(duty * 100)
        self.sp_duty.blockSignals(False)
        level = self.sp_level.value()
        self.lbl_pulse_figures.setText(
            f"PRF {format_freq(1 / period, 6)}   ·   off {format_seconds(period - on)}\n"
            f"Average {level + 10 * math.log10(duty):.2f} dBm   ·   peak {level:.2f} dBm")

    def _apply_pulse(self) -> None:
        on, period, enabled = self.ed_on.value(), self.ed_period.value(), self.chk_pulse.isChecked()
        if enabled and not 0 < on < period:
            return
        tasks.run(self._set_pulse(on, period, enabled), f"Pulse on {self.ctl.title}")

    async def _set_pulse(self, on: float, period: float, enabled: bool) -> None:
        try:
            await self.ctl.set_pulse(on, period, enabled)
        finally:
            st = self.ctl.driver.state
            self.chk_pulse.blockSignals(True)
            self.chk_pulse.setChecked(st.pulse_enabled)
            self.chk_pulse.blockSignals(False)
            if st.pulse_enabled:  # show the times actually applied (rounded to samples / hardware)
                self.ed_on.setValue(st.pulse_on_s)
                self.ed_period.setValue(st.pulse_period_s)
            self._update_pulse_figures()
            if self.ctl.waveform is not None:
                self._show_preview(self.ctl.waveform)
            self._sync_from_state()

    # ---- modulation actions -----------------------------------------------------------
    def _on_preview(self) -> None:
        try:
            wf = build(self.spec_from_widgets())
        except ValueError as exc:
            tasks.errors.failed.emit("Waveform", str(exc))
            return
        self._show_preview(wf)

    def _on_load(self) -> None:
        tasks.run(self._load(self.spec_from_widgets()), f"Load waveform on {self.ctl.title}")

    async def _load(self, spec: WaveformSpec) -> None:
        self.btn_load.setEnabled(False)
        try:
            wf = await self.ctl.play(spec)
        finally:
            self.btn_load.setEnabled(True)
        self._show_preview(self.ctl.waveform or wf)
        self._sync_from_state()
        self.status.emit(f"{self.ctl.title}: playing {wf.name}")
        log.info("%s: playing %s (%d samples @ %s, PAPR %.2f dB)", self.ctl.title, wf.name, len(wf),
                 format_freq(wf.sample_rate_hz), wf.papr_db)

    async def _cw(self) -> None:
        await self.ctl.cw()
        self.lbl_wave.setText("CW (no modulation)")
        self.preview_curve.setData([], [])
        self.preview_msg.show_message()
        self.const_plot.setVisible(False)
        self._sync_from_state()

    def _show_preview(self, wf: Waveform) -> None:
        if wf.papr_db < 0.01 and len(wf.iq) <= 64:  # plain CW: one spectral line
            fs = wf.sample_rate_hz
            self.preview_msg.clear()
            self.preview_curve.setData([-fs / 2, 0, 0, 0, fs / 2], [-80, -80, 0, -80, -80])
            self.lbl_wave.setText("CW (native carrier output, no modulation)")
            self.const_plot.setVisible(False)
            return
        self.preview_msg.clear()
        f, p = spectrum_db(wf.iq, wf.sample_rate_hz)
        self.preview_curve.setData(f, p - p.max())
        self.preview_plot.setYRange(-80, 3, padding=0)
        self.lbl_wave.setText(
            f"{wf.name}\n{len(wf):,} samples @ {format_freq(wf.sample_rate_hz)} "
            f"({wf.duration_s * 1e3:.3g} ms loop) · PAPR {wf.papr_db:.2f} dB"
            + (f" · BW ≈ {format_freq(wf.bandwidth_hz)}" if wf.bandwidth_hz else ""))
        if wf.symbols is not None:
            sps = max(1, int(round(len(wf.iq) / len(wf.symbols))))
            sym = wf.iq[::sps]
            nz = sym[np.abs(sym) > 1e-6]
            if len(nz):
                pts = nz[:4000] / np.sqrt(np.mean(np.abs(nz) ** 2))
                self.const_scatter.setData(pts.real, pts.imag)
                self.const_plot.setVisible(True)
        else:
            self.const_plot.setVisible(False)


def theme_icon(name: str, color: str | None = None):
    from .components import icon
    return icon(name, color or theme.current().text_muted)
