"""Sweep / list panel for a generator: step frequency or level on a timed schedule."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..core.sweep import (
    MIN_DWELL_S, StepRecord, SweepPlan, SweepResult, SweepRunner, analyzer_peak_measure, load_list_csv,
)
from ..units import format_freq
from . import tasks
from .components import button
from .widgets import FreqEdit, level_spin

log = logging.getLogger(__name__)

LIST_HELP = ("One step per line:  frequency[, level dBm[, dwell]]\n"
             "915M\n2.4G, -20\n433.92 MHz, -30, 250ms")


class SweepPanel(QGroupBox):
    """Builds a :class:`SweepPlan` from the form and runs it on the generator."""

    running_changed = Signal(bool)
    step_applied = Signal()
    finished = Signal(object)  # SweepResult
    #: The plan in the form changed (valid or not).
    plan_changed = Signal()
    #: Seconds into the current pass of the step just applied (for the plan marker).
    step_time = Signal(float)

    def __init__(self, controller, analyzers: Callable[[], list[tuple[str, Any, Any]]] | None = None,
                 parent=None):
        super().__init__("", parent)
        self.ctl = controller
        self.caps = controller.capabilities
        self.analyzers = analyzers or (lambda: [])
        self.runner: SweepRunner | None = None
        self.result: SweepResult | None = None
        self._active = False  # True from Start until the sweep has fully ended
        self._last_ui = 0.0
        self._build()
        self._update_summary()

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        c = self.caps
        v = QVBoxLayout(self)
        top = QFormLayout()
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("Frequency sweep", "frequency")
        self.cb_mode.addItem("Level sweep", "level")
        self.cb_mode.addItem("Frequency list", "list")
        top.addRow("Type", self.cb_mode)
        v.addLayout(top)

        self.stack = QStackedWidget()
        # Frequency sweep
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.ed_start = FreqEdit(900e6, minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.ed_stop = FreqEdit(930e6, minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.cb_by = QComboBox()
        self.cb_by.addItem("Number of points", "points")
        self.cb_by.addItem("Step size", "step")
        self.sp_points = QSpinBox()
        self.sp_points.setRange(1, 100_000)
        self.sp_points.setValue(7)
        self.ed_step = FreqEdit(5e6, minimum=1, maximum=c.max_freq_hz, step_hz=1e6)
        self.ed_step.setVisible(False)
        h = QHBoxLayout()
        h.addWidget(self.cb_by)
        h.addWidget(self.sp_points)
        h.addWidget(self.ed_step)
        self.cb_spacing = QComboBox()
        self.cb_spacing.addItem("Linear", "linear")
        self.cb_spacing.addItem("Logarithmic", "log")
        self.sp_f_level = level_spin(-30, c.min_level_dbm, c.max_level_dbm, 1)
        f.addRow("Start", self.ed_start)
        f.addRow("Stop", self.ed_stop)
        f.addRow(h)
        f.addRow("Spacing", self.cb_spacing)
        f.addRow("Level", self.sp_f_level)
        self.stack.addWidget(w)
        # Level sweep
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.ed_l_freq = FreqEdit(1e9, minimum=c.min_freq_hz, maximum=c.max_freq_hz)
        self.sp_l_start = level_spin(-60, c.min_level_dbm, c.max_level_dbm, 1)
        self.sp_l_stop = level_spin(-10, c.min_level_dbm, c.max_level_dbm, 1)
        self.sp_l_step = level_spin(5, 0.01, 100, 0.5, suffix=" dB")
        f.addRow("Frequency", self.ed_l_freq)
        f.addRow("Start level", self.sp_l_start)
        f.addRow("Stop level", self.sp_l_stop)
        f.addRow("Step", self.sp_l_step)
        self.stack.addWidget(w)
        # List
        w = QWidget()
        lv = QVBoxLayout(w)
        lv.setContentsMargins(0, 0, 0, 0)
        self.ed_list = QPlainTextEdit()
        self.ed_list.setPlaceholderText(LIST_HELP)
        self.ed_list.setToolTip(LIST_HELP)
        self.ed_list.setPlainText("915M\n920M\n925M")
        self.ed_list.setFixedHeight(90)
        h = QHBoxLayout()
        load = QPushButton("Load CSV…")
        load.clicked.connect(self._load_csv)
        self.sp_list_level = level_spin(-30, c.min_level_dbm, c.max_level_dbm, 1)
        self.sp_list_level.setToolTip("Level for lines that do not give one")
        h.addWidget(QLabel("Default level"))
        h.addWidget(self.sp_list_level, 1)
        h.addWidget(load)
        lv.addWidget(self.ed_list)
        lv.addLayout(h)
        self.stack.addWidget(w)
        v.addWidget(self.stack)

        common = QFormLayout()
        self.sp_dwell = QDoubleSpinBox()
        self.sp_dwell.setRange(MIN_DWELL_S * 1e3, 3_600_000)
        self.sp_dwell.setDecimals(1)
        self.sp_dwell.setSuffix(" ms")
        self.sp_dwell.setValue(500)
        self.sp_dwell.setToolTip("Time at each step. Steps of 10 ms and longer are timed accurately.")
        self.cb_dir = QComboBox()
        self.cb_dir.addItem("Up", "up")
        self.cb_dir.addItem("Down", "down")
        self.cb_dir.addItem("Up then down", "up_down")
        self.sp_repeat = QSpinBox()
        self.sp_repeat.setRange(0, 1_000_000)
        self.sp_repeat.setValue(1)
        self.sp_repeat.setSpecialValueText("Until stopped")
        self.chk_rf_off = QCheckBox("RF off when finished")
        self.chk_hw = QCheckBox("Run on the instrument (hardware timed)")
        self.chk_hw.setToolTip("The generator steps through the list itself: exact timing, no PC in the loop. "
                               f"Up to {self.caps.hw_list_max_steps} steps, one dwell time, ≥ "
                               f"{self.caps.hw_list_min_dwell_s * 1e3:g} ms.")
        self.chk_hw.setVisible(bool(self.caps.hw_list_max_steps))
        self.chk_hw.toggled.connect(self._update_summary)
        common.addRow("Dwell per step", self.sp_dwell)
        common.addRow("Direction", self.cb_dir)
        common.addRow("Repeat", self.sp_repeat)
        common.addRow(self.chk_rf_off)
        common.addRow(self.chk_hw)
        h = QHBoxLayout()
        self.chk_measure = QCheckBox("Measure with")
        self.chk_measure.setToolTip("At every step, retune the analyzer to the step frequency and record the "
                                    "peak level (frequency response / level linearity).")
        self.cb_analyzer = QComboBox()
        h.addWidget(self.chk_measure)
        h.addWidget(self.cb_analyzer, 1)
        common.addRow(h)
        v.addLayout(common)

        #: Summary, buttons and progress: placed by the parent outside any scroll area.
        self.controls = QWidget()
        cv = QVBoxLayout(self.controls)
        cv.setContentsMargins(0, 4, 0, 0)
        self.lbl_summary = QLabel()
        self.lbl_summary.setWordWrap(True)
        cv.addWidget(self.lbl_summary)
        h = QHBoxLayout()
        self.btn_start = button("Start", icon_name="play", variant="primary")
        self.btn_start.setToolTip("Switches RF on and starts stepping")
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setCheckable(True)
        self.btn_stop = button("Stop", icon_name="stop")
        self.btn_export = button("Save results…", icon_name="download")
        for b in (self.btn_start, self.btn_pause, self.btn_stop, self.btn_export):
            h.addWidget(b)
        cv.addLayout(h)
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.lbl_step = QLabel("Idle")
        self.lbl_step.setWordWrap(True)
        cv.addWidget(self.progress)
        cv.addWidget(self.lbl_step)
        v.addStretch(1)

        self.cb_mode.currentIndexChanged.connect(self._mode_changed)
        self.cb_by.currentIndexChanged.connect(self._by_changed)
        for sig in (self.ed_start.valueChanged, self.ed_stop.valueChanged, self.ed_step.valueChanged,
                    self.ed_l_freq.valueChanged, self.sp_points.valueChanged, self.sp_dwell.valueChanged,
                    self.cb_dir.currentIndexChanged, self.sp_repeat.valueChanged, self.cb_spacing.currentIndexChanged,
                    self.sp_l_start.valueChanged, self.sp_l_stop.valueChanged, self.sp_l_step.valueChanged,
                    self.ed_list.textChanged):
            sig.connect(self._update_summary)
        self.chk_measure.toggled.connect(self._refresh_analyzers)
        self.btn_start.clicked.connect(self.start)
        self.btn_pause.toggled.connect(self._pause_toggled)
        self.btn_stop.clicked.connect(self.stop)
        self.btn_export.clicked.connect(self._export)
        self._set_running(False)
        self._refresh_analyzers()

    def _mode_changed(self, i: int) -> None:
        self.stack.setCurrentIndex(i)
        self._update_summary()

    def _by_changed(self) -> None:
        by_points = self.cb_by.currentData() == "points"
        self.sp_points.setVisible(by_points)
        self.ed_step.setVisible(not by_points)
        if not by_points:
            self.cb_spacing.setCurrentIndex(0)
        self.cb_spacing.setEnabled(by_points)
        self._update_summary()

    def _refresh_analyzers(self) -> None:
        current = self.cb_analyzer.currentText()
        self.cb_analyzer.clear()
        for title, _ctl, _view in self.analyzers():
            self.cb_analyzer.addItem(title)
        if current:
            self.cb_analyzer.setCurrentText(current)
        has = self.cb_analyzer.count() > 0
        self.chk_measure.setEnabled(has)
        self.cb_analyzer.setEnabled(has)
        if not has:
            self.chk_measure.setChecked(False)
            self.chk_measure.setToolTip("Connect an analyzer to measure at each step.")

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._refresh_analyzers()

    def _load_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load frequency list", "", "CSV / text (*.csv *.txt)")
        if not path:
            return
        try:
            rows = load_list_csv(path)
        except (OSError, ValueError) as exc:
            tasks.errors.failed.emit("Load list", str(exc))
            return
        self.ed_list.setPlainText("\n".join(
            ", ".join([f"{f:.0f}"] + ([f"{lv:g}"] if lv is not None else ([""] if dw is not None else []))
                      + ([f"{dw:g}"] if dw is not None else []))
            for f, lv, dw in rows))

    # ---- plan --------------------------------------------------------------------------------
    def plan(self) -> SweepPlan:
        dwell = self.sp_dwell.value() / 1e3
        common = dict(repeat=self.sp_repeat.value(), direction=self.cb_dir.currentData(),
                      rf_off_at_end=self.chk_rf_off.isChecked())
        mode = self.cb_mode.currentData()
        if mode == "frequency":
            by_points = self.cb_by.currentData() == "points"
            return SweepPlan.frequency(
                self.ed_start.value(), self.ed_stop.value(),
                points=self.sp_points.value() if by_points else None,
                step_hz=None if by_points else self.ed_step.value(),
                level_dbm=self.sp_f_level.value(), dwell_s=dwell, spacing=self.cb_spacing.currentData(), **common)
        if mode == "level":
            return SweepPlan.level(self.ed_l_freq.value(), self.sp_l_start.value(), self.sp_l_stop.value(),
                                   self.sp_l_step.value(), dwell_s=dwell, **common)
        return SweepPlan.from_list(self.ed_list.toPlainText(), level_dbm=self.sp_list_level.value(),
                                   dwell_s=dwell, **common)

    def _update_summary(self, *_args) -> None:
        try:
            p = self.plan()
        except ValueError as exc:
            self.lbl_summary.setText(f'<span style="color:#e57373">{exc}</span>')
            self.btn_start.setEnabled(False)
            return
        c = self.caps
        problems = p.check_limits(c.min_freq_hz, c.max_freq_hz, c.min_level_dbm, c.max_level_dbm)
        per_pass = p.pass_duration_s
        repeat = "until stopped" if p.repeat == 0 else f"× {p.repeat} = {_fmt_time(p.total_duration_s)}"
        f = [s.frequency_hz for s in p.steps]
        text = (f"{len(p.steps)} steps, {format_freq(min(f))} – {format_freq(max(f))} · "
                f"{_fmt_time(per_pass)} per pass, {repeat}")
        if problems:
            text += '<br><span style="color:#e57373">' + "; ".join(problems) + "</span>"
        self.lbl_summary.setText(text)
        if self.chk_hw.isVisible() and self.chk_hw.isChecked():
            why = self.hw_problem(p)
            if why:
                text += f'<br><span style="color:#e8b04b">Instrument timing unavailable: {why}</span>'
                problems = problems + [why]
            else:
                text += "<br>Timed by the instrument."
            self.lbl_summary.setText(text)
        self.btn_start.setEnabled(not problems and not self.is_running)
        self.plan_changed.emit()

    def hw_problem(self, plan: SweepPlan) -> str:
        """Why ``plan`` cannot run as an instrument-timed list ('' = it can)."""
        c = self.caps
        if self.chk_measure.isChecked():
            return "measuring each step needs PC timing"
        dwells = {round(s.dwell_s, 6) for s in plan.steps}
        if len(dwells) > 1:
            return "all steps need the same dwell time"
        if plan.steps[0].dwell_s < c.hw_list_min_dwell_s:
            return f"dwell must be ≥ {c.hw_list_min_dwell_s * 1e3:g} ms"
        n = len(plan.pass_order()) * max(plan.repeat, 1)
        if n > c.hw_list_max_steps:
            return f"{n} steps; the instrument holds {c.hw_list_max_steps}"
        return ""

    def source(self) -> dict[str, Any]:
        """Form contents for saving in a session."""
        return {"mode": self.cb_mode.currentData(), "start_hz": self.ed_start.value(), "stop_hz": self.ed_stop.value(),
                "by": self.cb_by.currentData(), "points": self.sp_points.value(), "step_hz": self.ed_step.value(),
                "spacing": self.cb_spacing.currentData(), "f_level_dbm": self.sp_f_level.value(),
                "l_freq_hz": self.ed_l_freq.value(), "l_start_dbm": self.sp_l_start.value(),
                "l_stop_dbm": self.sp_l_stop.value(), "l_step_db": self.sp_l_step.value(),
                "list": self.ed_list.toPlainText(), "list_level_dbm": self.sp_list_level.value(),
                "dwell_ms": self.sp_dwell.value(), "direction": self.cb_dir.currentData(),
                "repeat": self.sp_repeat.value(), "rf_off_at_end": self.chk_rf_off.isChecked()}

    def load_source(self, d: dict[str, Any]) -> None:
        def combo(cb: QComboBox, value) -> None:
            i = cb.findData(value)
            if i >= 0:
                cb.setCurrentIndex(i)
        combo(self.cb_mode, d.get("mode", "frequency"))
        combo(self.cb_by, d.get("by", "points"))
        combo(self.cb_spacing, d.get("spacing", "linear"))
        combo(self.cb_dir, d.get("direction", "up"))
        for ed, key in ((self.ed_start, "start_hz"), (self.ed_stop, "stop_hz"), (self.ed_step, "step_hz"),
                        (self.ed_l_freq, "l_freq_hz")):
            if key in d:
                ed.setValue(float(d[key]))
        for sp, key in ((self.sp_points, "points"), (self.sp_f_level, "f_level_dbm"), (self.sp_l_start, "l_start_dbm"),
                        (self.sp_l_stop, "l_stop_dbm"), (self.sp_l_step, "l_step_db"),
                        (self.sp_list_level, "list_level_dbm"), (self.sp_dwell, "dwell_ms"), (self.sp_repeat, "repeat")):
            if key in d:
                sp.setValue(d[key])
        if "list" in d:
            self.ed_list.setPlainText(d["list"])
        self.chk_rf_off.setChecked(bool(d.get("rf_off_at_end", False)))
        self._update_summary()

    # ---- running -----------------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._active

    def _set_running(self, running: bool) -> None:
        self.btn_start.setEnabled(not running)
        self.btn_pause.setEnabled(running)
        self.btn_stop.setEnabled(running)
        self.btn_export.setEnabled(not running and self.result is not None and bool(self.result.records))
        for w in (self.cb_mode, self.stack, self.sp_dwell, self.cb_dir, self.sp_repeat, self.chk_rf_off,
                  self.chk_measure, self.cb_analyzer):
            w.setEnabled(not running)
        if not running:
            self.btn_pause.setChecked(False)
            self._refresh_analyzers()
            self._update_summary()
        self.running_changed.emit(running)

    def start(self) -> None:
        if self.is_running:
            return
        try:
            plan = self.plan()
        except ValueError as exc:
            tasks.errors.failed.emit("Sweep", str(exc))
            return
        measure = None
        analyzer_title = ""
        if self.chk_measure.isChecked():
            match = [a for a in self.analyzers() if a[0] == self.cb_analyzer.currentText()]
            if match:
                analyzer_title, sa_ctl, sa_view = match[0]
                if sa_view is not None:
                    sa_view.stop()  # the sweep drives the analyzer now
                measure = analyzer_peak_measure(sa_ctl, on_trace=(sa_view.show_trace if sa_view else None))
        if self.chk_hw.isVisible() and self.chk_hw.isChecked() and not self.hw_problem(plan):
            self._start_hw(plan)
            return
        self.runner = SweepRunner(self.ctl, plan, measure=measure, on_step=self._on_step)
        self.result = None
        self._active = True
        self.progress.setRange(0, 0 if plan.repeat == 0 else len(plan.pass_order()) * plan.repeat)
        self.progress.setValue(0)
        self.lbl_step.setText("Starting…")
        self._set_running(True)
        log.info("%s: sweep started (%d steps, repeat %s%s)", self.ctl.title, len(plan.steps),
                 plan.repeat or "until stopped", f", measuring with {analyzer_title}" if measure else "")
        tasks.run(self._run(), f"Sweep on {self.ctl.title}")

    async def _run(self) -> None:
        runner = self.runner
        try:
            if not self.ctl.driver.state.rf_on:
                await self.ctl.set_rf(True)
                self.step_applied.emit()
            result = await runner.run()
        finally:
            self._active = False
            self._set_running(False)
        self.result = result
        state = "finished" if result.completed else "stopped"
        late = f", worst timing {result.max_late_ms:.0f} ms late" if result.records else ""
        self.lbl_step.setText(f"Sweep {state}: {len(result.records)} steps{late}")
        self.btn_export.setEnabled(bool(result.records))
        log.info("%s: sweep %s after %d steps%s", self.ctl.title, state, len(result.records), late)
        self.step_applied.emit()
        self.finished.emit(result)

    # ---- instrument-timed list -------------------------------------------------------
    def _start_hw(self, plan: SweepPlan) -> None:
        import asyncio
        order = plan.pass_order()
        steps = [(plan.steps[i].frequency_hz, plan.steps[i].level_dbm) for i in order] * max(plan.repeat, 1)
        self._hw_stop = asyncio.Event()
        self.runner = None
        self.result = None
        self._active = True
        self._set_running(True)
        self.btn_pause.setEnabled(False)
        total_s = len(steps) * plan.steps[0].dwell_s
        self.progress.setRange(0, 0 if plan.repeat == 0 else 1000)
        log.info("%s: instrument-timed list started (%d steps)", self.ctl.title, len(steps))
        tasks.run(self._run_hw(plan, steps, total_s), f"Instrument list on {self.ctl.title}")

    async def _run_hw(self, plan: SweepPlan, steps, total_s: float) -> None:
        import asyncio
        loop = asyncio.get_running_loop()
        dwell = plan.steps[0].dwell_s
        try:
            if not self.ctl.driver.state.rf_on:
                await self.ctl.set_rf(True)
            await self.ctl.run_hw_list(steps, dwell, repeat=plan.repeat == 0)
            t0 = loop.time()
            while not self._hw_stop.is_set():
                elapsed = loop.time() - t0
                if plan.repeat != 0 and elapsed >= total_s:
                    break
                idx = int(elapsed // dwell) % len(steps)
                pass_len = len(plan.pass_order()) * dwell
                self.step_time.emit(elapsed % pass_len)
                if plan.repeat != 0:
                    self.progress.setValue(int(1000 * elapsed / total_s))
                self.lbl_step.setText(f"Instrument running · step {idx % len(plan.pass_order()) + 1}"
                                      f"/{len(plan.pass_order())} · {format_freq(steps[idx][0])}")
                try:
                    await asyncio.wait_for(self._hw_stop.wait(), 0.1)
                except asyncio.TimeoutError:
                    pass
            stopped = self._hw_stop.is_set()
        finally:
            try:
                await self.ctl.stop_hw_list()
            finally:
                if plan.rf_off_at_end:
                    await self.ctl.set_rf(False)
                self._active = False
                self._set_running(False)
        self.lbl_step.setText("Instrument list stopped" if stopped else "Instrument list finished")
        self.step_applied.emit()

    def _on_step(self, rec: StepRecord, count: int, total: int | None) -> None:
        self.progress.setValue(count if total else 0)
        if self.runner is not None:
            pass_s = self.runner.plan.pass_duration_s
            self.step_time.emit(rec.planned_s % pass_s if pass_s else 0.0)
        now = time.monotonic()
        if now - self._last_ui < 0.05 and (total is None or count < total):
            return  # keep fast sweeps from flooding the GUI
        self._last_ui = now
        plan = self.runner.plan if self.runner else None
        passes = "" if not plan else (f"pass {rec.pass_index + 1}" + ("" if plan.repeat == 0 else f"/{plan.repeat}"))
        measured = "" if rec.measured_dbm is None else f" → measured {rec.measured_dbm:.2f} dBm"
        self.lbl_step.setText(f"{passes} · step {rec.step_index + 1}/{len(plan.steps) if plan else '?'} · "
                              f"{format_freq(rec.frequency_hz)}, {rec.level_dbm:.2f} dBm{measured}")
        self.step_applied.emit()

    def _pause_toggled(self, on: bool) -> None:
        if not self.runner:
            return
        if on:
            self.runner.pause()
            self.btn_pause.setText("Resume")
            self.lbl_step.setText(self.lbl_step.text() + " · paused")
        else:
            self.runner.resume()
            self.btn_pause.setText("Pause")

    def stop(self) -> None:
        if self.runner:
            self.runner.stop()
        ev = getattr(self, "_hw_stop", None)
        if ev is not None:
            ev.set()

    def _export(self) -> None:
        if not self.result or not self.result.records:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save sweep results", "sweep_results.csv", "CSV (*.csv)")
        if path:
            out = self.result.save_csv(path)
            log.info("Saved %s", out)

    def export_to(self, path: str | Path) -> Path | None:
        return self.result.save_csv(path) if self.result and self.result.records else None


def _fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "∞"
    if seconds < 1:
        return f"{seconds * 1e3:.0f} ms"
    if seconds < 120:
        return f"{seconds:.3g} s"
    if seconds < 7200:
        return f"{seconds / 60:.3g} min"
    return f"{seconds / 3600:.3g} h"
