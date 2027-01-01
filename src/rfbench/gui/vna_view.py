"""Vector network analyzer page: S-parameter sweeps, markers, Touchstone files, loss tables."""

from __future__ import annotations

import logging
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QMenu, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QVBoxLayout, QWidget,
)

from ..core.controllers import VnaController
from ..core.corrections import CorrectionTable
from ..instruments.vna import PARAMS_2PORT, SParams, VnaSettings
from ..units import format_freq
from . import tasks, theme
from .components import Led, PlotMessage, Section, button, divider, icon, label, segmented
from .widgets import FreqEdit, level_spin

log = logging.getLogger(__name__)

FORMATS = (("db", "Log magnitude (dB)"), ("phase", "Phase (°)"), ("uphase", "Unwrapped phase (°)"),
           ("vswr", "VSWR"), ("delay", "Group delay (ns)"))


class _Bridge(QObject):
    data = Signal(object)
    error = Signal(str)


class VnaView(QWidget):
    status = Signal(str)

    def __init__(self, controller: VnaController, loss_targets: Callable[[], list] | None = None, parent=None):
        """``loss_targets()`` lists (title, Corrections, refresh callback) that a measured S21 can go to."""
        super().__init__(parent)
        self.setObjectName("Page")
        self.ctl = controller
        self.caps = controller.capabilities
        self._loss_targets = loss_targets or (lambda: [])
        self.data: SParams | None = None
        self._bridge = _Bridge()
        self._bridge.data.connect(self._show)
        self._bridge.error.connect(self._on_error)
        self._configure_later = tasks.Debouncer(0.2, self._apply, f"Configure {controller.title}")
        self._build()
        self._load(controller.settings)
        s0 = controller.settings
        self.plot.setXRange(s0.start_hz, s0.stop_hz, padding=0)  # the span it will measure, not 0..1
        self.empty.show_message()

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(22, 16, 22, 10)
        self.led = Led("ok")
        head.addWidget(self.led, 0, Qt.AlignVCenter)
        ident = QVBoxLayout()
        ident.setSpacing(0)
        info = self.ctl.info
        ident.addWidget(label(self.ctl.title, "h1"))
        dialect = info.extra.get("dialect") if info and info.extra else None
        sub = " · ".join(x for x in (info.vendor if info else "", str(info.address) if info else "",
                                    f"{dialect} commands" if dialect else "") if x)
        ident.addWidget(label(sub, "faint"))
        head.addSpacing(8)
        head.addLayout(ident, 1)
        self.lbl_rate = label("stopped", "faint")
        head.addWidget(self.lbl_rate, 0, Qt.AlignVCenter)
        head.addSpacing(12)
        self.btn_run = button("Run", icon_name="play", checkable=True, tooltip="Sweep continuously")
        self.btn_run.toggled.connect(self._on_run)
        self.btn_single = button("Single", icon_name="step", on_click=self.single)
        head.addWidget(segmented(self.btn_run, self.btn_single), 0, Qt.AlignVCenter)

        self.plot = pg.PlotWidget()
        theme.style_plot(self.plot, x_label="Frequency", x_units="Hz", y_label="dB")
        self.legend = self.plot.addLegend(offset=(-10, 10))
        self.curves = {}
        colors = theme.current().markers
        for i, p in enumerate(PARAMS_2PORT):
            self.curves[p] = self.plot.plot(pen=pg.mkPen(colors[i % len(colors)], width=1.4))
        self.empty = PlotMessage(self.plot, "Press Run or Single to measure.\n"
                                            "The VNA's own calibration is used.")
        self.marker_line = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen(theme.current().text_muted,
                                                                               style=Qt.DashLine))
        self.marker_line.sigPositionChanged.connect(self._marker_dragged)
        self.plot.addItem(self.marker_line)
        self.marker_line.setVisible(False)

        inspector = QWidget()
        inspector.setObjectName("Inspector")
        iv = QVBoxLayout(inspector)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(0)
        iv.addWidget(self._sweep_box())
        iv.addWidget(self._display_box())
        iv.addWidget(self._marker_box())
        iv.addWidget(self._data_box())
        iv.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("Inspector")
        scroll.setWidget(inspector)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(320)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(self.plot)
        split.addWidget(scroll)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 340])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addWidget(split, 1)

    def _sweep_box(self) -> Section:
        box = Section("Sweep")
        c = self.caps
        self.ed_start = FreqEdit(minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.ed_stop = FreqEdit(minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.sp_points = QSpinBox()
        self.sp_points.setRange(2, c.max_points)
        self.sp_points.setKeyboardTracking(False)
        self.ed_ifbw = FreqEdit(minimum=c.min_ifbw_hz, maximum=c.max_ifbw_hz, step_hz=100)
        self.sp_power = level_spin(-10, c.min_power_dbm, c.max_power_dbm, 1.0)
        for w, sig in ((self.ed_start, "valueChanged"), (self.ed_stop, "valueChanged"),
                       (self.sp_points, "valueChanged"), (self.ed_ifbw, "valueChanged"),
                       (self.sp_power, "valueChanged")):
            getattr(w, sig).connect(self._changed)
        box.row("Start", self.ed_start)
        box.row("Stop", self.ed_stop)
        box.row("Points", self.sp_points)
        box.row("IF bandwidth", self.ed_ifbw)
        box.row("Port power", self.sp_power)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.chk_params = {}
        for p in PARAMS_2PORT:
            cb = QCheckBox(p)
            cb.setEnabled(c.ports >= 2 or p == "S11")
            cb.toggled.connect(self._changed)
            self.chk_params[p] = cb
            row.addWidget(cb)
        w = QWidget()
        w.setLayout(row)
        box.row("Measure", w)
        box.add(label("The VNA's own calibration is used: calibrate on the instrument first.", "faint", wrap=True))
        return box

    def _display_box(self) -> Section:
        box = Section("Display")
        self.cb_format = QComboBox()
        for key, text in FORMATS:
            self.cb_format.addItem(text, key)
        self.cb_format.currentIndexChanged.connect(lambda _: self._redraw())
        box.row("Format", self.cb_format)
        self.chk_autoscale = QCheckBox("Autoscale")
        self.chk_autoscale.setChecked(True)
        self.chk_autoscale.toggled.connect(lambda on: self.plot.enableAutoRange(y=on))
        box.add(self.chk_autoscale)
        return box

    def _marker_box(self) -> Section:
        box = Section("Marker")
        self.ed_marker = FreqEdit(minimum=self.caps.min_freq_hz, maximum=self.caps.max_freq_hz)
        self.ed_marker.valueChanged.connect(lambda f: (self.marker_line.setValue(f), self._update_marker()))
        box.row("Frequency", self.ed_marker)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        for text, what in (("Min", "min"), ("Max", "max"), ("−3 dB BW", "bw3")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, w=what: self.marker_search(w))
            row.addWidget(b)
        w = QWidget()
        w.setLayout(row)
        box.add(w)
        self.lbl_marker = label("—", "value", wrap=True)
        self.lbl_marker.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.add(self.lbl_marker)
        return box

    def _data_box(self) -> Section:
        box = Section("Data")
        self.btn_save = button("Save Touchstone…", icon_name="save", on_click=self.save_touchstone)
        box.add(self.btn_save)
        self.btn_loss = QPushButton("Use S21 as a loss table ▾")
        self.btn_loss.setToolTip("Turn the measured S21 (e.g. a cable) into a loss table for an analyzer, "
                                 "a generator or the mixer")
        self.loss_menu = QMenu(self.btn_loss)
        self.loss_menu.aboutToShow.connect(self._fill_loss_menu)
        self.btn_loss.setMenu(self.loss_menu)
        box.add(self.btn_loss)
        for b in (self.btn_save, self.btn_loss):
            b.setEnabled(False)
        return box

    # ---- settings -------------------------------------------------------------------------
    def _load(self, s: VnaSettings) -> None:
        self._loading = True
        try:
            self.ed_start.setValue(s.start_hz)
            self.ed_stop.setValue(s.stop_hz)
            self.sp_points.setValue(s.points)
            self.ed_ifbw.setValue(s.ifbw_hz)
            self.sp_power.setValue(s.power_dbm)
            for p, cb in self.chk_params.items():
                cb.setChecked(p in s.params)
            self.ed_marker.setValue((s.start_hz + s.stop_hz) / 2)
            self.marker_line.setValue((s.start_hz + s.stop_hz) / 2)
        finally:
            self._loading = False

    def settings_from_widgets(self) -> VnaSettings:
        params = tuple(p for p, cb in self.chk_params.items() if cb.isChecked()) or ("S11",)
        return VnaSettings(self.ed_start.value(), self.ed_stop.value(), self.sp_points.value(),
                           self.ed_ifbw.value(), self.sp_power.value(), params)

    def _changed(self, *_args) -> None:
        if not getattr(self, "_loading", False):
            self._configure_later.trigger()

    async def _apply(self) -> None:
        was_running = self.ctl.running
        if was_running:
            self.ctl.stop_continuous()
        applied = await self.ctl.configure(self.settings_from_widgets())
        self._load(applied)
        if was_running:
            self._start_loop()

    # ---- acquisition ----------------------------------------------------------------------
    def _on_run(self, on: bool) -> None:
        self.btn_run.setText("Stop" if on else "Run")
        self.btn_run.setIcon(icon("stop" if on else "play"))
        self.led.set_state("busy" if on else "ok")
        if on:
            self._start_loop()
        else:
            self.ctl.stop_continuous()
            self.lbl_rate.setText("stopped")

    def _start_loop(self) -> None:
        self.ctl.start_continuous(self._bridge.data.emit, lambda e: self._bridge.error.emit(str(e)))

    def stop(self) -> None:
        self.btn_run.setChecked(False)

    def single(self) -> None:
        self.stop()

        async def go():
            await self.ctl.configure(self.settings_from_widgets())
            self._show(await self.ctl.measure())

        tasks.run(go(), f"Sweep {self.ctl.title}")

    def _on_error(self, message: str) -> None:
        self.btn_run.setChecked(False)
        tasks.errors.failed.emit(f"Sweeping {self.ctl.title}", message)

    def _show(self, data: SParams) -> None:
        self.data = data
        self.lbl_rate.setText(f"{len(data.freqs_hz)} points · {', '.join(data.data)}")
        for b in (self.btn_save, self.btn_loss):
            b.setEnabled(True)
        self.btn_loss.setEnabled("S21" in data.data or "S12" in data.data)
        self._redraw()

    def _values(self, p: str) -> np.ndarray:
        d, fmt = self.data, self.cb_format.currentData()
        if fmt == "db":
            return d.db(p)
        if fmt in ("phase", "uphase"):
            return d.phase_deg(p, unwrap=fmt == "uphase")
        if fmt == "vswr":
            return d.vswr(p)
        return d.group_delay_s(p) * 1e9

    def _redraw(self) -> None:
        if self.data is None:
            return
        fmt = self.cb_format.currentData()
        self.plot.setLabel("left", dict(FORMATS)[fmt])
        self.empty.clear()
        self.marker_line.setVisible(True)
        self.legend.clear()  # list only what is drawn
        for p, curve in self.curves.items():
            show = p in self.data.data and not (fmt == "vswr" and p in ("S21", "S12"))
            curve.setData(self.data.freqs_hz, self._values(p)) if show else curve.setData([], [])
            if show:
                self.legend.addItem(curve, p)
        self._update_marker()

    # ---- marker ---------------------------------------------------------------------------
    def _marker_dragged(self) -> None:
        self.ed_marker.setValue(self.marker_line.value())
        self._update_marker()

    def _update_marker(self) -> None:
        if self.data is None:
            return
        f = float(self.marker_line.value())
        fs = self.data.freqs_hz
        i = int(np.clip(np.searchsorted(fs, f), 0, len(fs) - 1))
        lines = [f"{format_freq(fs[i], 10)}"]
        for p in self.data.data:
            z = self.data.data[p][i]
            lines.append(f"{p}: {20 * np.log10(abs(z) + 1e-15):7.2f} dB  {np.degrees(np.angle(z)):7.1f}°"
                         + (f"  VSWR {self.data.vswr(p)[i]:.2f}" if p in ("S11", "S22") else ""))
        self.lbl_marker.setText("\n".join(lines))

    def marker_search(self, what: str) -> None:
        if self.data is None:
            return
        p = next((x for x in ("S21", "S12", "S11", "S22") if x in self.data.data), None)
        mag = self.data.db(p)
        fs = self.data.freqs_hz
        if what in ("min", "max"):
            i = int(np.argmin(mag) if what == "min" else np.argmax(mag))
            self.marker_line.setValue(fs[i])
            self._update_marker()
            return
        i = int(np.argmax(mag))
        above = mag >= mag[i] - 3.0
        lo = i
        while lo > 0 and above[lo - 1]:
            lo -= 1
        hi = i
        while hi < len(mag) - 1 and above[hi + 1]:
            hi += 1
        self.marker_line.setValue(fs[i])
        self._update_marker()
        bw = fs[hi] - fs[lo]
        edge = "" if 0 < lo and hi < len(mag) - 1 else " (reaches the sweep edge)"
        self.lbl_marker.setText(self.lbl_marker.text() + f"\n{p} −3 dB: {format_freq(fs[lo])} – {format_freq(fs[hi])}"
                                f", BW {format_freq(bw)}, centre {format_freq((fs[lo] + fs[hi]) / 2)}{edge}")

    # ---- data -----------------------------------------------------------------------------
    def save_touchstone(self, path: str | None = None):
        if self.data is None:
            return None
        if path is None:
            one = set(self.data.data) <= {"S11"}
            ext = "s1p" if one else "s2p"
            path, _ = QFileDialog.getSaveFileName(self, "Save Touchstone", f"measurement.{ext}",
                                                  f"Touchstone (*.{ext})")
            if not path:
                return None
        out = self.data.save_touchstone(path)
        self.status.emit(f"Saved {out}")
        return out

    def loss_table(self, name: str = "VNA S21") -> CorrectionTable:
        """The measured transmission as a loss table (thinned to at most 401 points)."""
        p = "S21" if "S21" in self.data.data else "S12"
        f, loss = self.data.freqs_hz, -self.data.db(p)
        step = max(1, len(f) // 401)
        return CorrectionTable(name, list(zip(f[::step].tolist(), np.round(loss[::step], 3).tolist())),
                               source=f"{self.ctl.title}, {p}")

    def _fill_loss_menu(self) -> None:
        self.loss_menu.clear()
        targets = self._loss_targets()
        if not targets:
            self.loss_menu.addAction("Connect an analyzer or generator first").setEnabled(False)
        for title, corr, refresh in targets:
            self.loss_menu.addAction(title, lambda c=corr, r=refresh, t=title: self.send_loss(c, r, t))

    def send_loss(self, corrections, refresh, title: str) -> None:
        corrections.tables.append(self.loss_table())
        corrections.enabled = True
        refresh()
        self.status.emit(f"S21 added as a loss table to {title}")
