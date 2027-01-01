"""Reusable widgets built on the theme: icons, status LED, collapsible sections,
instrument-style numeric readouts, readout chips and segmented buttons."""

from __future__ import annotations

import math
from typing import Callable, Iterable

from PySide6.QtCore import QByteArray, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeyEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
    QWidget,
)

from ..units import parse_value
from . import theme

# 16x16 stroke icons (Lucide-style geometry), recoloured at runtime.
_ICONS = {
    "play": '<path d="M5 3.5v9l7.5-4.5z" fill="currentColor" stroke="none"/>',
    "stop": '<rect x="4" y="4" width="8" height="8" rx="1" fill="currentColor" stroke="none"/>',
    "step": '<path d="M4 3.5v9l6-4.5z" fill="currentColor" stroke="none"/><path d="M12 3.5v9"/>',
    "plus": '<path d="M8 3v10M3 8h10"/>',
    "power": '<path d="M8 2.5v5"/><path d="M4.6 4.6a5 5 0 1 0 6.8 0"/>',
    "chevron-down": '<path d="M4 6l4 4 4-4"/>',
    "chevron-right": '<path d="M6 4l4 4-4 4"/>',
    "download": '<path d="M8 2.5v8M4.5 7.5L8 11l3.5-3.5M3 13.5h10"/>',
    "save": '<path d="M3 3h8l2 2v8H3z"/><path d="M5.5 3v3h4V3M5 13v-4h6v4"/>',
    "folder": '<path d="M2.5 4.5h4l1.5 1.5h5.5v6.5h-11z"/>',
    "peak": '<path d="M2 13h12"/><path d="M3 12l3-4 2 2 2-7 3 9"/>',
    "x": '<path d="M4 4l8 8M12 4l-8 8"/>',
    "log": '<path d="M3 4h10M3 8h10M3 12h6"/>',
    "wave": '<path d="M1.5 8c1.2-4 2.3-4 3.3 0s2.1 4 3.2 0 2.1-4 3.2 0 2.1 4 3.3 0"/>',
    "antenna": '<path d="M8 7v7"/><circle cx="8" cy="5.5" r="1.3"/><path d="M5 3a4 4 0 0 0 0 5M11 3a4 4 0 0 1 0 5"/>',
    "scope": '<rect x="2" y="3" width="12" height="9" rx="1"/><path d="M3.5 9l2-3 2 3 2-4 2.5 4"/>',
    "settings": '<circle cx="8" cy="8" r="2"/><path d="M8 1.8v1.7M8 12.5v1.7M1.8 8h1.7M12.5 8h1.7M3.6 3.6l1.2 1.2M11.2 11.2l1.2 1.2M3.6 12.4l1.2-1.2M11.2 4.8l1.2-1.2"/>',
    "checklist": '<path d="M2.5 4l1.2 1.2L6 3M2.5 9l1.2 1.2L6 8"/><path d="M8.5 4h5M8.5 9h5M2.5 13h11"/>',
    "calculator": '<rect x="3" y="1.8" width="10" height="12.4" rx="1.2"/><path d="M5.2 4.6h5.6"/><path d="M5.5 8h.01M8 8h.01M10.5 8h.01M5.5 10.6h.01M8 10.6h.01M10.5 10.6h.01" stroke-width="1.9"/>',
    "mixer": '<circle cx="8" cy="8" r="4"/><path d="M5.2 5.2l5.6 5.6M10.8 5.2l-5.6 5.6"/><path d="M1 8h3M12 8h3M8 12v3"/>',
    "recording": '<path d="M3.5 1.8h6l3 3v9.4h-9z"/><path d="M9.5 1.8v3h3"/><path d="M5 10.5c.6-2 1.1-2 1.6 0s1 2 1.5 0 1-2 1.6 0"/>',
    "terminal": '<rect x="1.8" y="2.8" width="12.4" height="10.4" rx="1.2"/><path d="M4.5 6.5L6.8 8.5 4.5 10.5M8.3 10.5h3.2"/>',
    "network": '<rect x="6" y="2" width="4" height="3" rx=".5"/><rect x="2" y="11" width="4" height="3" rx=".5"/><rect x="10" y="11" width="4" height="3" rx=".5"/><path d="M8 5v3M4 11V8h8v3"/>',
}


def icon(name: str, color: str | None = None, size: int = 16) -> QIcon:
    color = color or theme.current().text
    body = _ICONS[name].replace("currentColor", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" stroke="{color}" '
           f'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    ic = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        renderer.render(painter, QRectF(0, 0, size * scale, size * scale))
        painter.end()
        pm.setDevicePixelRatio(scale)
        ic.addPixmap(pm)
    return ic


def set_role(widget: QWidget, role: str) -> QWidget:
    widget.setProperty("role", role)
    return widget


def label(text: str, role: str | None = None, *, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    if role:
        lbl.setProperty("role", role)
    lbl.setWordWrap(wrap)
    return lbl


def divider(vertical: bool = False) -> QFrame:
    f = QFrame()
    f.setObjectName("VDivider" if vertical else "Divider")
    return f


def button(text: str = "", *, icon_name: str | None = None, variant: str | None = None,
           tooltip: str = "", checkable: bool = False, on_click: Callable | None = None) -> QPushButton:
    b = QPushButton(text)
    if icon_name:
        b.setIcon(icon(icon_name, theme.current().accent_text if variant == "primary" else None))
        b.setIconSize(QSize(14, 14))
    if variant:
        b.setProperty("variant", variant)
    if tooltip:
        b.setToolTip(tooltip)
    b.setCheckable(checkable)
    b.setCursor(Qt.PointingHandCursor)
    if on_click:
        b.clicked.connect(on_click)
    return b


def segmented(*buttons: QPushButton) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(0)
    for i, b in enumerate(buttons):
        b.setProperty("segment", "left" if i == 0 else "right" if i == len(buttons) - 1 else "mid")
        h.addWidget(b)
    return w


def restyle(widget: QWidget) -> None:
    """Re-apply the style sheet after a dynamic property change."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class Led(QWidget):
    """A small status light: off / ok / busy / warn / error / rf."""

    def __init__(self, state: str = "off", parent=None):
        super().__init__(parent)
        self._state = state
        self.setFixedSize(10, 10)

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = theme.current()
        color = {"ok": p.success, "busy": p.accent, "warn": p.warning, "error": p.danger, "rf": p.danger}.get(
            self._state, p.text_faint)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        c = QColor(color)
        if self._state in ("rf", "busy"):
            halo = QColor(c)
            halo.setAlpha(70)
            painter.setBrush(halo)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(0, 0, 10, 10)
        painter.setBrush(c)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(2, 2, 6, 6)


class ElidedLabel(QLabel):
    """A one-line label that shortens its text with "…" when space is short; the full text
    is in the tooltip. Lets long names and paths shrink with the window."""

    def __init__(self, text: str = "", role: str | None = None, *, mode: Qt.TextElideMode = Qt.ElideRight, parent=None):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        if role:
            self.setProperty("role", role)
        # Wants its full text width, shrinks down to minimumSizeHint() when space is short.
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        self.updateGeometry()
        self._refresh()

    def text(self) -> str:
        return self._full

    def sizeHint(self) -> QSize:  # noqa: D401 - natural width of the full text
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full) + 4, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(40, self.minimumWidth()), super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        QLabel.setText(self, self.fontMetrics().elidedText(self._full, self._mode, max(0, self.width() - 2)))


class PlotMessage(QLabel):
    """A note centred over an empty plot ("Press Run to sweep"). While shown, the plot's tick
    values are hidden so placeholder axes (0.2, 0.4 …) do not look like data."""

    def __init__(self, plot, text: str = ""):
        super().__init__(text, plot)
        self._plot = plot
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet(f"color: {theme.current().text_faint}; background: transparent;")
        plot.installEventFilter(self)
        self._place()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent
        if obj is self._plot and event.type() == QEvent.Resize:
            self._place()
        return False

    def _place(self) -> None:
        w = max(120, self._plot.width() - 80)
        self.setGeometry((self._plot.width() - w) // 2, 0, w, self._plot.height())

    def show_message(self, text: str | None = None) -> None:
        if text is not None:
            self.setText(text)
        self._axes(False)
        self.show()
        self.raise_()

    def clear(self) -> None:
        self.hide()
        self._axes(True)

    def _axes(self, values: bool) -> None:
        item = self._plot.getPlotItem() if hasattr(self._plot, "getPlotItem") else None
        if item is None:
            return
        for name in ("left", "bottom"):
            item.getAxis(name).setStyle(showValues=values)


class Section(QWidget):
    """Collapsible inspector section with a title row and an optional widget on the right.

    Remembers whether it was open (per title) between sessions; ``expanded`` is the default."""

    def __init__(self, title: str, *, expanded: bool = True, right: QWidget | None = None, parent=None):
        super().__init__(parent)
        from PySide6.QtCore import QSettings
        self._key = "sections/" + title.lower().replace(" ", "_").replace("/", "_")
        stored = QSettings().value(self._key)
        if stored is not None:
            expanded = str(stored).lower() in ("true", "1")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(10, 8, 10, 4)
        self.toggle = QToolButton()
        self.toggle.setProperty("variant", "ghost")
        self.toggle.setText(title)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setStyleSheet(f"font-weight: 600; color: {theme.current().text}; padding: 1px 0; "
                                  f"background: transparent; border: none;")
        self.toggle.setCursor(Qt.PointingHandCursor)
        self.toggle.clicked.connect(self._toggled)
        head.addWidget(self.toggle)
        head.addStretch(1)
        if right is not None:
            head.addWidget(right)
        v.addLayout(head)
        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(12, 0, 12, 10)
        self.form.setHorizontalSpacing(10)
        self.form.setVerticalSpacing(5)
        self.form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        v.addWidget(self.body)
        v.addWidget(divider())
        self.set_expanded(expanded)

    def _toggled(self) -> None:
        from PySide6.QtCore import QSettings
        on = not self.body.isVisible()
        self.set_expanded(on)
        QSettings().setValue(self._key, on)

    def set_expanded(self, on: bool) -> None:
        self.body.setVisible(on)
        self.toggle.setIcon(icon("chevron-down" if on else "chevron-right", theme.current().text_muted, 12))

    def row(self, text: str, widget: QWidget | None = None) -> None:
        if widget is None:
            self.form.addRow(text if isinstance(text, QWidget) else label(text, "muted"))
            return
        self.form.addRow(label(text, "muted"), widget)

    def add(self, widget: QWidget) -> None:
        self.form.addRow(widget)


class Chip(QFrame):
    """A small labelled readout (e.g. CENTER 2.4 GHz) used in readout strips. Clickable."""

    clicked = Signal()

    def __init__(self, caption: str, value: str = "—", parent=None):
        super().__init__(parent)
        self.setObjectName("Chip")
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 4, 10, 4)
        h.setSpacing(8)
        self.caption = label(caption, "annot")
        self.value = label(value, "value")
        h.addWidget(self.caption)
        h.addWidget(self.value)
        self.setCursor(Qt.PointingHandCursor)

    def set_value(self, text: str) -> None:
        self.value.setText(text)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicked.emit()
        super().mousePressEvent(event)


# ---- instrument-style readout -------------------------------------------------------------

_FREQ_UNITS = ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz"), (1.0, "Hz"))


class _ReadoutEdit(QLineEdit):
    def __init__(self, owner: "Readout"):
        super().__init__()
        self.owner = owner
        self.setObjectName("Readout")

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.owner.step_digit(1 if event.key() == Qt.Key_Up else -1)
        elif event.key() == Qt.Key_Escape:
            self.owner.refresh()
            self.clearFocus()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        # Only a focused readout reacts to the wheel: scrolling past must never change RF output.
        if self.hasFocus():
            if self.cursorPosition() == 0:
                self.setCursorPosition(self.cursorPositionAt(event.position().toPoint()))
            self.owner.step_digit(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            event.ignore()


class Readout(QWidget):
    """Large numeric readout like a bench instrument.

    Type a value (units accepted: ``2.4G``, ``433.92 MHz``) and press Enter, or put the cursor
    on a digit and step it with Up/Down or the mouse wheel. Emits ``valueChanged`` on commit.
    """

    valueChanged = Signal(float)

    def __init__(self, kind: str, value: float, *, minimum: float, maximum: float, resolution: float,
                 caption: str = "", parent=None):
        super().__init__(parent)
        self.kind = kind  # "freq" or "level"
        self.minimum, self.maximum, self.resolution = minimum, maximum, resolution
        self._value = value
        self._scale, self._unit = 1.0, ""
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        if caption:
            v.addWidget(label(caption, "eyebrow"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.edit = _ReadoutEdit(self)
        self.edit.setToolTip("Type a value and press Enter, or put the cursor on a digit and use ↑/↓ or the wheel")
        self.edit.editingFinished.connect(self._commit)
        self.unit_label = QLabel()
        self.unit_label.setObjectName("ReadoutUnit")
        row.addWidget(self.edit, 1)
        row.addWidget(self.unit_label, 0, Qt.AlignBottom)
        v.addLayout(row)
        self.refresh()

    # -- public API (QDoubleSpinBox-like) -------------------------------------------------
    def value(self) -> float:
        return self._value

    def setValue(self, value: float, emit: bool = False) -> None:  # noqa: N802
        value = self._clamp(value)
        changed = value != self._value
        self._value = value
        self.refresh()
        if emit and changed and not self.signalsBlocked():
            self.valueChanged.emit(value)

    def setRange(self, minimum: float, maximum: float) -> None:  # noqa: N802
        self.minimum, self.maximum = minimum, maximum

    def setEnabled(self, on: bool) -> None:  # noqa: N802
        self.edit.setEnabled(on)
        super().setEnabled(on)

    # -- formatting ---------------------------------------------------------------------
    def _clamp(self, v: float) -> float:
        v = min(max(v, self.minimum), self.maximum)
        if self.resolution:
            v = round(v / self.resolution) * self.resolution
        return v

    def _decimals(self) -> int:
        return max(0, math.ceil(-math.log10(self.resolution / self._scale) - 1e-9)) if self.resolution else 3

    def text_for(self, value: float) -> tuple[str, str, float]:
        if self.kind == "freq":
            scale, unit = next(((s, u) for s, u in _FREQ_UNITS if abs(value) >= s), (1.0, "Hz"))
        else:
            scale, unit = 1.0, "dBm"
        self._scale = scale
        decimals = self._decimals()
        text = f"{value / scale:.{decimals}f}"
        if self.kind == "freq" and "." in text:  # group decimals in threes: 2.400 000 000
            whole, frac = text.split(".")
            text = whole + "." + " ".join(frac[i:i + 3] for i in range(0, len(frac), 3))
        return text, unit, scale

    def refresh(self) -> None:
        pos = self.edit.cursorPosition() if self.edit.hasFocus() else None
        text, unit, scale = self.text_for(self._value)
        self._scale, self._unit = scale, unit
        self.edit.setText(text)
        self.unit_label.setText(unit)
        # Size the field to its text (+ room for one more digit) so the unit sits next to the number.
        fm = self.edit.fontMetrics()
        self.edit.setFixedWidth(fm.horizontalAdvance(text + "0") + 20)
        self.edit.setProperty("invalid", False)
        restyle(self.edit)
        if pos is not None:
            self.edit.setCursorPosition(min(pos, len(text)))

    # -- editing ------------------------------------------------------------------------
    def _commit(self) -> None:
        raw = self.edit.text().strip()
        try:
            if self.kind == "freq":
                compact = raw.replace(" ", "")
                has_unit = any(ch.isalpha() for ch in compact.lower().replace("e", ""))
                value = parse_value(compact, "Hz") if has_unit else float(compact) * self._scale
            else:
                value = float(raw.lower().replace("dbm", "").replace(" ", ""))
        except ValueError:
            self.edit.setProperty("invalid", True)
            restyle(self.edit)
            return
        self.setValue(value, emit=True)

    def _place_value(self, index: int, text: str) -> float | None:
        digits_text = text
        dot = digits_text.find(".")
        if dot < 0:
            dot = len(digits_text)
        if index < 0 or index >= len(digits_text) or not digits_text[index].isdigit():
            return None
        if index < dot:
            power = sum(1 for c in digits_text[index + 1:dot] if c.isdigit())
        else:
            power = -sum(1 for c in digits_text[dot + 1:index + 1] if c.isdigit())
        return 10.0 ** power * self._scale

    def step_digit(self, direction: int) -> None:
        text = self.edit.text()
        pos = self.edit.cursorPosition()
        place = self._place_value(pos - 1, text) or self._place_value(pos, text)
        if place is None:  # no digit under the cursor: step the last digit
            place = self._place_value(len(text) - 1, text) or self.resolution or 1.0
        place = max(place, self.resolution or 0.0)
        dot_before = text.find(".") if "." in text else len(text)
        offset_from_dot = pos - dot_before
        self.setValue(self._value + direction * place, emit=True)
        new = self.edit.text()
        new_dot = new.find(".") if "." in new else len(new)
        self.edit.setCursorPosition(max(0, min(len(new), new_dot + offset_from_dot)))


def format_seconds(s: float) -> str:
    a = abs(s)
    for scale, unit in ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if a >= scale or unit == "ns":
            return f"{s / scale:.6g} {unit}"
    return f"{s:g} s"


def parse_seconds(text: str) -> float:
    t = text.strip().lower().replace(" ", "").replace("µ", "u")
    for suffix, scale in (("ns", 1e-9), ("us", 1e-6), ("ms", 1e-3), ("s", 1.0), ("n", 1e-9), ("u", 1e-6),
                          ("m", 1e-3)):
        if t.endswith(suffix):
            return float(t[: -len(suffix)]) * scale
    return float(t)


class TimeEdit(QLineEdit):
    """Duration entry: accepts 10us, 1.5 ms, 100e-6 ... Emits valueChanged(seconds) on commit."""

    valueChanged = Signal(float)

    def __init__(self, seconds: float, *, minimum: float = 0.0, maximum: float = 1e4, parent=None):
        super().__init__(parent)
        self._value = seconds
        self.minimum, self.maximum = minimum, maximum
        self.setText(format_seconds(seconds))
        self.setToolTip("Duration, e.g. 10 us, 1.5 ms, 0.2 s")
        self.editingFinished.connect(self._commit)

    def value(self) -> float:
        return self._value

    def setValue(self, seconds: float, emit: bool = False) -> None:  # noqa: N802
        seconds = min(max(seconds, self.minimum), self.maximum)
        changed = seconds != self._value
        self._value = seconds
        self.setText(format_seconds(seconds))
        self.setProperty("invalid", False)
        restyle(self)
        if emit and changed:
            self.valueChanged.emit(seconds)

    def _commit(self) -> None:
        try:
            v = parse_seconds(self.text())
        except ValueError:
            self.setProperty("invalid", True)
            restyle(self)
            return
        self.setValue(v, emit=True)
