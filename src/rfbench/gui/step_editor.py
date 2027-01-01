"""Form editor for test sequence steps (the JSON stays the file format)."""

from __future__ import annotations

import copy

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton,
    QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from ..core import seqedit
from .components import label

ICONS = {"generator": "SG", "analyzer": "SA", "measure": "M", "sweep": "SW", "wait": "W", "prompt": "?",
         "rf": "RF"}


class StepEditor(QWidget):
    """Edits ``self.seq`` in place; emits ``changed`` after every edit."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.seq: dict = {"name": "Test sequence", "steps": []}
        self._building = False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(label("Name", "muted"))
        self.ed_name = QLineEdit()
        self.ed_name.textEdited.connect(self._name_edited)
        row.addWidget(self.ed_name, 1)
        v.addLayout(row)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.btn_add = QPushButton("Add step")
        menu = QMenu(self.btn_add)
        for kind in ("generator", "analyzer", "measure", "sweep", "wait", "prompt", "rf"):
            menu.addAction(seqedit.TITLES[kind], lambda k=kind: self.add_step(k))
        self.btn_add.setMenu(menu)
        bar.addWidget(self.btn_add)
        for text, slot, tip in (("Duplicate", self.duplicate, ""), ("Delete", self.delete, ""),
                                ("↑", lambda: self.move(-1), "Move up"), ("↓", lambda: self.move(1), "Move down")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            bar.addWidget(b)
        bar.addStretch(1)
        v.addLayout(bar)

        split = QSplitter(Qt.Vertical)
        split.setHandleWidth(1)
        self.list = QListWidget()
        self.list.setDragDropMode(QListWidget.InternalMove)
        # Long step descriptions end in "…" (full text in the tooltip), no sideways scrolling.
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        self.list.setMinimumHeight(150)
        self.list.model().rowsMoved.connect(self._rows_moved)
        self.list.currentRowChanged.connect(self._show_form)
        split.addWidget(self.list)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(4, 8, 4, 8)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        scroll = QScrollArea()
        scroll.setWidget(self.form_host)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        split.addWidget(scroll)
        split.setSizes([260, 320])
        v.addWidget(split, 1)
        v.addWidget(label('Values take units ("2.4G", "10us", "-20"). Blank = leave unchanged / no limit. '
                          "Drag steps to reorder.", "faint", wrap=True))

    # ---- model ---------------------------------------------------------------------------
    def set_sequence(self, seq: dict, keep_row: bool = False) -> None:
        row = self.list.currentRow() if keep_row else 0
        self.seq = seq
        self.ed_name.setText(seq.get("name", ""))
        self._building = True
        self.list.clear()
        for step in seq.get("steps", []):
            self.list.addItem(self._item(step))
        self._building = False
        if self.list.count():
            self.list.setCurrentRow(max(0, min(row, self.list.count() - 1)))
        else:
            self._show_form(-1)

    def _item(self, step: dict) -> QListWidgetItem:
        try:
            kind = seqedit.kind_of(step)
            text = seqedit.summary(step)
        except (ValueError, KeyError, TypeError, AttributeError):
            kind, text = "", "(not a valid step)"
        item = QListWidgetItem(f"{ICONS.get(kind, '·'):>2}   {text}")
        item.setToolTip(text)
        return item

    def _refresh_item(self, row: int) -> None:
        if 0 <= row < self.list.count():
            fresh = self._item(self.seq["steps"][row])
            self.list.item(row).setText(fresh.text())
            self.list.item(row).setToolTip(fresh.toolTip())

    def _emit(self) -> None:
        if not self._building:
            self.changed.emit()

    def _name_edited(self, text: str) -> None:
        self.seq["name"] = text
        self._emit()

    # ---- list actions --------------------------------------------------------------------
    def add_step(self, kind: str) -> None:
        row = self.list.currentRow() + 1 if self.list.currentRow() >= 0 else self.list.count()
        self.seq.setdefault("steps", []).insert(row, seqedit.new_step(kind))
        self.list.insertItem(row, self._item(self.seq["steps"][row]))
        self.list.setCurrentRow(row)
        self._emit()

    def duplicate(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        self.seq["steps"].insert(row + 1, copy.deepcopy(self.seq["steps"][row]))
        self.list.insertItem(row + 1, self._item(self.seq["steps"][row + 1]))
        self.list.setCurrentRow(row + 1)
        self._emit()

    def delete(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        del self.seq["steps"][row]
        self.list.takeItem(row)
        self._show_form(self.list.currentRow())
        self._emit()

    def move(self, delta: int) -> None:
        row = self.list.currentRow()
        new = row + delta
        if row < 0 or not 0 <= new < self.list.count():
            return
        steps = self.seq["steps"]
        steps[row], steps[new] = steps[new], steps[row]
        item = self.list.takeItem(row)
        self.list.insertItem(new, item)
        self.list.setCurrentRow(new)
        self._emit()

    def _rows_moved(self, _parent, start, _end, _dest, dest_row) -> None:
        steps = self.seq["steps"]
        step = steps.pop(start)
        steps.insert(dest_row - 1 if dest_row > start else dest_row, step)
        self._emit()

    # ---- form ----------------------------------------------------------------------------
    def _clear_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)

    def _show_form(self, row: int) -> None:
        self._clear_form()
        if self._building or not 0 <= row < len(self.seq.get("steps", [])):
            return
        step = self.seq["steps"][row]
        try:
            kind = seqedit.kind_of(step)
            fields = seqedit.fields_for(step)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.form.addRow(label("This step is not valid: fix it in the JSON tab.", "warning", wrap=True))
            return
        self.form.addRow(label(seqedit.TITLES[kind], "h2"))
        name = QLineEdit(step.get("name", ""))
        name.setPlaceholderText("optional, shown in the report")
        name.textEdited.connect(lambda t, r=row: self._set(r, "name", t))
        self.form.addRow(label("Step name", "muted"), name)
        for f in fields:
            self.form.addRow(label(f.label, "muted"), self._widget(row, f))

    def _widget(self, row: int, f: seqedit.Field) -> QWidget:
        step = self.seq["steps"][row]
        value = seqedit.get(step, f.path)
        rebuild = f.path in ("measure", "generator.pulse")
        if f.kind == "bool":
            w = QCheckBox()
            w.setChecked(bool(value) if value != "" else f.path == "upper")
            w.toggled.connect(lambda on, r=row, p=f.path: self._set(r, p, on))
            return w
        if f.kind in ("choice", "tristate", "pulse"):
            w = QComboBox()
            choices = f.choices
            if f.kind == "tristate":
                choices = (("", "Unchanged"), ("on", "On"), ("off", "Off"))
            elif f.kind == "pulse":
                choices = (("", "Unchanged"), ("off", "Off"), ("on", "On"))
            for data, text in choices:
                w.addItem(text, data)
            idx = w.findData(value if value != "" or f.kind != "choice" else w.itemData(0))
            if f.path == "metric" and value == "":
                idx = w.findData("duty_cycle")
            w.setCurrentIndex(max(0, idx))
            w.currentIndexChanged.connect(
                lambda _i, r=row, p=f.path, cb=w, rb=rebuild: self._set(r, p, cb.currentData(), rb))
            return w
        w = QLineEdit(str(value))
        w.setPlaceholderText(f.hint)
        w.textEdited.connect(lambda t, r=row, p=f.path: self._set(r, p, t))
        return w

    def _set(self, row: int, path: str, value, rebuild: bool = False) -> None:
        step = self.seq["steps"][row]
        if path == "name":
            if value.strip():
                step["name"] = value
            else:
                step.pop("name", None)
        else:
            seqedit.set_value(step, path, value)
        self._refresh_item(row)
        if rebuild:  # later: the sending widget is about to be deleted by the rebuild
            QTimer.singleShot(0, lambda r=row: self._show_form(r) if self.list.currentRow() == r else None)
        self._emit()
