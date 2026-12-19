"""Inspector section for path loss corrections (shared by analyzer and generator pages)."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..core.corrections import FILE_FILTER, CorrectionTable, Corrections
from ..units import format_freq
from .components import Section, label, restyle

HELP = {
    "analyzer": "Loss between the DUT and the analyzer input (positive = loss, negative = gain). "
                "Traces, markers, limits and IQ captures are shown at the DUT.",
    "generator": "Loss between the generator output and the DUT (positive = loss, negative = gain). "
                 "The level you set is the level at the DUT; the instrument is set higher by the loss.",
    "mixer": "Mixer conversion loss versus RF frequency (positive = loss). The IF generator is set this much "
             "higher than the RF level you ask for.",
}


class TableDialog(QDialog):
    """Type or paste a table: one ``frequency, loss`` pair per line."""

    def __init__(self, table: CorrectionTable | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Loss table")
        self.table: CorrectionTable | None = None
        v = QVBoxLayout(self)
        self.ed_name = QLineEdit(table.name if table else "Cable")
        v.addWidget(label("Name", "muted"))
        v.addWidget(self.ed_name)
        v.addWidget(label("One 'frequency, loss dB' pair per line, e.g. 1G, 1.8", "muted"))
        self.ed_text = QPlainTextEdit(table.to_text() if table else "100M, 0.4\n1G, 1.3\n6G, 3.2")
        self.ed_text.setMinimumSize(320, 220)
        v.addWidget(self.ed_text)
        self.lbl_err = label("", "warning", wrap=True)
        v.addWidget(self.lbl_err)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)
        self._source = table.source if table else ""
        self._enabled = table.enabled if table else True

    def _accept(self) -> None:
        try:
            t = CorrectionTable.parse(self.ed_text.toPlainText(), self.ed_name.text().strip() or "Table",
                                      self._source)
        except ValueError as exc:
            self.lbl_err.setText(str(exc))
            self.ed_text.setProperty("invalid", True)
            restyle(self.ed_text)
            return
        t.enabled = self._enabled
        self.table = t
        self.accept()


class CorrectionsBox(Section):
    """Edits a :class:`Corrections` object in place and emits ``changed``."""

    changed = Signal()

    def __init__(self, corrections: Corrections, role: str, frequency: Callable[[], float], parent=None,
                 title: str = "Corrections"):
        super().__init__(title, expanded=False, parent=parent)
        self.corr = corrections
        self._frequency = frequency
        self.chk_on = QCheckBox("Apply conversion loss" if role == "mixer" else "Apply corrections")
        self.chk_on.setToolTip(HELP[role])
        self.chk_on.toggled.connect(self._on_enabled)
        self.add(self.chk_on)
        self.sp_offset = QDoubleSpinBox()
        self.sp_offset.setRange(-100, 100)
        self.sp_offset.setDecimals(2)
        self.sp_offset.setSingleStep(0.1)
        self.sp_offset.setSuffix(" dB")
        self.sp_offset.setKeyboardTracking(False)
        self.sp_offset.setToolTip("Frequency-independent loss, added to the tables")
        self.sp_offset.valueChanged.connect(self._on_offset)
        self.row("Flat loss", self.sp_offset)
        self.list = QListWidget()
        self.list.setFixedHeight(92)
        self.list.itemChanged.connect(self._on_item_changed)
        self.list.itemDoubleClicked.connect(lambda _: self._edit())
        self.add(self.list)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        for text, slot, tip in (("Load…", self._load, "CSV/text (frequency, loss) or Touchstone .s2p (uses S21)"),
                                ("New…", self._new, "Type or paste a table"),
                                ("Edit…", self._edit, ""), ("Remove", self._remove, "")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
        w = QWidget()
        w.setLayout(row)
        self.add(w)
        self.lbl_now = label("—", "value", wrap=True)
        self.lbl_now.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.add(self.lbl_now)
        self.add(label(HELP[role], "faint", wrap=True))
        self.refresh()

    # ---- model <-> widgets -------------------------------------------------------------
    def set_corrections(self, corrections: Corrections) -> None:
        """Replace the contents (the object the controller holds is kept)."""
        self.corr.enabled = corrections.enabled
        self.corr.offset_db = corrections.offset_db
        self.corr.tables = list(corrections.tables)
        self.refresh()
        self.changed.emit()

    def refresh(self) -> None:
        for w in (self.chk_on, self.sp_offset, self.list):
            w.blockSignals(True)
        self.chk_on.setChecked(self.corr.enabled)
        self.sp_offset.setValue(self.corr.offset_db)
        self.list.clear()
        for t in self.corr.tables:
            item = QListWidgetItem(f"{t.name}  ·  {t.summary}")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if t.enabled else Qt.Unchecked)
            item.setToolTip(t.source or "typed table")
            self.list.addItem(item)
        for w in (self.chk_on, self.sp_offset, self.list):
            w.blockSignals(False)
        self.update_readout()
        if self.corr.active:
            self.set_expanded(True)

    def refresh_and_emit(self) -> None:
        """After the Corrections object was changed elsewhere (e.g. a VNA added a table)."""
        self.refresh()
        self.changed.emit()

    def update_readout(self) -> None:
        if not self.corr.active:
            self.lbl_now.setText("No correction applied")
            return
        f = self._frequency()
        self.lbl_now.setText(f"{self.corr.at(f):+.2f} dB at {format_freq(f)}")

    def _emit(self) -> None:
        self.update_readout()
        self.changed.emit()

    # ---- actions ---------------------------------------------------------------------
    def _on_enabled(self, on: bool) -> None:
        self.corr.enabled = on
        self._emit()

    def _on_offset(self, v: float) -> None:
        self.corr.offset_db = v
        if v and not self.chk_on.isChecked():
            self.chk_on.setChecked(True)  # emits
        else:
            self._emit()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        self.corr.tables[self.list.row(item)].enabled = item.checkState() == Qt.Checked
        self._emit()

    def _add(self, table: CorrectionTable) -> None:
        self.corr.tables.append(table)
        self.corr.enabled = True
        self.refresh()
        self.changed.emit()

    def _load(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Load loss table", "", FILE_FILTER)
        for path in paths:
            try:
                self._add(CorrectionTable.load(path))
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Loss table", f"{path}:\n{exc}")

    def _new(self) -> None:
        dlg = TableDialog(parent=self)
        if dlg.exec() and dlg.table is not None:
            self._add(dlg.table)

    def _edit(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        dlg = TableDialog(self.corr.tables[row], parent=self)
        if dlg.exec() and dlg.table is not None:
            self.corr.tables[row] = dlg.table
            self.refresh()
            self.changed.emit()

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            del self.corr.tables[row]
            self.refresh()
            self.changed.emit()
