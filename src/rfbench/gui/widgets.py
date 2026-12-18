"""Small reusable widgets."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont, QKeyEvent, QTextCursor, QWheelEvent
from PySide6.QtWidgets import QDoubleSpinBox, QLineEdit, QPlainTextEdit

from ..units import format_freq, parse_value


class FreqEdit(QLineEdit):
    """Frequency entry with unit parsing. Up/Down keys and the mouse wheel step by ``step_hz``.

    Emits ``valueChanged`` only when the user commits a new valid value.
    """

    valueChanged = Signal(float)

    def __init__(self, value: float = 0.0, *, minimum: float = 0.0, maximum: float = 100e9,
                 step_hz: float = 1e6, allow_negative: bool = False, parent=None):
        super().__init__(parent)
        self._value = value
        self.minimum, self.maximum = minimum, maximum
        self.step_hz = step_hz
        self.allow_negative = allow_negative
        self.setText(format_freq(value))
        self.setToolTip("Type a value such as 2.4G, 433.92 MHz or 10k. Up/Down or the mouse wheel steps it.")
        self.editingFinished.connect(self._commit)

    def value(self) -> float:
        return self._value

    def setValue(self, hz: float, emit: bool = False) -> None:
        lo = -self.maximum if self.allow_negative else self.minimum
        hz = min(max(hz, lo), self.maximum)
        changed = hz != self._value
        self._value = hz
        self.setText(format_freq(hz))
        self.setStyleSheet("")
        if emit and changed:
            self.valueChanged.emit(hz)

    def setRange(self, minimum: float, maximum: float) -> None:
        self.minimum, self.maximum = minimum, maximum

    def _commit(self) -> None:
        try:
            hz = parse_value(self.text(), "Hz")
        except ValueError:
            self.setStyleSheet("color: #d32f2f;")
            return
        self.setValue(hz, emit=True)

    def _step(self, n: int) -> None:
        self.setValue(self._value + n * self.step_hz, emit=True)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key_Up:
            self._step(1)
        elif event.key() == Qt.Key_Down:
            self._step(-1)
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self.hasFocus():
            self._step(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            super().wheelEvent(event)


def level_spin(value: float = 0.0, minimum: float = -150.0, maximum: float = 30.0, step: float = 1.0,
               suffix: str = " dBm", decimals: int = 2) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(minimum, maximum)
    sb.setDecimals(decimals)
    sb.setSingleStep(step)
    sb.setSuffix(suffix)
    sb.setValue(value)
    sb.setKeyboardTracking(False)  # emit after typing is finished, not per keystroke
    sb.setAccelerated(True)
    return sb


class _LogSignal(QObject):
    record = Signal(str, int)


class QtLogHandler(logging.Handler):
    """Forwards log records to the GUI thread."""

    def __init__(self) -> None:
        super().__init__()
        self.bridge = _LogSignal()
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bridge.record.emit(self.format(record), record.levelno)
        except RuntimeError:
            pass  # widget already destroyed during shutdown


class LogView(QPlainTextEdit):
    MAX_LINES = 5000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(self.MAX_LINES)
        font = QFont("Consolas")
        font.setStyleHint(QFont.Monospace)
        font.setPointSize(9)
        self.setFont(font)

    def append_record(self, text: str, level: int) -> None:
        color = "#d32f2f" if level >= logging.ERROR else "#e0a000" if level >= logging.WARNING else None
        if color:
            from html import escape
            self.appendHtml(f'<span style="color:{color}">{escape(text)}</span>')
        else:
            self.appendPlainText(text)
        self.moveCursor(QTextCursor.End)
