"""Test sequence page: edit a JSON sequence, run it on the selected instruments, export a report."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QByteArray, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QPlainTextEdit, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import testseq
from . import tasks, theme
from .components import button, divider, label, restyle

log = logging.getLogger(__name__)

HELP = (
    "Steps: generator {frequency, level, cw, waveform, pulse {on, period} | false, rf} · analyzer {center, span, "
    "rbw, ref, detector} · wait · rf · measure: peak, peak_freq, level_at, channel_power, obw, noise_floor, "
    "harmonics, limit_line, pulse (metric: duty_cycle, width, period, prf, on_power, average_power, rise, fall, overshoot, droop, "
    "ripple, freq_offset, chirp_bw, width_std, pri_std; settings width_pct, rise_low_pct, rise_high_pct, "
    "threshold_db or threshold_dbm, ignore_dropout, min_width, max_width) "
    "with min / max · sweep {start, stop, points, level, dwell} with min / max / flatness_db. "
    'Units are allowed: "915M", "10us", "-20 dBm".'
)


class SequenceView(QWidget):
    status = Signal(str)

    def __init__(self, analyzers: Callable[[], list], generators: Callable[[], list], parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self._analyzers = analyzers
        self._generators = generators
        self.runner: testseq.SequenceRunner | None = None
        self.result: testseq.SequenceResult | None = None
        self.path: Path | None = None
        self._build()
        self.editor.setPlainText(json.dumps(testseq.EXAMPLE, indent=2))

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Test sequence", "h1"))
        titles.addWidget(label("Steps run in order; RF is switched off at the end, also on failure or stop.",
                               "faint"))
        head.addLayout(titles, 1)
        self.cb_sa = QComboBox()
        self.cb_sg = QComboBox()
        for cb in (self.cb_sa, self.cb_sg):
            cb.setMinimumWidth(190)
        head.addWidget(label("Analyzer", "muted"))
        head.addWidget(self.cb_sa)
        head.addSpacing(8)
        head.addWidget(label("Generator", "muted"))
        head.addWidget(self.cb_sg)
        head.addSpacing(12)
        self.btn_run = button("Run", icon_name="play", variant="primary", on_click=self.run)
        self.btn_stop = button("Stop", icon_name="stop", on_click=self.stop)
        self.btn_stop.setEnabled(False)
        head.addWidget(self.btn_run)
        head.addWidget(self.btn_stop)

        # Editor
        ed_box = QWidget()
        ev = QVBoxLayout(ed_box)
        ev.setContentsMargins(12, 8, 6, 12)
        bar = QHBoxLayout()
        bar.addWidget(label("Sequence (JSON)", "h2"))
        bar.addStretch(1)
        bar.addWidget(button("Example", on_click=self.load_example))
        bar.addWidget(button("Open…", icon_name="folder", on_click=self.open_file))
        bar.addWidget(button("Save…", icon_name="save", on_click=self.save_file))
        ev.addLayout(bar)
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setTabStopDistance(24)
        self.editor.textChanged.connect(self._validate)
        ev.addWidget(self.editor, 1)
        self.lbl_check = label("", "faint", wrap=True)
        ev.addWidget(self.lbl_check)
        ev.addWidget(label(HELP, "faint", wrap=True))

        # Results
        res_box = QWidget()
        rv = QVBoxLayout(res_box)
        rv.setContentsMargins(6, 8, 12, 12)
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
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Step", "Value", "Limits", "Result", "Detail"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setStretchLastSection(True)
        rv.addWidget(self.table, 1)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(ed_box)
        split.addWidget(res_box)
        split.setSizes([520, 760])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addWidget(split, 1)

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

    # ---- editing --------------------------------------------------------------------------
    def _parse(self) -> dict:
        try:
            data = json.loads(self.editor.toPlainText())
        except json.JSONDecodeError as exc:
            raise testseq.SequenceError(f"JSON error on line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
        testseq.validate(data)
        return data

    def _validate(self) -> None:
        try:
            data = self._parse()
            self.lbl_check.setText(f"{len(data['steps'])} steps · OK")
            self.lbl_check.setProperty("role", "faint")
        except testseq.SequenceError as exc:
            self.lbl_check.setText(str(exc))
            self.lbl_check.setProperty("role", "danger")
        restyle(self.lbl_check)

    def load_example(self) -> None:
        self.editor.setPlainText(json.dumps(testseq.EXAMPLE, indent=2))
        self.path = None

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open test sequence", "", "Test sequences (*.json);;All files (*)")
        if path:
            self.editor.setPlainText(Path(path).read_text(encoding="utf-8"))
            self.path = Path(path)

    def save_file(self) -> None:
        start = str(self.path) if self.path else "sequence.json"
        path, _ = QFileDialog.getSaveFileName(self, "Save test sequence", start, "Test sequences (*.json)")
        if path:
            Path(path).write_text(self.editor.toPlainText(), encoding="utf-8")
            self.path = Path(path)
            self.status.emit(f"Saved {path}")

    # ---- running --------------------------------------------------------------------------
    def run(self) -> None:
        try:
            seq = self._parse()
        except testseq.SequenceError as exc:
            tasks.errors.failed.emit("Test sequence", str(exc))
            return
        self.table.setRowCount(0)
        self._set_verdict("RUNNING", "")
        self.runner = testseq.SequenceRunner(seq, analyzer=self.cb_sa.currentData(), generator=self.cb_sg.currentData(),
                                             on_result=self._add_row)
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        tasks.run(self.runner.run(), "Test sequence", on_done=self._finished)

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()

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

    def _finished(self, res: testseq.SequenceResult) -> None:
        self.result = res
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        for b in (self.btn_html, self.btn_pdf, self.btn_csv):
            b.setEnabled(True)
        checks = res.checks
        bad = sum(1 for x in checks if not x.passed)
        summary = f"{len(checks) - bad} of {len(checks)} checks passed · {(res.finished_at or time.time()) - res.started_at:.1f} s"
        if res.error:
            summary = f"{res.error}"
        self._set_verdict(res.verdict, summary)
        self.status.emit(f"Test sequence {res.verdict}")

    def _set_verdict(self, verdict: str, summary: str) -> None:
        self.lbl_verdict.setText(verdict)
        self.lbl_summary.setText(summary)
        state = {"PASS": "pass", "FAIL": "fail", "ERROR": "fail"}.get(verdict, "")
        self.verdict.setProperty("state", state)
        self.lbl_verdict.setProperty("role", {"pass": "pass", "fail": "fail"}.get(state, "h2"))
        restyle(self.verdict)
        restyle(self.lbl_verdict)

    # ---- reports --------------------------------------------------------------------------
    def export(self, kind: str) -> None:
        res = self.result
        if res is None:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(res.started_at))
        ext = {"html": "html", "pdf": "pdf", "csv": "csv"}[kind]
        path, _ = QFileDialog.getSaveFileName(self, "Save report", f"report-{stamp}.{ext}", f"{ext.upper()} (*.{ext})")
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
