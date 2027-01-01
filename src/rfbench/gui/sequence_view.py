"""Test bench page: build a sequence (form or JSON), run it on a DUT, keep the history.

* Engineering view: step editor | run (DUT details, results, reports) and history.
* Production view: serial number in, big PASS / FAIL out, every run saved to history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QByteArray, QSettings, QSize, QStandardPaths, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QImage, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QSplitter, QStackedWidget, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import testseq
from ..core.history import ResultsStore, export_csv, yield_stats
from . import tasks, theme
from .components import ElidedLabel, button, divider, label, restyle
from .step_editor import StepEditor

log = logging.getLogger(__name__)

HELP = (
    "Steps: generator {frequency, level, cw, waveform, pulse {on, period} | false, rf} · analyzer {center, span, "
    "rbw, ref, detector} · wait · rf · prompt · measure: peak, peak_freq, level_at, channel_power, obw, "
    "noise_floor, harmonics, limit_line, pulse (metric: duty_cycle, width, period, prf, on_power, average_power, "
    "rise, fall, overshoot, droop, ripple, freq_offset, chirp_bw, width_std, pri_std) with min / max · "
    "sweep {start, stop, points, level, dwell} with min / max / flatness_db. "
    'Units are allowed: "915M", "10us", "-20 dBm".'
)
HISTORY_COLUMNS = ("Time", "Serial", "Model", "Result", "Sequence", "Operator", "Failed checks")


def default_results_dir() -> Path:
    env = os.environ.get("RFBENCH_RESULTS_DIR")
    if env:
        return Path(env)
    docs = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
    return Path(docs) / "RF Bench" / "results"


class SequenceView(QWidget):
    status = Signal(str)

    def __init__(self, analyzers: Callable[[], list], generators: Callable[[], list], parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self._analyzers = analyzers
        self._generators = generators
        self.runner: testseq.SequenceRunner | None = None
        self.result: testseq.SequenceResult | None = None
        self.last_saved: Path | None = None
        self.path: Path | None = None
        self.seq: dict = {}
        self._json_busy = False
        self._prompt_box: QMessageBox | None = None
        self._session_counts = {"PASS": 0, "FAIL": 0}
        settings = QSettings()
        root = os.environ.get("RFBENCH_RESULTS_DIR") or settings.value("bench/results_dir", str(default_results_dir()))
        self.store = ResultsStore(root)
        self._build()
        self.ed_model.setText(settings.value("bench/model", ""))
        self.ed_operator.setText(settings.value("bench/operator", ""))
        self.load_sequence(json.loads(json.dumps(testseq.EXAMPLE)))

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Test sequence", "h1"))
        titles.addWidget(ElidedLabel("Steps run in order; RF is switched off at the end, also on failure or stop.",
                               "faint"))
        head.addLayout(titles, 1)
        self.cb_sa = QComboBox()
        self.cb_sg = QComboBox()
        for cb in (self.cb_sa, self.cb_sg):
            cb.setMinimumWidth(130)
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(14)
        head.addWidget(label("Analyzer", "muted"))
        head.addWidget(self.cb_sa)
        head.addSpacing(8)
        head.addWidget(label("Generator", "muted"))
        head.addWidget(self.cb_sg)
        head.addSpacing(12)
        self.btn_prod = button("Production mode", checkable=True,
                               tooltip="Operator screen: scan a serial, run, PASS / FAIL, next unit")
        self.btn_prod.toggled.connect(self.set_production)
        head.addWidget(self.btn_prod)
        self.btn_run = button("Run", icon_name="play", variant="primary", on_click=self.run)
        self.btn_stop = button("Stop", icon_name="stop", on_click=self.stop)
        self.btn_stop.setEnabled(False)
        head.addWidget(self.btn_run)
        head.addWidget(self.btn_stop)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._engineering())
        self.stack.addWidget(self._production())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addWidget(self.stack, 1)

    def _engineering(self) -> QWidget:
        ed_box = QWidget()
        ev = QVBoxLayout(ed_box)
        ev.setContentsMargins(12, 8, 6, 12)
        bar = QHBoxLayout()
        bar.addWidget(label("Sequence", "h2"))
        bar.addStretch(1)
        bar.addWidget(button("New", on_click=self.new_sequence))
        bar.addWidget(button("Example", on_click=self.load_example))
        bar.addWidget(button("Open…", icon_name="folder", on_click=self.open_file))
        bar.addWidget(button("Save…", icon_name="save", on_click=self.save_file))
        ev.addLayout(bar)
        self.ed_tabs = QTabWidget()
        self.ed_tabs.setDocumentMode(True)
        self.steps = StepEditor()
        self.steps.changed.connect(self._steps_changed)
        self.ed_tabs.addTab(self.steps, "Steps")
        json_box = QWidget()
        jv = QVBoxLayout(json_box)
        jv.setContentsMargins(0, 6, 0, 0)
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setTabStopDistance(24)
        self.editor.textChanged.connect(self._json_changed)
        jv.addWidget(self.editor, 1)
        jv.addWidget(label(HELP, "faint", wrap=True))
        self.ed_tabs.addTab(json_box, "JSON")
        ev.addWidget(self.ed_tabs, 1)
        self.lbl_check = label("", "faint", wrap=True)
        ev.addWidget(self.lbl_check)

        self.res_tabs = QTabWidget()
        self.res_tabs.setDocumentMode(True)
        self.res_tabs.addTab(self._run_tab(), "Run")
        self.res_tabs.addTab(self._history_tab(), "History")
        self.res_tabs.currentChanged.connect(lambda i: self.refresh_history() if i == 1 else None)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 8, 12, 12)
        rv.addWidget(self.res_tabs)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(ed_box)
        split.addWidget(right)
        split.setSizes([520, 760])
        return split

    def _run_tab(self) -> QWidget:
        w = QWidget()
        rv = QVBoxLayout(w)
        rv.setContentsMargins(0, 8, 0, 0)
        dut = QFrame()
        dut.setObjectName("Verdict")
        f = QFormLayout(dut)
        f.setContentsMargins(12, 8, 12, 8)
        self.ed_model = QLineEdit()
        self.ed_serial = QLineEdit()
        self.ed_operator = QLineEdit()
        self.ed_notes = QLineEdit()
        for ed, ph in ((self.ed_model, "e.g. LNA-2G4 rev B"), (self.ed_serial, "unit serial number"),
                       (self.ed_operator, "initials"), (self.ed_notes, "optional")):
            ed.setPlaceholderText(ph)
        row = QHBoxLayout()
        row.addWidget(self.ed_model, 1)
        row.addWidget(label("Serial", "muted"))
        row.addWidget(self.ed_serial, 1)
        f.addRow(label("Model", "muted"), row)
        row = QHBoxLayout()
        row.addWidget(self.ed_operator, 1)
        row.addWidget(label("Notes", "muted"))
        row.addWidget(self.ed_notes, 2)
        f.addRow(label("Operator", "muted"), row)
        self.chk_save = QCheckBox("Save every run to the history")
        self.chk_save.setChecked(QSettings().value("bench/autosave", True, type=bool))
        self.chk_save.toggled.connect(lambda on: QSettings().setValue("bench/autosave", on))
        self.lbl_dir = ElidedLabel("", "faint", mode=Qt.ElideMiddle)
        self.lbl_dir.setMinimumWidth(140)
        row = QHBoxLayout()
        row.addWidget(self.chk_save)
        row.addStretch(1)
        row.addWidget(self.lbl_dir)
        row.addWidget(button("Folder…", on_click=self.choose_results_dir))
        f.addRow(row)
        rv.addWidget(dut)
        self._update_dir_label()

        bar = QHBoxLayout()
        bar.addWidget(label("Results", "h2"))
        bar.addStretch(1)
        self.btn_html = button("Report HTML…", icon_name="download", on_click=lambda: self.export("html"))
        self.btn_pdf = button("PDF…", on_click=lambda: self.export("pdf"))
        self.btn_csv = button("CSV…", on_click=lambda: self.export("csv"))
        for b in (self.btn_html, self.btn_pdf, self.btn_csv):
            b.setEnabled(False)
            bar.addWidget(b)
        rv.addLayout(bar)
        self.verdict = QFrame()
        self.verdict.setObjectName("Verdict")
        vh = QHBoxLayout(self.verdict)
        vh.setContentsMargins(12, 8, 12, 8)
        self.lbl_verdict = label("Not run", "h2")
        self.lbl_summary = label("", "muted")
        vh.addWidget(self.lbl_verdict)
        vh.addSpacing(12)
        vh.addWidget(self.lbl_summary, 1)
        rv.addWidget(self.verdict)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        rv.addWidget(self.progress)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Step", "Value", "Limits", "Result", "Detail"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setStretchLastSection(True)
        rv.addWidget(self.table, 1)
        return w

    def _history_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("Filter by serial, model, sequence or operator")
        self.ed_filter.textChanged.connect(lambda _: self.refresh_history())
        bar.addWidget(self.ed_filter, 1)
        bar.addWidget(button("Refresh", on_click=self.refresh_history))
        bar.addWidget(button("Open report", on_click=self.open_selected_report))
        bar.addWidget(button("Export CSV…", on_click=self.export_history))
        bar.addWidget(button("", icon_name="folder", tooltip="Open the results folder",
                             on_click=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.root)))))
        v.addLayout(bar)
        self.lbl_stats = label("", "value", wrap=True)
        v.addWidget(self.lbl_stats)
        self.history = QTableWidget(0, len(HISTORY_COLUMNS))
        self.history.setHorizontalHeaderLabels(HISTORY_COLUMNS)
        self.history.verticalHeader().setVisible(False)
        self.history.setEditTriggers(QTableWidget.NoEditTriggers)
        self.history.setSelectionBehavior(QTableWidget.SelectRows)
        self.history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.history.horizontalHeader().setStretchLastSection(True)
        self.history.cellDoubleClicked.connect(lambda *_: self.open_selected_report())
        v.addWidget(self.history, 1)
        v.addWidget(label("Yield counts each serial once (its latest run); first pass counts its first run. "
                          "Double-click a run to open its report.", "faint", wrap=True))
        self._history_entries = []
        return w

    def _production(self) -> QWidget:
        w = QWidget()
        outer = QHBoxLayout(w)
        outer.setContentsMargins(40, 24, 40, 24)
        main = QVBoxLayout()
        main.setSpacing(14)
        self.lbl_p_seq = label("", "h1")
        main.addWidget(self.lbl_p_seq)
        self.lbl_p_who = label("", "muted", wrap=True)
        main.addWidget(self.lbl_p_who)
        row = QHBoxLayout()
        self.ed_p_serial = QLineEdit()
        self.ed_p_serial.setPlaceholderText("Scan or type the serial number, then Enter")
        big = QFont(self.ed_p_serial.font())
        big.setPointSizeF(max(big.pointSizeF(), 9.0) * 1.8)
        self.ed_p_serial.setFont(big)
        self.ed_p_serial.setMinimumHeight(52)
        self.ed_p_serial.returnPressed.connect(self.run)
        row.addWidget(self.ed_p_serial, 1)
        self.btn_p_start = button("Start", icon_name="play", variant="primary", on_click=self.run)
        self.btn_p_start.setMinimumHeight(52)
        row.addWidget(self.btn_p_start)
        main.addLayout(row)
        self.p_verdict = QFrame()
        self.p_verdict.setObjectName("Verdict")
        self.p_verdict.setMinimumHeight(220)
        pv = QVBoxLayout(self.p_verdict)
        self.lbl_p_verdict = label("READY", "h1")
        self.lbl_p_verdict.setAlignment(Qt.AlignCenter)
        pv.addWidget(self.lbl_p_verdict, 1)
        self.lbl_p_detail = label("", "muted", wrap=True)
        self.lbl_p_detail.setAlignment(Qt.AlignCenter)
        pv.addWidget(self.lbl_p_detail)
        self.p_progress = QProgressBar()
        self.p_progress.setVisible(False)
        pv.addWidget(self.p_progress)
        main.addWidget(self.p_verdict, 1)
        self.lbl_p_counts = label("", "h2")
        main.addWidget(self.lbl_p_counts)
        outer.addLayout(main, 3)
        side = QVBoxLayout()
        side.addWidget(label("Recent units", "eyebrow"))
        self.p_recent = QListWidget()
        self.p_recent.setFont(theme.mono_font(10))
        side.addWidget(self.p_recent, 1)
        side.addWidget(button("Reset counters", on_click=self._reset_counts))
        outer.addSpacing(24)
        outer.addLayout(side, 1)
        return w

    # ---- instruments ----------------------------------------------------------------------
    def refresh_instruments(self) -> None:
        for cb, items in ((self.cb_sa, self._analyzers()), (self.cb_sg, self._generators())):
            current = cb.currentText()
            cb.blockSignals(True)
            cb.clear()
            cb.addItem("None", None)
            for title, ctl in items:
                cb.addItem(title, ctl)
            idx = cb.findText(current)
            cb.setCurrentIndex(idx if idx >= 0 else min(1, cb.count() - 1))
            cb.blockSignals(False)

    def showEvent(self, event) -> None:  # noqa: N802
        self.refresh_instruments()
        super().showEvent(event)

    # ---- sequence editing -----------------------------------------------------------------
    def load_sequence(self, seq: dict) -> None:
        self.seq = seq
        self.steps.set_sequence(seq)
        self._write_json()
        self._validate()

    def _write_json(self) -> None:
        self._json_busy = True
        self.editor.setPlainText(json.dumps(self.seq, indent=2))
        self._json_busy = False

    def _steps_changed(self) -> None:
        self._write_json()
        self._validate()

    def _json_changed(self) -> None:
        if self._json_busy:
            return
        try:
            data = self._parse()
        except testseq.SequenceError as exc:
            self._show_check(str(exc), ok=False)
            return
        self.seq = data
        self.steps.set_sequence(data, keep_row=True)
        self._show_check(f"{len(data['steps'])} steps · OK", ok=True)

    def _parse(self) -> dict:
        try:
            data = json.loads(self.editor.toPlainText())
        except json.JSONDecodeError as exc:
            raise testseq.SequenceError(f"JSON error on line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
        testseq.validate(data)
        return data

    def _validate(self) -> bool:
        try:
            testseq.validate(self.seq)
            self._parse()  # the JSON tab may hold an unfinished edit
        except testseq.SequenceError as exc:
            self._show_check(str(exc), ok=False)
            return False
        self._show_check(f"{len(self.seq['steps'])} steps · OK", ok=True)
        return True

    def _show_check(self, text: str, ok: bool) -> None:
        self.lbl_check.setText(text)
        self.lbl_check.setProperty("role", "faint" if ok else "danger")
        restyle(self.lbl_check)
        self.lbl_p_seq.setText(self.seq.get("name", "Test sequence"))

    def new_sequence(self) -> None:
        self.path = None
        self.load_sequence({"name": "New sequence", "steps": [{"prompt": "Connect the DUT"}, {"rf": False}]})

    def load_example(self) -> None:
        self.path = None
        self.load_sequence(json.loads(json.dumps(testseq.EXAMPLE)))

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open test sequence", "", "Test sequences (*.json);;All files (*)")
        if path:
            self.open_path(path)

    def open_path(self, path: str | Path) -> None:
        self.editor.setPlainText(Path(path).read_text(encoding="utf-8"))  # parsed by the JSON tab
        self.path = Path(path)

    def save_file(self) -> None:
        start = str(self.path) if self.path else "sequence.json"
        path, _ = QFileDialog.getSaveFileName(self, "Save test sequence", start, "Test sequences (*.json)")
        if path:
            Path(path).write_text(json.dumps(self.seq, indent=2), encoding="utf-8")
            self.path = Path(path)
            self.status.emit(f"Saved {path}")

    # ---- running --------------------------------------------------------------------------
    @property
    def production(self) -> bool:
        return self.stack.currentIndex() == 1

    def dut(self) -> dict[str, str]:
        serial = self.ed_p_serial.text() if self.production else self.ed_serial.text()
        return {"model": self.ed_model.text().strip(), "serial": serial.strip(),
                "operator": self.ed_operator.text().strip(),
                "notes": "" if self.production else self.ed_notes.text().strip()}

    def run(self) -> None:
        if self.runner is not None:
            return
        if not self._validate():
            tasks.errors.failed.emit("Test sequence", self.lbl_check.text())
            return
        dut = self.dut()
        if self.production and not dut["serial"]:
            self.ed_p_serial.setFocus()
            self.status.emit("Enter the serial number first")
            return
        settings = QSettings()
        settings.setValue("bench/model", dut["model"])
        settings.setValue("bench/operator", dut["operator"])
        seq = json.loads(json.dumps(self.seq))
        self.table.setRowCount(0)
        self._set_verdict("RUNNING", "")
        self.lbl_p_detail.setText(dut["serial"])
        self.runner = testseq.SequenceRunner(seq, analyzer=self.cb_sa.currentData(), generator=self.cb_sg.currentData(),
                                             on_result=self._add_row, on_prompt=self._prompt, dut=dut)
        self._running(True)
        tasks.run(self._run(self.runner, seq), "Test sequence", on_done=self._finished)

    async def _run(self, runner: testseq.SequenceRunner, seq: dict) -> testseq.SequenceResult:
        try:
            res = await runner.run()
        except BaseException:
            self.runner = None
            self._running(False)
            self._set_verdict("ERROR", "")
            raise
        self.last_saved = None
        if self.production or self.chk_save.isChecked():
            try:
                self.last_saved = await asyncio.to_thread(self.store.save, res, seq)
            except OSError as exc:
                log.error("Could not save the run to %s: %s", self.store.root, exc)
                self.status.emit(f"Could not save the run: {exc}")
        return res

    def _running(self, on: bool) -> None:
        self.btn_run.setEnabled(not on)
        self.btn_stop.setEnabled(on)
        self.btn_p_start.setEnabled(not on)
        self.ed_p_serial.setReadOnly(on)
        self.btn_prod.setEnabled(not on)

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()
            if self._prompt_box is not None:
                self._prompt_box.done(QMessageBox.Abort)

    async def _prompt(self, text: str) -> bool:
        """Ask the operator to continue or abort (non-modal: the event loop keeps running)."""
        fut = asyncio.get_running_loop().create_future()
        box = QMessageBox(QMessageBox.Information, "Operator", text, QMessageBox.Ok | QMessageBox.Abort, self)
        box.button(QMessageBox.Ok).setText("Continue")
        box.setDefaultButton(QMessageBox.Ok)
        box.finished.connect(lambda code: fut.done() or fut.set_result(code == QMessageBox.Ok))
        self._prompt_box = box
        self.lbl_p_detail.setText(text)
        box.open()
        try:
            return await fut
        finally:
            self._prompt_box = None
            box.deleteLater()

    def _add_row(self, r: testseq.StepResult) -> None:
        p = theme.current()
        row = self.table.rowCount()
        self.table.insertRow(row)
        verdict = {True: "PASS", False: "FAIL", None: ""}[r.passed]
        for col, text in enumerate((str(r.index), r.name, r.value_text() if r.value is not None else "",
                                    r.limits_text(), verdict, r.detail)):
            item = QTableWidgetItem(text)
            if col == 4 and r.passed is not None:
                item.setForeground(QColor(p.success if r.passed else p.danger))
            if col == 5:
                item.setToolTip(text)
            self.table.setItem(row, col, item)
        self.table.scrollToBottom()
        checks = [x for x in self.runner.result.results if x.passed is not None] if self.runner else []
        bad = sum(1 for x in checks if not x.passed)
        self.lbl_summary.setText(f"step {r.index} · {len(checks) - bad} passed, {bad} failed")
        total = len(self.seq["steps"])
        self.lbl_p_detail.setText(f"Step {r.index} of {total}: {r.name}")
        for bar in (self.progress, self.p_progress):
            bar.setRange(0, total)
            bar.setValue(min(r.index, total))

    def _finished(self, res: testseq.SequenceResult) -> None:
        self.runner = None
        self._running(False)
        self.result = res
        for b in (self.btn_html, self.btn_pdf, self.btn_csv):
            b.setEnabled(True)
        checks = res.checks
        bad = sum(1 for x in checks if not x.passed)
        summary = f"{len(checks) - bad} of {len(checks)} checks passed · {(res.finished_at or time.time()) - res.started_at:.1f} s"
        if res.error:
            summary = f"{res.error}"
        if self.last_saved is not None:
            summary += f" · saved {self.last_saved.name}"
        self._set_verdict(res.verdict, summary)
        if res.verdict in self._session_counts:
            self._session_counts[res.verdict] += 1
        failed = [x.name for x in checks if not x.passed]
        detail = res.error or ("Failed: " + ", ".join(failed) if failed else f"{len(checks)} checks passed")
        self.lbl_p_detail.setText(f"{res.dut.get('serial', '')} · {detail}")
        item = QListWidgetItem(f"{res.verdict:<7} {res.dut.get('serial', '—')}   "
                               f"{time.strftime('%H:%M', time.localtime(res.started_at))}")
        p = theme.current()
        item.setForeground(QColor(p.success if res.verdict == "PASS" else p.danger))
        self.p_recent.insertItem(0, item)
        while self.p_recent.count() > 50:
            self.p_recent.takeItem(self.p_recent.count() - 1)
        self._update_counts()
        if self.res_tabs.currentIndex() == 1:
            self.refresh_history()
        if self.production:
            self.ed_p_serial.clear()
            self.ed_p_serial.setFocus()
        self.status.emit(f"Test sequence {res.verdict}")

    def _set_verdict(self, verdict: str, summary: str) -> None:
        for bar in (self.progress, self.p_progress):  # a progress bar only while running
            bar.setVisible(verdict == "RUNNING")
            if verdict == "RUNNING":
                bar.setRange(0, max(1, len(self.seq.get("steps", []))))
                bar.setValue(0)
        self.lbl_verdict.setText(verdict)
        self.lbl_summary.setText(summary)
        state = {"PASS": "pass", "FAIL": "fail", "ERROR": "fail"}.get(verdict, "")
        for frame, lbl, base in ((self.verdict, self.lbl_verdict, "h2"), (self.p_verdict, self.lbl_p_verdict, "h1")):
            frame.setProperty("state", state)
            lbl.setProperty("role", {"pass": "pass", "fail": "fail"}.get(state, base))
            restyle(frame)
            restyle(lbl)
        self.lbl_p_verdict.setText(verdict)
        f = QFont(self.lbl_p_verdict.font())  # after restyle: the role's stylesheet resets the size
        f.setPointSizeF(60)
        f.setBold(True)
        self.lbl_p_verdict.setFont(f)
        self.lbl_p_verdict.setStyleSheet("font-size: 60pt; font-weight: 700;")

    # ---- production mode ------------------------------------------------------------------
    def set_production(self, on: bool) -> None:
        if on and not self._validate():
            self.btn_prod.blockSignals(True)
            self.btn_prod.setChecked(False)
            self.btn_prod.blockSignals(False)
            tasks.errors.failed.emit("Production mode", "Fix the sequence first: " + self.lbl_check.text())
            return
        self.stack.setCurrentIndex(1 if on else 0)
        self.btn_run.setVisible(not on)
        self.btn_prod.setText("Exit production mode" if on else "Production mode")
        if on:
            dut = self.dut()
            who = " · ".join(x for x in (dut["model"] and f"Model {dut['model']}",
                                         dut["operator"] and f"Operator {dut['operator']}") if x)
            self.lbl_p_who.setText((who + " · " if who else "") + f"results saved to {self.store.root}")
            self._set_verdict("READY", self.lbl_summary.text())
            self.lbl_p_detail.setText("Every run is saved to the history.")
            self._update_counts()
            self.ed_p_serial.setFocus()

    def _update_counts(self) -> None:
        p, f = self._session_counts["PASS"], self._session_counts["FAIL"]
        n = p + f
        self.lbl_p_counts.setText(f"This session: {p} passed · {f} failed"
                                  + (f" · {100 * p / n:.1f} % pass" if n else ""))

    def _reset_counts(self) -> None:
        self._session_counts = {"PASS": 0, "FAIL": 0}
        self.p_recent.clear()
        self._update_counts()

    # ---- history --------------------------------------------------------------------------
    def _update_dir_label(self) -> None:
        self.lbl_dir.setText(str(self.store.root))
        self.lbl_dir.setToolTip(str(self.store.root))

    def choose_results_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Results folder", str(self.store.root))
        if path:
            self.set_results_dir(path)

    def set_results_dir(self, path: str | Path) -> None:
        self.store = ResultsStore(path)
        QSettings().setValue("bench/results_dir", str(path))
        self._update_dir_label()
        self.refresh_history()

    def refresh_history(self) -> None:
        entries = self.store.entries()
        q = self.ed_filter.text().strip().lower()
        if q:
            entries = [e for e in entries if q in " ".join((e.serial, e.model, e.sequence, e.operator)).lower()]
        self._history_entries = entries
        p = theme.current()
        self.history.setRowCount(len(entries))
        for r, e in enumerate(entries):
            cells = (time.strftime("%Y-%m-%d %H:%M", time.localtime(e.started_at)), e.serial, e.model, e.verdict,
                     e.sequence, e.operator, ", ".join(e.failed))
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 3:
                    item.setForeground(QColor(p.success if e.verdict == "PASS" else p.danger))
                self.history.setItem(r, c, item)
        st = yield_stats(entries)
        if st["units"]:
            self.lbl_stats.setText(f"{st['runs']} runs · {st['units']} units · {st['passed']} pass / "
                                   f"{st['failed']} fail · yield {st['yield_pct']:.1f} % · "
                                   f"first pass {st['first_pass_pct']:.1f} %"
                                   + (f" · {st['stopped']} stopped (not counted)" if st["stopped"] else ""))
        else:
            self.lbl_stats.setText(f"No runs in {self.store.root} yet")

    def _selected_entry(self):
        rows = {i.row() for i in self.history.selectedItems()}
        return self._history_entries[rows.pop()] if len(rows) == 1 else None

    def open_selected_report(self) -> None:
        e = self._selected_entry()
        if e is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(e.report)))

    def export_history(self) -> None:
        if not self._history_entries:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export history", "history.csv", "CSV (*.csv)")
        if path:
            out = export_csv(self._history_entries, path)
            self.status.emit(f"Saved {out}")

    # ---- reports --------------------------------------------------------------------------
    def export(self, kind: str) -> None:
        res = self.result
        if res is None:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(res.started_at))
        serial = res.dut.get("serial")
        ext = {"html": "html", "pdf": "pdf", "csv": "csv"}[kind]
        name = f"report-{serial + '-' if serial else ''}{stamp}.{ext}"
        path, _ = QFileDialog.getSaveFileName(self, "Save report", name, f"{ext.upper()} (*.{ext})")
        if not path:
            return
        if kind == "html":
            out = res.save_html(path)
        elif kind == "csv":
            out = res.save_csv(path)
        else:
            out = save_pdf(res, path)
        self.status.emit(f"Saved {out}")


def save_pdf(res: testseq.SequenceResult, path: str | Path) -> Path:
    """Render the HTML report to PDF with Qt (embedded plots included)."""
    import base64
    import re
    html = res.to_html()
    doc = QTextDocument()
    # QTextDocument does not load data: URLs by itself: register each image as a resource.
    for i, b64 in enumerate(re.findall(r'src="data:image/png;base64,([^"]+)"', html)):
        img = QImage.fromData(QByteArray(base64.b64decode(b64)), "PNG")
        name = f"plot{i}.png"
        doc.addResource(QTextDocument.ImageResource, QUrl(name), img)
        html = html.replace(f"data:image/png;base64,{b64}", name, 1)
    doc.setHtml(html)
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(110)
    doc.setPageSize(QSize(writer.width(), writer.height()).toSizeF())
    doc.print_(writer)
    return Path(path)
