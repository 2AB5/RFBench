"""Add-instrument dialog: this computer (USB), a networked instrument by IP, or a remote bench."""

from __future__ import annotations

import asyncio

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLineEdit, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..instruments import registry
from ..instruments.base import DeviceAddress, DeviceInfo, Kind
from ..instruments.harogic import ETH_DEFAULT_PORT as HAROGIC_ETH_PORT
from ..remote.protocol import DEFAULT_PORT
from ..sdk import search_dirs
from ..sdk.sm_api import SM_DEFAULT_ADDR, SM_DEFAULT_PORT
from . import tasks
from .components import button, label


class DeviceDialog(QDialog):
    def __init__(self, connected: set[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add instrument")
        self.resize(820, 560)
        self.connected = connected
        self.devices: list[tuple[DeviceInfo, str]] = []   # (info, source label)
        self.selected: list[DeviceAddress] = []

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        v.addWidget(label("Add instrument", "h1"))
        v.addWidget(label("Pick instruments from the list (Ctrl/Shift for several) and press Connect.", "muted"))

        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(self._local_tab(), "This computer")
        tabs.addTab(self._network_tab(), "Network instrument")
        tabs.addTab(self._remote_tab(), "Remote bench")
        tabs.setMaximumHeight(190)
        v.addWidget(tabs)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["TYPE", "MODEL", "ADDRESS", "WHERE"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.doubleClicked.connect(self.accept)
        v.addWidget(self.table, 1)

        self.problems = label("", "warning", wrap=True)
        self.problems.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.problems)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", on_click=self.reject))
        self.btn_ok = button("Connect", variant="primary", on_click=self.accept)
        row.addWidget(self.btn_ok)
        v.addLayout(row)
        self._fill([(info, "simulated") for name in registry.SIM_DRIVERS
                    for info in registry.DRIVERS[name].discover()])

    # ---- tabs ---------------------------------------------------------------------------
    def _local_tab(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 10, 0, 0)
        h.setAlignment(Qt.AlignTop)
        self.btn_scan = button("Scan USB", icon_name="antenna", on_click=self.scan)
        h.addWidget(self.btn_scan)
        self.lbl_state = label("Finds BB60, SM, VSG60 and Vaunix instruments attached to this computer.", "faint")
        h.addWidget(self.lbl_state, 1)
        return w

    def _network_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 10, 0, 0)
        self.cb_net = QComboBox()
        self.cb_net.addItem("Signal Hound SM200C / SM435C (10 GbE)", "sm")
        self.cb_net.addItem("HAROGIC NX series analyzer (Ethernet, experimental)", "harogic")
        self.cb_net.addItem("HAROGIC signal generator (Ethernet, experimental)", "harogic-sg")
        self.cb_net.addItem("Vaunix BLX (Ethernet)", "vaunix")
        self.cb_net.addItem("Signal generator (SCPI: Keysight, R&S, Rigol, Siglent …)", "scpi-sg")
        self.cb_net.addItem("Vector network analyzer (SCPI)", "vna")
        self.cb_net.currentIndexChanged.connect(self._net_kind_changed)
        self.ed_ip = QLineEdit(SM_DEFAULT_ADDR)
        self.sp_port = QSpinBox()
        self.sp_port.setRange(1, 65535)
        self.sp_port.setValue(SM_DEFAULT_PORT)
        self.ed_nic = QLineEdit()
        self.ed_nic.setPlaceholderText("optional: this computer's IP on the instrument network")
        f.addRow(label("Instrument", "muted"), self.cb_net)
        f.addRow(label("IP address", "muted"), self.ed_ip)
        f.addRow(label("Port", "muted"), self.sp_port)
        f.addRow(label("Host NIC", "muted"), self.ed_nic)
        self.cb_dialect = QComboBox()
        self.cb_dialect.addItem("Detect from *IDN?", "")
        for key, text in (("ena", "Keysight ENA / Copper Mountain / Siglent"), ("pna", "Keysight PNA / E5080"),
                          ("znx", "R&S ZNB / ZNL / ZNA"), ("librevna", "LibreVNA"), ("harogic", "HAROGIC VNStudio"),
                          ("keysight", "Keysight / Agilent generator"), ("rs", "R&S generator"),
                          ("generic", "Generic SCPI generator")):
            self.cb_dialect.addItem(text, key)
        f.addRow(label("Commands", "muted"), self.cb_dialect)
        f.addRow(button("Add to list", icon_name="plus", on_click=self._add_network))
        f.addRow(label("SCPI instruments: give the IP (raw socket, port 5025 unless changed) or a VISA resource "
                       "such as USB0::0x0957::0x1F01::MY123::INSTR in the address field (VISA needs pyvisa).",
                       "faint", wrap=True))
        self._net_kind_changed()
        return w

    def _remote_tab(self) -> QWidget:
        from ..remote.client import get_token
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 10, 0, 0)
        self.ed_host = QLineEdit()
        self.ed_host.setPlaceholderText("e.g. labpi.local or 192.168.1.40")
        self.sp_rport = QSpinBox()
        self.sp_rport.setRange(1, 65535)
        self.sp_rport.setValue(DEFAULT_PORT)
        self.ed_token = QLineEdit()
        self.ed_token.setEchoMode(QLineEdit.Password)
        self.ed_token.setPlaceholderText("from 'rfbench-server --show-token' on that computer")
        self.ed_host.editingFinished.connect(
            lambda: self.ed_token.setText(get_token(self.ed_host.text().strip(), self.sp_rport.value()) or
                                          self.ed_token.text()))
        f.addRow(label("Host", "muted"), self.ed_host)
        f.addRow(label("Port", "muted"), self.sp_rport)
        f.addRow(label("Token", "muted"), self.ed_token)
        self.btn_remote = button("Scan bench", icon_name="network", on_click=self.scan_remote)
        f.addRow(self.btn_remote)
        f.addRow(label("Run 'rfbench-server' on the lab computer (e.g. a Raspberry Pi) with the instruments "
                       "attached. Its instruments then work here like local ones.", "faint", wrap=True))
        return w

    def _net_kind_changed(self) -> None:
        kind = self.cb_net.currentData()
        is_sm, is_scpi = kind == "sm", kind in ("scpi-sg", "vna")
        is_harogic = kind in ("harogic", "harogic-sg")
        self.sp_port.setEnabled(is_sm or is_scpi or is_harogic)
        self.ed_nic.setEnabled(is_sm)
        if not hasattr(self, "cb_dialect"):
            return
        self.cb_dialect.setEnabled(is_scpi)
        if is_scpi and self.sp_port.value() == SM_DEFAULT_PORT:
            self.sp_port.setValue(5025)
        elif is_sm and self.sp_port.value() in (5025, HAROGIC_ETH_PORT):
            self.sp_port.setValue(SM_DEFAULT_PORT)
        elif is_harogic:
            self.sp_port.setValue(HAROGIC_ETH_PORT)
        if not is_sm and self.ed_ip.text() == SM_DEFAULT_ADDR:
            self.ed_ip.setText({"vaunix": "192.168.100.10", "harogic": "192.168.1.100",
                                "harogic-sg": "192.168.1.100"}.get(kind, ""))

    # ---- actions -------------------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if all(src == "simulated" for _, src in self.devices):
            self.scan()

    def scan(self) -> None:
        self.btn_scan.setEnabled(False)
        self.lbl_state.setText("Scanning… (the first scan loads the vendor libraries)")
        tasks.run(self._scan(), "Instrument scan")

    async def _scan(self) -> None:
        try:
            result = await asyncio.to_thread(registry.discover, True)
        finally:
            self.btn_scan.setEnabled(True)
        keep = [d for d in self.devices if d[1] not in ("this computer", "simulated")]
        self._fill([(d, "simulated" if d.vendor == "Simulated" else "this computer") for d in result.devices] + keep)
        hw = sum(1 for d in result.devices if d.vendor != "Simulated")
        self.lbl_state.setText(f"Found {hw} instrument(s) on this computer.")
        self._show_problems(result.problems)

    def scan_remote(self) -> None:
        host = self.ed_host.text().strip()
        if not host:
            return
        self.btn_remote.setEnabled(False)
        tasks.run(self._scan_remote(host, self.sp_rport.value(), self.ed_token.text().strip()), f"Scan {host}")

    async def _scan_remote(self, host: str, port: int, token: str) -> None:
        from ..remote.client import discover, remote_address, save_token
        try:
            result = await asyncio.to_thread(discover, host, port, token or None)
        finally:
            self.btn_remote.setEnabled(True)
        if token:
            save_token(host, port, token)
        server_host = result.get("server", {}).get("host", host)
        busy = set(result.get("busy", []))
        found = []
        for info in result["devices"]:
            if str(info.address) in busy:
                continue
            remote = remote_address(host, port, info.address)
            found.append((DeviceInfo(remote, info.kind, info.vendor, info.model, info.serial), f"remote · {server_host}"))
        keep = [d for d in self.devices if not d[1].startswith("remote")]
        self._fill(keep + found)
        self._show_problems(result.get("problems", {}), prefix=f"{len(found)} instrument(s) on {server_host}.")

    def _show_problems(self, problems: dict[str, str], prefix: str = "") -> None:
        """One short line; the full messages (library paths, hints) go in the tooltip."""
        names = {"bb60": "BB60", "sm": "SM", "harogic": "HAROGIC analyzer", "vsg60": "VSG60",
                 "harogic-sg": "HAROGIC generator", "vaunix": "Vaunix"}
        missing = [names.get(k, k) for k, msg in problems.items() if "not found" in msg or "Could not load" in msg]
        other = [names.get(k, k) for k in problems if names.get(k, k) not in missing]
        parts = [prefix] if prefix else []
        if missing:
            parts.append(f"No vendor library for {', '.join(missing)}: those drivers are unavailable "
                         f"(see sdk/README.md). Hover for details.")
        if other:
            parts.append(f"Problems with {', '.join(other)}. Hover for details.")
        self.problems.setText("  ".join(parts))
        dirs = ", ".join(str(d) for d in search_dirs()[:4])
        self.problems.setToolTip("\n\n".join(f"{k}: {v}" for k, v in problems.items())
                                 + (f"\n\nFolders searched include: {dirs}" if problems else ""))

    def _add_network(self) -> None:
        ip = self.ed_ip.text().strip()
        if not ip:
            return
        if self.cb_net.currentData() == "sm":
            addr = DeviceAddress("sm", host=ip, port=self.sp_port.value(), label=self.ed_nic.text().strip() or None)
            info = DeviceInfo(addr, Kind.ANALYZER, "Signal Hound", "SM (network)", serial=ip)
        elif self.cb_net.currentData() == "harogic":
            addr = DeviceAddress("harogic", host=ip, port=self.sp_port.value())
            info = DeviceInfo(addr, Kind.ANALYZER, "HAROGIC", "NX (Ethernet)", serial=ip)
        elif self.cb_net.currentData() == "harogic-sg":
            addr = DeviceAddress("harogic-sg", host=ip, port=self.sp_port.value())
            info = DeviceInfo(addr, Kind.GENERATOR, "HAROGIC", "Signal generator (Ethernet)", serial=ip)
        elif self.cb_net.currentData() in ("scpi-sg", "vna"):
            drv = self.cb_net.currentData()
            kind = Kind.VNA if drv == "vna" else Kind.GENERATOR
            dialect = self.cb_dialect.currentData() or None
            if "::" in ip:  # VISA resource
                addr = DeviceAddress(drv, label=ip)
            else:
                addr = DeviceAddress(drv, host=ip, port=self.sp_port.value(), label=dialect)
            info = DeviceInfo(addr, kind, "SCPI", "VNA (SCPI)" if drv == "vna" else "Generator (SCPI)", serial=ip)
        else:
            addr = DeviceAddress("vaunix", host=ip)
            info = DeviceInfo(addr, Kind.GENERATOR, "Vaunix", "BLX (Ethernet)", serial=ip)
        self._fill(self.devices + [(info, "network")])
        self.table.selectRow(self.table.rowCount() - 1)

    def _fill(self, devices: list[tuple[DeviceInfo, str]]) -> None:
        seen, unique = set(), []
        for d, src in devices:
            key = str(d.address)
            if key not in seen:
                seen.add(key)
                unique.append((d, src))
        self.devices = unique
        self.table.setRowCount(len(unique))
        for row, (d, src) in enumerate(unique):
            where = "connected" if str(d.address) in self.connected else src
            values = [{Kind.ANALYZER: "Analyzer", Kind.VNA: "VNA"}.get(d.kind, "Generator"), d.model, str(d.address),
                      where]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if str(d.address) in self.connected:
                    item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
                self.table.setItem(row, col, item)

    def accept(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        self.selected = [self.devices[r][0].address for r in rows
                         if str(self.devices[r][0].address) not in self.connected]
        super().accept()
