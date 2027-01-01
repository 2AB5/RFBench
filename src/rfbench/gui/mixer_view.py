"""Mixer page: an IF generator and an LO generator driven as one generator at RF."""

from __future__ import annotations

import logging
from typing import Callable

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QScrollArea, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from ..core.mixer import MixerConfig, MixerPlan, Upconverter, plan
from ..units import format_freq
from . import tasks, theme
from .components import ElidedLabel, Section, button, divider, label, restyle
from .corrections_box import CorrectionsBox
from .widgets import FreqEdit, level_spin

log = logging.getLogger(__name__)


class MixerView(QWidget):
    status = Signal(str)
    #: The IF / LO generators in use changed (to show who the mixer drives).
    roles_changed = Signal()

    def __init__(self, generators: Callable[[], list], parent=None):
        """``generators`` lists (title, GeneratorController) of connected generators."""
        super().__init__(parent)
        self.setObjectName("Page")
        self._generators = generators
        self.config = MixerConfig()
        self.up: Upconverter | None = None
        self.rf_hz = 12.0e9
        self._loading = False
        self._apply_later = tasks.Debouncer(0.2, self._apply, "Mixer")
        self._build()
        self._load_config()
        self._preview()

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Mixer", "h1"))
        titles.addWidget(ElidedLabel("Two generators and an external mixer as one generator at RF: the IF generator "
                               "carries the signal, the LO generator moves it to RF.", "faint"))
        head.addLayout(titles, 1)
        self.btn_rf = button("RF OFF", checkable=True, tooltip="LO on first, then IF; off in reverse order")
        self.btn_rf.setObjectName("RfSwitch")
        self.btn_rf.toggled.connect(self._on_rf)
        head.addWidget(self.btn_rf)

        inspector = QWidget()
        inspector.setObjectName("Inspector")
        iv = QVBoxLayout(inspector)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(0)
        iv.addWidget(self._instruments_box())
        iv.addWidget(self._output_box())
        iv.addWidget(self._plan_box())
        self.loss_box = CorrectionsBox(self.config.conversion_loss, "mixer", lambda: self.rf_hz,
                                       title="Conversion loss")
        self.loss_box.changed.connect(self._changed)
        iv.addWidget(self.loss_box)
        iv.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("Inspector")
        scroll.setWidget(inspector)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(360)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(16, 12, 16, 12)
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)
        self.out: dict[str, object] = {}
        rows = (("rf", "RF output"), ("lo", "LO at the mixer"), ("lo_set", "LO generator set to"),
                ("if", "IF generator"), ("image", "Image (filter it out)"), ("leak", "LO leakage"),
                ("levels", "Levels"), ("spectrum", "Spectrum"))
        for r, (key, text) in enumerate(rows):
            grid.addWidget(label(text, "muted"), r, 0)
            val = label("—", "value", wrap=True)  # long lines (levels) wrap on narrow windows
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(val, r, 1)
            self.out[key] = val
        grid.setColumnStretch(1, 1)
        rv.addLayout(grid)
        self.lbl_warn = label("", "warning", wrap=True)
        rv.addWidget(self.lbl_warn)
        self.plot = pg.PlotWidget()
        theme.style_plot(self.plot, x_label="Frequency", x_units="Hz")
        self.plot.getPlotItem().hideAxis("left")
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.setYRange(0, 1.25, padding=0)
        rv.addWidget(self.plot, 1)
        rv.addWidget(label("Set the IF generator's modulation on its own page, then press \"Use the IF "
                           "generator's signal\" here so it is mirrored when the sideband needs it.",
                           "faint", wrap=True))

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(scroll)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([380, 820])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addWidget(split, 1)

    def _instruments_box(self) -> Section:
        box = Section("Instruments")
        self.cb_if = QComboBox()
        self.cb_lo = QComboBox()
        for cb in (self.cb_if, self.cb_lo):
            cb.currentIndexChanged.connect(self._instruments_changed)
        box.row("IF generator", self.cb_if)
        box.row("LO generator", self.cb_lo)
        self.lbl_inst = label("", "faint", wrap=True)
        box.add(self.lbl_inst)
        return box

    def _output_box(self) -> Section:
        box = Section("RF output")
        self.ed_rf = FreqEdit(self.rf_hz, minimum=1e6, maximum=200e9, step_hz=10e6)
        self.ed_rf.valueChanged.connect(self._changed)
        box.row("Frequency", self.ed_rf)
        self.sp_level = level_spin(-30.0, -150, 30, 1.0)
        self.sp_level.valueChanged.connect(self._changed)
        box.row("Level", self.sp_level)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button("CW", on_click=self._cw, tooltip="Unmodulated carrier on the IF generator"))
        row.addWidget(button("Use the IF generator's signal", on_click=self._use_if_signal,
                             tooltip="Take the waveform loaded on the IF generator's page (mirrored if needed)"))
        w = QWidget()
        w.setLayout(row)
        box.add(w)
        return box

    def _plan_box(self) -> Section:
        box = Section("Frequency plan")
        self.cb_side = QComboBox()
        self.cb_side.addItem("Upper: RF = LO + IF", "upper")
        self.cb_side.addItem("Lower: RF = LO − IF (mirrored)", "lower")
        self.cb_tune = QComboBox()
        self.cb_tune.addItem("IF fixed, LO follows RF", "lo")
        self.cb_tune.addItem("LO fixed, IF follows RF", "if")
        self.ed_if = FreqEdit(self.config.if_hz, minimum=1e3, maximum=100e9, step_hz=10e6)
        self.ed_lo = FreqEdit(self.config.lo_hz, minimum=1e3, maximum=200e9, step_hz=10e6)
        self.sp_mult = QSpinBox()
        self.sp_mult.setRange(1, 8)
        self.sp_mult.setPrefix("× ")
        self.sp_mult.setToolTip("LO multiplication inside the mixer (×2 for doubler mixers)")
        self.sp_lo_level = level_spin(self.config.lo_level_dbm, -60, 30, 0.5)
        for w, sig in ((self.cb_side, "currentIndexChanged"), (self.cb_tune, "currentIndexChanged"),
                       (self.ed_if, "valueChanged"), (self.ed_lo, "valueChanged"),
                       (self.sp_mult, "valueChanged"), (self.sp_lo_level, "valueChanged")):
            getattr(w, sig).connect(self._changed)
        box.row("Sideband", self.cb_side)
        box.row("Tuning", self.cb_tune)
        box.row("IF", self.ed_if)
        box.row("LO", self.ed_lo)
        box.row("LO multiplier", self.sp_mult)
        box.row("LO drive", self.sp_lo_level)
        return box

    # ---- config <-> widgets ---------------------------------------------------------------
    def _load_config(self) -> None:
        c = self.config
        self._loading = True
        try:
            self.cb_side.setCurrentIndex(max(0, self.cb_side.findData(c.sideband)))
            self.cb_tune.setCurrentIndex(max(0, self.cb_tune.findData(c.tune)))
            self.ed_if.setValue(c.if_hz)
            self.ed_lo.setValue(c.lo_hz)
            self.sp_mult.setValue(c.lo_multiplier)
            self.sp_lo_level.setValue(c.lo_level_dbm)
            self.ed_rf.setValue(self.rf_hz)
            self.loss_box.set_corrections(c.conversion_loss)
        finally:
            self._loading = False
        self._update_enabled()

    def _read_config(self) -> None:
        c = self.config
        c.sideband = self.cb_side.currentData()
        c.tune = self.cb_tune.currentData()
        c.if_hz = self.ed_if.value()
        c.lo_hz = self.ed_lo.value()
        c.lo_multiplier = self.sp_mult.value()
        c.lo_level_dbm = self.sp_lo_level.value()
        self.rf_hz = self.ed_rf.value()

    def _update_enabled(self) -> None:
        tune_lo = self.cb_tune.currentData() == "lo"
        self.ed_if.setEnabled(tune_lo)
        self.ed_lo.setEnabled(not tune_lo)

    def refresh_instruments(self) -> None:
        gens = self._generators()
        for cb, prefer_iq in ((self.cb_if, True), (self.cb_lo, False)):
            current = cb.currentData()
            cb.blockSignals(True)
            cb.clear()
            cb.addItem("None", None)
            for title, ctl in gens:
                cb.addItem(title, ctl)
            idx = cb.findData(current) if current is not None else -1
            if idx < 0:  # first time: VSG as IF, CW-only generator as LO
                idx = next((i for i in range(1, cb.count())
                            if cb.itemData(i).capabilities.has_iq == prefer_iq), 0)
            cb.setCurrentIndex(idx)
            cb.blockSignals(False)
        self._instruments_changed()

    def showEvent(self, event) -> None:  # noqa: N802
        self.refresh_instruments()
        super().showEvent(event)

    def _instruments_changed(self) -> None:
        if_gen, lo_gen = self.cb_if.currentData(), self.cb_lo.currentData()
        old = self.up
        self.up = None
        if if_gen is not None and lo_gen is not None and if_gen is not lo_gen:
            if old is not None and old.if_gen is if_gen and old.lo_gen is lo_gen:
                self.up = old
            else:
                self.up = Upconverter(if_gen, lo_gen, self.config)
            text = ""
            if not if_gen.capabilities.has_iq:
                text = "The IF generator has no IQ: it can only make CW (modulate with the LO's pulse)."
        elif if_gen is not None and if_gen is lo_gen:
            text = "Choose two different generators."
        else:
            text = "Connect two generators: a vector generator for the IF and a CW generator for the LO."
        self.lbl_inst.setText(text)
        self.btn_rf.setEnabled(self.up is not None)
        self._preview()
        self.roles_changed.emit()

    def _changed(self, *_args) -> None:
        if self._loading:
            return
        self._read_config()
        self._update_enabled()
        if self._preview() is not None and self.up is not None:
            self._apply_later.trigger()

    # ---- plan -----------------------------------------------------------------------------
    def _preview(self) -> MixerPlan | None:
        try:
            p = self.up.preview(self.rf_hz) if self.up is not None else plan(self.config, self.rf_hz)
        except ValueError as exc:
            for k in self.out:
                self.out[k].setText("—")
            self.lbl_warn.setText(str(exc))
            self.lbl_warn.setProperty("role", "danger")
            restyle(self.lbl_warn)
            self.plot.clear()
            return None
        c = self.config
        loss = c.conversion_loss.at(self.rf_hz)
        level = self.sp_level.value()
        self.out["rf"].setText(f"{format_freq(p.rf_hz, 10)}   {level:.2f} dBm")
        self.out["lo"].setText(format_freq(p.lo_hz, 10))
        self.out["lo_set"].setText(f"{format_freq(p.lo_set_hz, 10)}"
                                   + (f"  (× {c.lo_multiplier} in the mixer)" if c.lo_multiplier > 1 else ""))
        self.out["if"].setText(format_freq(p.if_hz, 10))
        self.out["image"].setText(f"{format_freq(p.image_hz, 10)}   ({format_freq(abs(p.rf_hz - p.image_hz))} away)")
        self.out["leak"].setText(format_freq(p.lo_hz, 10))
        self.out["levels"].setText(f"IF {level + loss:.2f} dBm (conversion loss {loss:.2f} dB) · "
                                   f"LO {c.lo_level_dbm:.2f} dBm")
        self.out["spectrum"].setText("mirrored: IQ waveforms are conjugated" if p.inverted else "not mirrored")
        warn = []
        sep = abs(p.rf_hz - p.image_hz)
        if sep < 0.1 * p.rf_hz:
            warn.append(f"The image is only {format_freq(sep)} from RF: it needs a sharp filter. "
                        "A higher IF moves it further away.")
        if abs(p.lo_hz - p.rf_hz) < 0.05 * p.rf_hz:
            warn.append("LO leakage is close to RF.")
        self.lbl_warn.setText(" ".join(warn))
        self.lbl_warn.setProperty("role", "warning")
        restyle(self.lbl_warn)
        self._draw(p)
        return p

    def _draw(self, p: MixerPlan) -> None:
        pal = theme.current()
        self.plot.clear()
        items = ((p.if_hz, "IF", pal.text_muted, 0.55), (p.lo_hz, "LO", pal.warning, 0.8),
                 (p.rf_hz, "RF", pal.trace, 1.0), (p.image_hz, "image", pal.danger, 0.45))
        for f, name, color, h in items:
            self.plot.plot([f, f], [0, h], pen=pg.mkPen(color, width=3))
            t = pg.TextItem(f"{name}\n{format_freq(f)}", color=color, anchor=(0.5, 1.0))
            t.setFont(theme.mono_font(8))
            t.setPos(f, h + 0.02)
            self.plot.addItem(t)
        lo = min(f for f, *_ in items)
        hi = max(f for f, *_ in items)
        pad = 0.08 * (hi - lo or hi)
        self.plot.setXRange(max(0.0, lo - pad), hi + pad, padding=0)

    # ---- hardware -------------------------------------------------------------------------
    async def _apply(self) -> None:
        up = self.up
        if up is None:
            return
        await up.set_frequency(self.rf_hz)
        await up.set_level(self.sp_level.value())
        self.status.emit(f"Mixer: {up.plan.describe()}")

    def _on_rf(self, on: bool) -> None:
        self.btn_rf.setText("RF ON" if on else "RF OFF")
        if self.up is None:
            return

        async def go():
            if on:
                await self._apply()
            await self.up.set_rf(on)

        tasks.run(go(), "Mixer RF")

    def _cw(self) -> None:
        if self.up is not None:
            tasks.run(self.up.cw(), "Mixer CW")

    def _use_if_signal(self) -> None:
        up = self.up
        if up is None:
            return
        wf = up.if_gen.waveform
        if wf is None or up.if_gen.driver.state.mode != "iq":
            self.status.emit("The IF generator is playing CW: load a waveform on its page first")
            return
        if wf.name.endswith("(mirrored)") and up.waveform is not None:
            wf = up.waveform  # already ours: re-plan from the original
        tasks.run(up.play(wf), "Mixer signal")

    # ---- sessions -------------------------------------------------------------------------
    def session_state(self) -> dict | None:
        if self.up is None:
            return None
        return {"config": self.config.to_dict(), "rf_hz": self.rf_hz, "level_dbm": self.sp_level.value(),
                "if": str(self.up.if_gen.address), "lo": str(self.up.lo_gen.address)}

    def restore(self, d: dict | None) -> None:
        if not d:
            return
        self.config = MixerConfig.from_dict(d.get("config") or {})
        self.loss_box.corr = self.config.conversion_loss
        self.rf_hz = float(d.get("rf_hz", self.rf_hz))
        self.sp_level.blockSignals(True)
        self.sp_level.setValue(float(d.get("level_dbm", self.sp_level.value())))
        self.sp_level.blockSignals(False)
        self._load_config()
        self.refresh_instruments()
        for cb, key in ((self.cb_if, "if"), (self.cb_lo, "lo")):
            for i in range(1, cb.count()):
                if str(cb.itemData(i).address) == d.get(key):
                    cb.setCurrentIndex(i)
        if self.up is not None:
            self.up.config = self.config
        self._preview()
