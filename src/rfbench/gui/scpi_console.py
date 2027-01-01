"""SCPI console: talk to any SCPI instrument by hand (no driver needed)."""

from __future__ import annotations

import asyncio
import logging
import time

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from ..core.worker import InstrumentWorker, NO_RETRY
from ..instruments.base import InstrumentError
from ..instruments.scpi import ScpiSession
from . import tasks, theme
from .components import ElidedLabel, button, divider, label

log = logging.getLogger(__name__)

QUICK = ("*IDN?", "SYST:ERR?", "*OPT?", "*RST", "*CLS", "*OPC?")


class ScpiConsole(QWidget):
    status = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.session: ScpiSession | None = None
        self.worker: InstrumentWorker | None = None
        self.history: list[str] = []
        self._hist_pos = 0
        self._build()

    def _build(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(16, 12, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("SCPI console", "h1"))
        titles.addWidget(ElidedLabel("Any LAN or VISA instrument: host[:port] (raw socket, port 5025 by default) or a VISA "
                               "resource such as USB0::0x0957::0x1F01::MY123::INSTR.", "faint"))
        head.addLayout(titles, 1)
        self.cb_target = QComboBox()
        self.cb_target.setEditable(True)
        self.cb_target.setMinimumWidth(280)
        recent = QSettings().value("scpi/recent", []) or []
        self.cb_target.addItems([r for r in (recent if isinstance(recent, list) else [recent]) if r])
        self.cb_target.lineEdit().setPlaceholderText("192.168.1.20 or 192.168.1.20:5025")
        head.addWidget(self.cb_target)
        self.btn_connect = button("Connect", variant="primary", on_click=self.toggle_connection)
        head.addWidget(self.btn_connect)

        body = QVBoxLayout()
        body.setContentsMargins(16, 10, 16, 14)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(theme.mono_font(10))
        self.log_view.setMaximumBlockCount(5000)
        body.addWidget(self.log_view, 1)
        row = QHBoxLayout()
        self.ed_cmd = QLineEdit()
        self.ed_cmd.setFont(theme.mono_font(10))
        self.ed_cmd.setPlaceholderText("Command, Enter to send. A '?' in the command reads the reply. Up/Down: history")
        self.ed_cmd.returnPressed.connect(self.send_current)
        self.ed_cmd.installEventFilter(self)
        row.addWidget(self.ed_cmd, 1)
        row.addWidget(button("Send", on_click=self.send_current))
        body.addLayout(row)
        quick = QHBoxLayout()
        for cmd in QUICK:
            quick.addWidget(button(cmd, on_click=lambda _=False, c=cmd: self.send(c)))
        quick.addStretch(1)
        quick.addWidget(button("Clear", on_click=self.log_view.clear))
        body.addLayout(quick)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(divider())
        lay.addLayout(body, 1)
        self._set_connected(False)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - history with Up / Down
        from PySide6.QtCore import QEvent
        if obj is self.ed_cmd and event.type() == QEvent.KeyPress and self.history:
            if event.key() in (Qt.Key_Up, Qt.Key_Down):
                step = -1 if event.key() == Qt.Key_Up else 1
                self._hist_pos = max(0, min(len(self.history), self._hist_pos + step))
                self.ed_cmd.setText(self.history[self._hist_pos] if self._hist_pos < len(self.history) else "")
                return True
        return super().eventFilter(obj, event)

    def _append(self, text: str, role: str = "") -> None:
        p = theme.current()
        color = {"out": p.text, "in": p.trace, "err": p.danger, "info": p.text_faint}.get(role, p.text)
        stamp = time.strftime("%H:%M:%S")
        safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self.log_view.appendHtml(f'<span style="color:{p.text_faint}">{stamp}</span> '
                                 f'<span style="color:{color}">{safe}</span>')
        self.log_view.moveCursor(QTextCursor.End)

    def _set_connected(self, on: bool) -> None:
        self.btn_connect.setText("Disconnect" if on else "Connect")
        self.ed_cmd.setEnabled(on)
        self.cb_target.setEnabled(not on)

    # ---- connection -----------------------------------------------------------------------
    def toggle_connection(self) -> None:
        if self.session is not None:
            self.disconnect()
            return
        target = self.cb_target.currentText().strip()
        if target:
            tasks.run(self.connect(target), "SCPI connect")

    async def connect(self, target: str) -> None:
        self.worker = InstrumentWorker(f"scpi:{target}", default_timeout_s=15.0, default_retry=NO_RETRY)
        self._append(f"connecting to {target} …", "info")
        try:
            self.session = await self.worker.call(ScpiSession.open, target, name="open")
            idn = await self.worker.call(self.session.query, "*IDN?", name="idn")
        except BaseException as exc:
            self._append(f"could not connect: {exc}", "err")
            self.session = None
            self.worker.shutdown()
            self.worker = None
            raise
        self._append(f"connected: {idn}", "info")
        self.cb_target.setCurrentText(target)
        recent = [target] + [self.cb_target.itemText(i) for i in range(self.cb_target.count())
                             if self.cb_target.itemText(i) != target]
        QSettings().setValue("scpi/recent", recent[:10])
        self._set_connected(True)
        self.ed_cmd.setFocus()

    def disconnect(self) -> None:
        if self.session is not None:
            self.session.close()
        if self.worker is not None:
            self.worker.shutdown()
        self.session = self.worker = None
        self._set_connected(False)
        self._append("disconnected", "info")

    # ---- commands -------------------------------------------------------------------------
    def send_current(self) -> None:
        cmd = self.ed_cmd.text().strip()
        if not cmd:
            return
        self.ed_cmd.clear()
        if not self.history or self.history[-1] != cmd:
            self.history.append(cmd)
        self._hist_pos = len(self.history)
        self.send(cmd)

    def send(self, cmd: str) -> None:
        if self.session is not None:
            tasks.run(self._send(cmd), "")

    async def _send(self, cmd: str) -> str | None:
        self._append(f"> {cmd}", "out")
        s = self.session
        try:
            if "?" in cmd:
                reply = await self.worker.call(s.query, cmd, name="query")
                self._append(f"< {reply if len(reply) < 4000 else reply[:4000] + f' … ({len(reply)} chars)'}", "in")
                return reply
            await self.worker.call(s.write, cmd, name="write")
            return None
        except (InstrumentError, asyncio.TimeoutError, TimeoutError) as exc:
            self._append(f"! {exc}", "err")
            return None
