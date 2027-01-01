"""IQ recordings page: open, inspect, annotate and save SigMF (and other IQ) files."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QGraphicsRectItem, QHBoxLayout, QLineEdit, QScrollArea, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import iqfile, iqview, pulse
from ..instruments.base import IQCapture
from ..units import format_freq
from . import tasks, theme
from .components import ElidedLabel, PlotMessage, Section, button, divider, format_seconds, label
from .waterfall import _colormap

log = logging.getLogger(__name__)

SAVE_FILTER = "SigMF recording (*.sigmf-meta);;SigMF archive (*.sigmf)"
ANN_COLUMNS = ("Label", "Start", "Length", "Frequency", "Comment")


def recording_from_capture(cap: IQCapture) -> iqfile.IQRecording:
    import datetime as dt
    meta = {"rfbench:ref_level_dbm": cap.ref_level_dbm, "rfbench:bandwidth_hz": cap.bandwidth_hz}
    if cap.source:
        meta["core:hw"] = cap.source
    stamp = dt.datetime.fromtimestamp(cap.timestamp, dt.timezone.utc).isoformat().replace("+00:00", "Z")
    return iqfile.IQRecording(np.asarray(cap.iq, dtype=np.complex64), cap.sample_rate_hz, cap.center_hz, True,
                              cap.source, None, meta=meta, datatype="cf32_le",
                              captures=[{"core:sample_start": 0, "core:frequency": cap.center_hz,
                                         "core:datetime": stamp}])


def _fmt_s(v: float) -> str:
    return format_seconds(float(f"{v:.6g}"))


class IQViewer(QWidget):
    status = Signal(str)

    def __init__(self, captures: Callable[[], list[tuple[str, object]]] | None = None, parent=None):
        """``captures`` lists (title, TimeView) of connected analyzers, for "From analyzer"."""
        super().__init__(parent)
        self.setObjectName("Page")
        self._captures = captures or (lambda: [])
        self.rec: iqfile.IQRecording | None = None
        self._overlays: list = []
        self._busy = False
        self._spectrum_later = QTimer(self)
        self._spectrum_later.setSingleShot(True)
        self._spectrum_later.setInterval(150)
        self._spectrum_later.timeout.connect(self._update_spectrum)
        self._build()

    # ---- UI -------------------------------------------------------------------------------
    def _build(self) -> None:
        p = theme.current()
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.lbl_title = ElidedLabel("IQ recordings", "h1")
        titles.addWidget(self.lbl_title)
        self.lbl_sub = ElidedLabel("Open a SigMF, WAV, NumPy or raw cf32 file, or take the last capture from an "
                             "analyzer's Time / pulse tab.", "faint")
        titles.addWidget(self.lbl_sub)
        head.addLayout(titles, 1)
        head.addWidget(button("Open…", icon_name="folder", on_click=self.open_dialog))
        head.addWidget(button("From analyzer", on_click=self.from_analyzer,
                              tooltip="Last capture of a connected analyzer (with its pulse measurements)"))
        self.btn_save = button("Save as SigMF…", variant="primary", on_click=self.save_dialog)
        head.addWidget(self.btn_save)

        self.spec_plot = pg.PlotWidget()
        theme.style_plot(self.spec_plot, x_label="Time", x_units="s", y_label="Frequency", y_units="Hz")
        self.image = pg.ImageItem(axisOrder="row-major")
        self.image.setLookupTable(_colormap().getLookupTable(nPts=256))
        self.spec_plot.addItem(self.image)
        self.time_plot = pg.PlotWidget()
        theme.style_plot(self.time_plot, x_label="Time", x_units="s", y_label="Power", y_units="")
        self.time_plot.setXLink(self.spec_plot)
        self.curve_peak = self.time_plot.plot(pen=pg.mkPen(p.trace, width=1))
        self.curve_mean = self.time_plot.plot(pen=pg.mkPen(p.text_faint, width=1))
        self.region = pg.LinearRegionItem(brush=pg.mkBrush(64, 196, 255, 40))
        self.region.setZValue(10)
        self.region.sigRegionChanged.connect(self._on_region)
        self.time_plot.addItem(self.region)
        self.freq_plot = pg.PlotWidget()
        theme.style_plot(self.freq_plot, x_label="Frequency", x_units="Hz", y_label="Power", y_units="")
        self.curve_spec_pk = self.freq_plot.plot(pen=pg.mkPen(p.text_faint, width=1))
        self.curve_spec = self.freq_plot.plot(pen=pg.mkPen(p.trace, width=1.2))
        self.empty_msgs = [
            PlotMessage(self.spec_plot, "Open a recording (SigMF, WAV, NumPy, cf32) or take the last capture\n"
                                        "from an analyzer to see its spectrogram here."),
            PlotMessage(self.time_plot, "Power over time"),
            PlotMessage(self.freq_plot, "Spectrum of the selection"),
        ]
        for m in self.empty_msgs:
            m.show_message()
        self.region.setVisible(False)
        plots = QSplitter(Qt.Vertical)
        plots.setHandleWidth(1)
        for w in (self.spec_plot, self.time_plot, self.freq_plot):
            plots.addWidget(w)
        plots.setSizes([420, 200, 220])

        inspector = QWidget()
        inspector.setObjectName("Inspector")
        iv = QVBoxLayout(inspector)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(0)
        iv.addWidget(self._file_box())
        iv.addWidget(self._display_box())
        iv.addWidget(self._selection_box())
        iv.addWidget(self._annotation_box())
        iv.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("Inspector")
        scroll.setWidget(inspector)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(380)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        split.addWidget(plots)
        split.addWidget(scroll)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 400])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addWidget(split, 1)
        self._set_enabled(False)

    def _file_box(self) -> Section:
        box = Section("Recording")
        self.info: dict[str, object] = {}
        for key, text in (("file", "File"), ("format", "Format"), ("rate", "Sample rate"), ("center", "Centre"),
                          ("length", "Length"), ("time", "Recorded"), ("hw", "Hardware"), ("units", "Levels")):
            lbl = label("—", "value", wrap=True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.info[key] = lbl
            box.row(text, lbl)
        self.ed_desc = QLineEdit()
        self.ed_desc.setPlaceholderText("core:description")
        box.row("Description", self.ed_desc)
        self.ed_author = QLineEdit()
        self.ed_author.setPlaceholderText("core:author")
        box.row("Author", self.ed_author)
        return box

    def _display_box(self) -> Section:
        box = Section("Display", expanded=False)
        self.cb_nfft = QComboBox()
        for n in (128, 256, 512, 1024, 2048, 4096, 8192):
            self.cb_nfft.addItem(str(n), n)
        self.cb_nfft.setCurrentIndex(self.cb_nfft.findData(1024))
        self.cb_nfft.currentIndexChanged.connect(lambda _: self.refresh())
        box.row("FFT size", self.cb_nfft)
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("Peak (keeps short bursts)", "peak")
        self.cb_mode.addItem("Mean (occupancy)", "mean")
        self.cb_mode.currentIndexChanged.connect(lambda _: self.refresh())
        box.row("Combine", self.cb_mode)
        self.cb_range = QComboBox()
        for db in (40, 60, 80, 100, 120):
            self.cb_range.addItem(f"{db} dB", db)
        self.cb_range.setCurrentIndex(self.cb_range.findData(80))
        self.cb_range.currentIndexChanged.connect(lambda _: self._apply_levels())
        box.row("Colour range", self.cb_range)
        self.chk_boxes = QCheckBox("Outline annotations on the spectrogram")
        self.chk_boxes.setChecked(True)
        self.chk_boxes.toggled.connect(lambda _: self._draw_overlays())
        box.add(self.chk_boxes)
        return box

    def _selection_box(self) -> Section:
        box = Section("Selection")
        self.lbl_sel = label("Drag the shaded band on the power plot.", "value", wrap=True)
        box.add(self.lbl_sel)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button("All", on_click=self.select_all))
        self.btn_save_sel = button("Save selection…", on_click=self.save_selection,
                                   tooltip="Write only the selected samples (annotations inside it are kept)")
        row.addWidget(self.btn_save_sel)
        w = QWidget()
        w.setLayout(row)
        box.add(w)
        return box

    def _annotation_box(self) -> Section:
        box = Section("Annotations")
        self.table = QTableWidget(0, len(ANN_COLUMNS))
        self.table.setHorizontalHeaderLabels(ANN_COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.DoubleClicked | QTableWidget.EditKeyPressed)
        self.table.setMinimumHeight(180)
        self.table.itemSelectionChanged.connect(self._on_ann_selected)
        self.table.itemChanged.connect(self._on_ann_edited)
        box.add(self.table)
        self.ed_label = QLineEdit("signal")
        self.ed_label.setPlaceholderText("label for a new annotation")
        box.row("Label", self.ed_label)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button("Add from selection", on_click=self.add_annotation))
        row.addWidget(button("Remove", on_click=self.remove_annotation))
        row.addWidget(button("Find pulses", on_click=self.annotate_pulses,
                             tooltip="Run pulse analysis on the recording and add one annotation per pulse"))
        w = QWidget()
        w.setLayout(row)
        box.add(w)
        box.add(label("Label and comment cells can be edited. Annotations are saved in the SigMF file.",
                      "faint", wrap=True))
        return box

    def _set_enabled(self, on: bool) -> None:
        for w in (self.btn_save, self.btn_save_sel, self.table, self.ed_desc, self.ed_author):
            w.setEnabled(on)

    # ---- loading --------------------------------------------------------------------------
    def open_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open IQ recording", "", iqfile.FILE_FILTER)
        if path:
            tasks.run(self.open(path), "Open recording")

    async def open(self, path: str | Path, sample_rate_hz: float | None = None) -> None:
        rec = await asyncio.to_thread(iqfile.load, path, sample_rate_hz)
        if rec.sample_rate_hz <= 0:
            rec.sample_rate_hz = 1.0
            self.status.emit(f"{Path(path).name} has no sample rate: time is shown in samples")
        await self.set_recording(rec)

    def from_analyzer(self) -> None:
        for title, tv in self._captures():
            cap = getattr(tv, "capture", None)
            if cap is not None:
                rec = recording_from_capture(cap)
                report = getattr(tv, "report", None)
                if report is not None and report.pulses:
                    rec.annotations = iqfile.pulse_annotations(report, cap)
                tasks.run(self.set_recording(rec, f"Capture from {title}"), "Show capture")
                return
        self.status.emit("No analyzer has an IQ capture yet: capture one on its Time / pulse tab first")

    async def set_recording(self, rec: iqfile.IQRecording, title: str | None = None) -> None:
        self.rec = rec
        for m in self.empty_msgs:
            m.clear()
        self.region.setVisible(True)
        self.lbl_title.setText(title or (rec.path.name if rec.path else "IQ recording"))
        fs = rec.sample_rate_hz
        i = self.info
        i["file"].setText(str(rec.path) if rec.path else "not saved")
        i["format"].setText(f"SigMF {rec.datatype}" if rec.datatype else (rec.path.suffix if rec.path else "—"))
        i["rate"].setText(f"{format_freq(fs)}/s")
        i["center"].setText(format_freq(rec.center_hz) if rec.center_hz else "unknown")
        i["length"].setText(f"{len(rec.iq):,} samples · {_fmt_s(rec.duration_s)}")
        i["time"].setText(str((rec.captures[0] if rec.captures else {}).get("core:datetime", "—")))
        i["hw"].setText(str(rec.meta.get("core:hw", "—")))
        i["units"].setText("dBm at the analyzer input (calibrated)" if rec.calibrated else "dBFS (uncalibrated)")
        self.ed_desc.setText(rec.description or "")
        self.ed_author.setText(str(rec.meta.get("core:author", "")))
        recorder = rec.meta.get("core:recorder")
        self.lbl_sub.setText(f"Recorded with {recorder}" if recorder else "")
        unit = "dBm" if rec.calibrated else "dBFS"
        self.time_plot.setLabel("left", f"Power ({unit})")
        self.freq_plot.setLabel("left", f"Power ({unit})")
        self._set_enabled(True)
        self.region.blockSignals(True)
        self.region.setBounds((0, rec.duration_s))
        self.region.setRegion((0, rec.duration_s))
        self.region.blockSignals(False)
        await self._render()
        self._fill_annotations()
        self._update_spectrum()

    def refresh(self) -> None:
        if self.rec is not None:
            tasks.run(self._render(), "Draw recording")

    async def _render(self) -> None:
        rec = self.rec
        if rec is None:
            return
        fs = rec.sample_rate_hz
        sg = await asyncio.to_thread(iqview.spectrogram, rec.iq, fs, self.cb_nfft.currentData(), 800,
                                     self.cb_mode.currentData())
        t, pk, mean = await asyncio.to_thread(iqview.envelope, rec.iq, fs, 4000)
        if self.rec is not rec:
            return
        self._sg = sg
        self.image.setImage(sg.db.T, autoLevels=False)  # row-major: rows = frequency (y), columns = time (x)
        f0 = rec.center_hz + sg.offsets_hz[0]
        bin_hz = fs / sg.db.shape[1]
        self.image.setRect(QRectF(sg.t0_s, f0 - bin_hz / 2, sg.column_s * sg.db.shape[0], fs))
        self._apply_levels()
        self.curve_peak.setData(t, pk)
        self.curve_mean.setData(t, mean)
        top = float(np.max(pk)) if len(pk) else 0
        self.time_plot.setYRange(top - self.cb_range.currentData(), top + 3, padding=0)
        self.spec_plot.setXRange(0, rec.duration_s, padding=0)
        self.spec_plot.setYRange(rec.center_hz - fs / 2, rec.center_hz + fs / 2, padding=0)
        self._draw_overlays()

    def _apply_levels(self) -> None:
        sg = getattr(self, "_sg", None)
        if sg is None:
            return
        hi = float(np.percentile(sg.db, 99.9)) + 3
        self.image.setLevels((hi - self.cb_range.currentData(), hi))

    # ---- selection ------------------------------------------------------------------------
    def _sel_samples(self) -> tuple[int, int]:
        fs = self.rec.sample_rate_hz
        a, b = self.region.getRegion()
        s0 = int(np.clip(round(a * fs), 0, len(self.rec.iq)))
        s1 = int(np.clip(round(b * fs), 0, len(self.rec.iq)))
        return s0, max(s1, s0 + 1)

    def select_all(self) -> None:
        if self.rec is not None:
            self.region.setRegion((0, self.rec.duration_s))

    def _on_region(self) -> None:
        if self.rec is None:
            return
        s0, s1 = self._sel_samples()
        fs = self.rec.sample_rate_hz
        self.lbl_sel.setText(f"{_fmt_s(s0 / fs)} → {_fmt_s(s1 / fs)}  ({_fmt_s((s1 - s0) / fs)}, "
                             f"{s1 - s0:,} samples)")
        self._spectrum_later.start()

    def _update_spectrum(self) -> None:
        if self.rec is None:
            return
        s0, s1 = self._sel_samples()
        nfft = min(self.cb_nfft.currentData() * 2, max(16, s1 - s0))
        f, avg, pk = iqview.spectrum(self.rec.iq, self.rec.sample_rate_hz, nfft, s0, s1)
        f = f + self.rec.center_hz
        self.curve_spec.setData(f, avg)
        self.curve_spec_pk.setData(f, pk)
        top = float(np.max(pk))
        self.freq_plot.setYRange(top - self.cb_range.currentData(), top + 3, padding=0)
        self.freq_plot.setXRange(f[0], f[-1], padding=0)

    # ---- annotations ----------------------------------------------------------------------
    def _fill_annotations(self) -> None:
        rec = self.rec
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        if rec is not None:
            fs = rec.sample_rate_hz
            rec.annotations.sort(key=lambda a: int(a.get("core:sample_start", 0)))
            for r, a in enumerate(rec.annotations):
                self.table.insertRow(r)
                start, count = int(a.get("core:sample_start", 0)), a.get("core:sample_count")
                lo, hi = a.get("core:freq_lower_edge"), a.get("core:freq_upper_edge")
                cells = (str(a.get("core:label", "")), _fmt_s(start / fs),
                         _fmt_s(int(count) / fs) if count is not None else "to end",
                         f"{format_freq(lo)} – {format_freq(hi)}" if lo is not None and hi is not None else "",
                         str(a.get("core:comment", "")))
                for c, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if c not in (0, 4):
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        self.table.blockSignals(False)
        self._draw_overlays()

    def _draw_overlays(self) -> None:
        for plot, item in self._overlays:
            plot.removeItem(item)
        self._overlays = []
        rec = self.rec
        if rec is None or not self.chk_boxes.isChecked():
            return
        fs = rec.sample_rate_hz
        color = theme.current().markers[1]
        pen = pg.mkPen(color, width=1)
        for a in rec.annotations[:500]:  # beyond a few hundred the overlay is unreadable anyway
            t0 = int(a.get("core:sample_start", 0)) / fs
            count = a.get("core:sample_count")
            t1 = (int(count) / fs + t0) if count is not None else rec.duration_s
            lo = a.get("core:freq_lower_edge", rec.center_hz - fs / 2)
            hi = a.get("core:freq_upper_edge", rec.center_hz + fs / 2)
            box = QGraphicsRectItem(QRectF(t0, lo, max(t1 - t0, 1 / fs), hi - lo))
            box.setPen(pen)
            box.setZValue(5)
            self.spec_plot.addItem(box)
            self._overlays.append((self.spec_plot, box))
            if len(rec.annotations) <= 50 and a.get("core:label"):
                txt = pg.TextItem(str(a["core:label"]), color=color, anchor=(0, 1))
                txt.setFont(theme.mono_font(8))
                txt.setPos(t0, hi)
                self.spec_plot.addItem(txt)
                self._overlays.append((self.spec_plot, txt))

    def _on_ann_selected(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        if self.rec is None or len(rows) != 1:
            return
        a = self.rec.annotations[rows.pop()]
        fs = self.rec.sample_rate_hz
        t0 = int(a.get("core:sample_start", 0)) / fs
        count = a.get("core:sample_count")
        t1 = t0 + int(count) / fs if count is not None else self.rec.duration_s
        pad = max((t1 - t0) * 0.5, 2 / fs)
        self.region.setRegion((t0, t1))
        self.spec_plot.setXRange(max(0.0, t0 - pad), min(self.rec.duration_s, t1 + pad), padding=0)

    def _on_ann_edited(self, item: QTableWidgetItem) -> None:
        if self.rec is None:
            return
        key = {0: "core:label", 4: "core:comment"}.get(item.column())
        if key:
            text = item.text().strip()
            a = self.rec.annotations[item.row()]
            if text:
                a[key] = text
            else:
                a.pop(key, None)
            self._draw_overlays()

    def add_annotation(self) -> None:
        if self.rec is None:
            return
        s0, s1 = self._sel_samples()
        a = {"core:sample_start": s0, "core:sample_count": s1 - s0, "core:generator": "RF Bench"}
        if self.ed_label.text().strip():
            a["core:label"] = self.ed_label.text().strip()
        self.rec.annotations.append(a)
        self._fill_annotations()

    def remove_annotation(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedItems()}, reverse=True)
        for r in rows:
            del self.rec.annotations[r]
        if rows:
            self._fill_annotations()

    def annotate_pulses(self) -> None:
        if self.rec is not None:
            tasks.run(self._annotate_pulses(), "Find pulses")

    async def _annotate_pulses(self) -> None:
        rec = self.rec
        cap = rec.to_capture()
        cap.bandwidth_hz = float(rec.meta.get("rfbench:bandwidth_hz", 0.0) or 0.0)
        report = await asyncio.to_thread(pulse.analyze, cap)
        if not report.pulses:
            self.status.emit("No pulses found in the recording")
            return
        rec.annotations = [a for a in rec.annotations if a.get("core:generator") != "RF Bench pulse analysis"]
        rec.annotations += iqfile.pulse_annotations(report, cap)
        self._fill_annotations()
        self.status.emit(f"{len(report.pulses)} pulses annotated")

    # ---- saving ---------------------------------------------------------------------------
    def _metadata_from_fields(self, rec: iqfile.IQRecording) -> iqfile.IQRecording:
        meta = dict(rec.meta)
        author = self.ed_author.text().strip()
        if author:
            meta["core:author"] = author
        else:
            meta.pop("core:author", None)
        return replace(rec, meta=meta, description=self.ed_desc.text().strip())

    def _ask_path(self, title: str, name: str) -> Path | None:
        path, filt = QFileDialog.getSaveFileName(self, title, name, SAVE_FILTER)
        if not path:
            return None
        if "archive" in filt and not path.endswith(".sigmf"):
            path = path.removesuffix(".sigmf-meta") + ".sigmf"
        return Path(path)

    def _default_name(self, suffix: str = "") -> str:
        stem = self.rec.path.name if self.rec.path else "recording"
        for ext in (".sigmf-meta", ".sigmf-data", ".sigmf", ".wav", ".npy", ".cf32", ".csv", ".txt", ".iq", ".bin"):
            stem = stem.removesuffix(ext)
        return f"{stem}{suffix}.sigmf-meta"

    def save_dialog(self) -> None:
        if self.rec is None:
            return
        path = self._ask_path("Save as SigMF", self._default_name())
        if path:
            self.save(path)

    def save(self, path: str | Path) -> Path:
        rec = self._metadata_from_fields(self.rec)
        out = iqfile.save_sigmf(rec, path, rec.description, annotations=rec.annotations)
        if self.rec.path is None:
            self.rec.path = out
            self.info["file"].setText(str(out))
        self.status.emit(f"Saved {out}")
        log.info("Saved SigMF %s (%d samples, %d annotations)", out, len(rec.iq), len(rec.annotations))
        return out

    def save_selection(self, path: str | Path | None = None) -> Path | None:
        if self.rec is None:
            return None
        if path is None:
            path = self._ask_path("Save selection as SigMF", self._default_name("-selection"))
            if path is None:
                return None
        s0, s1 = self._sel_samples()
        anns = []
        for a in self.rec.annotations:
            start = int(a.get("core:sample_start", 0))
            count = a.get("core:sample_count")
            end = start + int(count) if count is not None else len(self.rec.iq)
            if end <= s0 or start >= s1:
                continue
            b = dict(a)
            b["core:sample_start"] = max(start, s0) - s0
            b["core:sample_count"] = min(end, s1) - max(start, s0)
            anns.append(b)
        rec = self._metadata_from_fields(self.rec)
        part = replace(rec, iq=rec.iq[s0:s1], captures=[], annotations=anns)
        out = iqfile.save_sigmf(part, path, rec.description, annotations=anns)
        self.status.emit(f"Saved {s1 - s0:,} samples to {out}")
        return out
