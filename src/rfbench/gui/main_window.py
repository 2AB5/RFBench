"""Main window: instrument rail on the left, the selected instrument's page, a log drawer."""

from __future__ import annotations

import logging
import platform
import sys
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton,
    QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__
from ..core import export
from ..core.controllers import AnalyzerController, GeneratorController, VnaController
from ..core.measurements import TraceMode
from ..units import format_freq
from ..core.corrections import Corrections
from ..core.session import AnalyzerEntry, GeneratorEntry, Session
from ..instruments import registry
from ..instruments.base import DeviceAddress, SignalGenerator, SpectrumAnalyzer
from ..instruments.vna import VectorNetworkAnalyzer
from ..sdk import bb_api, sm_api, vsg_api
from . import tasks
from .analyzer_view import AnalyzerView
from .vna_view import VnaView
from .device_dialog import DeviceDialog
from .generator_view import GeneratorView
from . import theme
from .components import ElidedLabel, Led, button, divider, icon, label, restyle
from .widgets import LogView, QtLogHandler

log = logging.getLogger("rfbench.gui")


def app_data_dir() -> Path:
    path = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation) or Path.home() / ".rfbench")
    path.mkdir(parents=True, exist_ok=True)
    return path


class NavCard(QFrame):
    """One instrument in the rail: status light, name, address and a live readout."""

    def __init__(self, key: str, title: str, subtitle: str, kind: str, on_select, on_close):
        super().__init__()
        self.key = key
        self.kind = kind
        self.setObjectName("NavCard")
        self.setCursor(Qt.PointingHandCursor)
        self._on_select = on_select
        g = QHBoxLayout(self)
        g.setContentsMargins(10, 8, 6, 8)
        g.setSpacing(10)
        self.led = Led("ok")
        g.addWidget(self.led, 0, Qt.AlignTop | Qt.AlignHCenter)
        v = QVBoxLayout()
        v.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.title = ElidedLabel(title)
        self.title.setStyleSheet("font-weight: 600;")
        top.addWidget(self.title, 1)
        v.addLayout(top)
        v.addWidget(ElidedLabel(subtitle, "faint"))
        self.readout = ElidedLabel("—", "value")
        self.readout.setStyleSheet(f"color: {theme.current().text_muted}; font-size: 9pt;")
        v.addWidget(self.readout)
        g.addLayout(v, 1)
        close = QToolButton()
        close.setProperty("variant", "ghost")
        close.setIcon(icon("x", theme.current().text_faint, 12))
        close.setToolTip("Disconnect")
        close.clicked.connect(lambda: on_close(self.key))
        g.addWidget(close, 0, Qt.AlignTop)

    def set_selected(self, on: bool) -> None:
        self.setProperty("selected", on)
        restyle(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._on_select(self.key)
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, log_handler: QtLogHandler | None = None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1480, 920)
        self.analyzers: dict[str, tuple[AnalyzerController, AnalyzerView]] = {}
        self.generators: dict[str, tuple[GeneratorController, GeneratorView]] = {}
        self.vnas: dict[str, tuple[VnaController, VnaView]] = {}
        self.cards: dict[str, NavCard] = {}
        self._selected: str | None = None
        self._last = {"analyzer": None, "generator": None}
        self._sim_count = {"sim-analyzer": 1, "sim-generator": 1, "sim-blx": 1}
        self._error_box_open = False
        self._closing = False

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_rail())
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QStackedWidget()
        self.placeholder = self._welcome_page()
        self.stack.addWidget(self.placeholder)
        from .sequence_view import SequenceView
        self.sequence_view = SequenceView(
            lambda: [(c.title, c) for c, _ in self.analyzers.values() if c.connected],
            lambda: [(c.title, c) for c, _ in self.generators.values() if c.connected]
            + ([(self.mixer_view.up.title, self.mixer_view.up)] if self.mixer_view.up is not None else []))
        self.sequence_view.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self.stack.addWidget(self.sequence_view)
        from .pulse_calc_view import PulseCalcView
        self.pulse_calc_view = PulseCalcView(lambda: [c for c, _ in self.generators.values()],
                                             lambda: [c for c, _ in self.analyzers.values()])
        self.pulse_calc_view.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self.stack.addWidget(self.pulse_calc_view)
        from .mixer_view import MixerView
        self.mixer_view = MixerView(lambda: [(c.title, c) for c, _ in self.generators.values() if c.connected])
        self.mixer_view.status.connect(lambda m: self.statusBar().showMessage(m, 8000))
        self.mixer_view.roles_changed.connect(self._update_mixer_banners)
        self.stack.addWidget(self.mixer_view)
        from .scpi_console import ScpiConsole
        self.scpi_console = ScpiConsole()
        self.scpi_console.status.connect(lambda m: self.statusBar().showMessage(m, 8000))
        self.stack.addWidget(self.scpi_console)
        from .iq_viewer import IQViewer
        self.iq_viewer = IQViewer(lambda: [(c.title, v.time_view) for c, v in self.analyzers.values()])
        self.iq_viewer.status.connect(lambda m: self.statusBar().showMessage(m, 8000))
        self.stack.addWidget(self.iq_viewer)
        right.addWidget(self.stack, 1)
        self.log_view = LogView()
        self.log_view.setObjectName("Log")
        self.log_drawer = QWidget()
        ld = QVBoxLayout(self.log_drawer)
        ld.setContentsMargins(0, 0, 0, 0)
        ld.setSpacing(0)
        ld.addWidget(divider())
        ld.addWidget(self.log_view)
        self.log_drawer.setFixedHeight(170)
        self.log_drawer.setVisible(QSettings().value("log_open", False, type=bool))
        right.addWidget(self.log_drawer)
        holder = QWidget()
        holder.setLayout(right)
        root.addWidget(holder, 1)
        self.setCentralWidget(central)
        if log_handler is not None:
            log_handler.bridge.record.connect(self.log_view.append_record)

        self.diag_label = QLabel()
        self.statusBar().addPermanentWidget(self.diag_label)
        self.btn_log = QPushButton("Log")
        self.btn_log.setProperty("variant", "ghost")
        self.btn_log.setIcon(icon("log", theme.current().text_muted))
        self.btn_log.setCheckable(True)
        self.btn_log.setChecked(self.log_drawer.isVisible())
        self.btn_log.toggled.connect(self._toggle_log)
        self.statusBar().addPermanentWidget(self.btn_log)
        self._build_actions()
        tasks.errors.failed.connect(self._on_task_failed)

        self.diag_timer = QTimer(self)
        self.diag_timer.timeout.connect(self._poll_diagnostics)
        self.diag_timer.start(5000)
        self.card_timer = QTimer(self)
        self.card_timer.timeout.connect(self._refresh_cards)
        self.card_timer.start(500)

        settings = QSettings()
        if settings.value("geometry"):
            self.restoreGeometry(settings.value("geometry"))
        self._fit_to_screen()

    # ---- rail and pages -------------------------------------------------------------------
    def _build_rail(self) -> QWidget:
        rail = QWidget()
        rail.setObjectName("Rail")
        rail.setFixedWidth(256)
        v = QVBoxLayout(rail)
        v.setContentsMargins(14, 16, 14, 14)
        v.setSpacing(6)
        brand = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(icon("wave", theme.current().accent, 20).pixmap(20, 20))
        brand.addWidget(mark)
        name = label(APP_NAME, "h2")
        brand.addWidget(name)
        brand.addStretch(1)
        brand.addWidget(label(__version__, "faint"))
        v.addLayout(brand)
        v.addSpacing(14)
        v.addWidget(label("Instruments", "eyebrow"))
        # The instrument list scrolls, so many instruments never make the window taller.
        cards = QWidget()
        cards.setObjectName("RailList")
        self.card_list = QVBoxLayout(cards)
        self.card_list.setContentsMargins(0, 0, 0, 0)
        self.card_list.setSpacing(4)
        self.empty_rail = label("Nothing connected yet.", "faint")
        self.card_list.addWidget(self.empty_rail)
        self.card_list.addStretch(1)
        from PySide6.QtWidgets import QScrollArea, QFrame as _QFrame
        self.card_scroll = QScrollArea()
        self.card_scroll.setWidget(cards)
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(_QFrame.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.card_scroll.setMinimumHeight(70)
        self.card_scroll.viewport().setAutoFillBackground(False)
        v.addWidget(self.card_scroll, 3)
        v.addSpacing(14)
        v.addWidget(label("Tools", "eyebrow"))
        self.tool_cards: dict[str, QPushButton] = {}
        for key, text, ic in (("__sequence__", "Test sequence", "checklist"),
                              ("__pulsecalc__", "Pulse calculator", "calculator"), ("__mixer__", "Mixer", "mixer"),
                              ("__iqview__", "IQ recordings", "recording"), ("__scpi__", "SCPI console", "terminal")):
            b = button(text, icon_name=ic, variant="ghost", on_click=lambda _=False, k=key: self.select(k))
            b.setStyleSheet("text-align: left; padding-left: 8px;")
            b.setCheckable(True)
            self.tool_cards[key] = b
            v.addWidget(b)
        v.addStretch(0)
        add = button("Add instrument", icon_name="plus", variant="primary", on_click=self.open_device_dialog,
                     tooltip="Scan USB, add a networked instrument or a remote bench (Ctrl+N)")
        v.addWidget(add)
        sim = button("Simulated instrument", icon_name="scope")
        menu = QMenu(sim)
        menu.addAction("Spectrum analyzer", lambda: self._add_sim("sim-analyzer"))
        menu.addAction("Vector signal generator (VSG60A-like)", lambda: self._add_sim("sim-generator"))
        menu.addAction("CW generator with pulse (BLX-like)", lambda: self._add_sim("sim-blx"))
        menu.addAction("Vector network analyzer", lambda: self._add_sim("sim-vna"))
        sim.setMenu(menu)
        v.addWidget(sim)
        v.addSpacing(8)
        self.btn_rf_all = button("All RF off", icon_name="power", variant="danger-outline",
                                 tooltip="Switch every generator's RF output off (F12)", on_click=self.rf_off_all)
        self.btn_rf_all.setIcon(icon("power", theme.current().danger))
        v.addWidget(self.btn_rf_all)
        return rail

    def _welcome_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        v = QVBoxLayout(page)
        v.setAlignment(Qt.AlignCenter)
        box = QVBoxLayout()
        box.setSpacing(10)
        box.addWidget(label("No instrument selected", "h1"), 0, Qt.AlignHCenter)
        box.addWidget(label("Connect a BB60D, SM435B, VSG60A or Vaunix BLX over USB or Ethernet,\n"
                            "or a remote bench (for example a Raspberry Pi in the lab).", "muted"), 0,
                      Qt.AlignHCenter)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Add instrument", icon_name="plus", variant="primary", on_click=self.open_device_dialog))
        row.addWidget(button("Try a simulated bench", icon_name="scope", on_click=self._sim_bench))
        row.addStretch(1)
        box.addSpacing(8)
        box.addLayout(row)
        v.addLayout(box)
        return page

    def _sim_bench(self) -> None:
        for d in ("sim-analyzer", "sim-generator"):
            self._add_sim(d)

    def _toggle_log(self, on: bool) -> None:
        self.log_drawer.setVisible(on)
        QSettings().setValue("log_open", on)

    def _add_card(self, key: str, ctl, kind: str) -> None:
        info = ctl.info
        where = info.extra.get("connection") if info and info.extra else None
        sub = f"{ {'analyzer': 'Analyzer', 'vna': 'VNA'}.get(kind, 'Generator')} · {where or (info.address if info else key)}"
        card = NavCard(key, ctl.title, sub, kind, self.select, lambda k: tasks.run(self._disconnect(k), f"Disconnect {k}"))
        self.cards[key] = card
        self.empty_rail.setVisible(False)
        self.card_list.insertWidget(self.card_list.count() - 1, card)  # above the stretch

    def _update_mixer_banners(self) -> None:
        """A banner on each generator page the mixer drives."""
        up = self.mixer_view.up
        for ctl, view in self.generators.values():
            role = None
            if up is not None:
                role = "IF" if ctl is up.if_gen else "LO" if ctl is up.lo_gen else None
            view.set_mixer_role(role, lambda: self.select("__mixer__"))

    def select(self, key: str | None) -> None:
        """Show the page of instrument ``key`` (None = welcome page)."""
        self._selected = key
        for k, card in self.cards.items():
            card.set_selected(k == key)
        for k, b in getattr(self, "tool_cards", {}).items():
            b.setChecked(k == key)
        if key == "__sequence__":
            self.stack.setCurrentWidget(self.sequence_view)
        elif key == "__pulsecalc__":
            self.stack.setCurrentWidget(self.pulse_calc_view)
        elif key == "__scpi__":
            self.stack.setCurrentWidget(self.scpi_console)
        elif key == "__mixer__":
            self.stack.setCurrentWidget(self.mixer_view)
        elif key == "__iqview__":
            self.stack.setCurrentWidget(self.iq_viewer)
        elif key in self.analyzers:
            self.stack.setCurrentWidget(self.analyzers[key][1])
            self._last["analyzer"] = key
        elif key in self.generators:
            self.stack.setCurrentWidget(self.generators[key][1])
            self._last["generator"] = key
        elif key in self.vnas:
            self.stack.setCurrentWidget(self.vnas[key][1])
        else:
            self.stack.setCurrentWidget(self.placeholder)

    def _refresh_cards(self) -> None:
        for key, (ctl, view) in self.analyzers.items():
            card = self.cards.get(key)
            if card:
                s = ctl.settings
                card.readout.setText(f"{format_freq(s.center_hz)} · span {format_freq(s.span_hz)}")
                card.led.set_state("busy" if ctl.running else "ok")
        for key, (ctl, view) in self.generators.items():
            card = self.cards.get(key)
            if card:
                st = ctl.driver.state
                card.readout.setText(f"{format_freq(st.frequency_hz)} · {st.level_dbm:.1f} dBm")
                card.led.set_state("rf" if st.rf_on else "ok")
        for key, (ctl, view) in self.vnas.items():
            card = self.cards.get(key)
            if card:
                s = ctl.settings
                card.readout.setText(f"{format_freq(s.start_hz)} – {format_freq(s.stop_hz)} · {s.points} pts")
                card.led.set_state("busy" if ctl.running else "ok")

    def _fit_to_screen(self) -> None:
        """Keep the whole window (and the RF OFF button) on screen."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        if frame.width() > avail.width() or frame.height() > avail.height():
            self.showNormal()
            self.resize(min(self.width(), int(avail.width() * 0.95)), min(self.height(), int(avail.height() * 0.92)))
        frame = self.frameGeometry()
        x = min(max(frame.x(), avail.x()), avail.right() - frame.width() + 1)
        y = min(max(frame.y(), avail.y()), avail.bottom() - frame.height() + 1)
        self.move(max(x, avail.x()), max(y, avail.y()))

    # ---- actions -------------------------------------------------------------------------
    def _action(self, text: str, slot, shortcut: str | None = None, tip: str = "") -> QAction:
        a = QAction(text, self)
        a.triggered.connect(slot)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if tip:
            a.setStatusTip(tip)
        return a

    def _build_actions(self) -> None:
        self.act_connect = self._action("Connect…", self.open_device_dialog, "Ctrl+N", "Find and connect instruments")
        self.act_add_sa = self._action("Add simulated analyzer", lambda: self._add_sim("sim-analyzer"))
        self.act_add_sg = self._action("Add simulated generator", lambda: self._add_sim("sim-generator"))
        self.act_disconnect_all = self._action("Disconnect all", lambda: tasks.run(self.disconnect_all(), "Disconnect"))
        self.act_rf_off = self._action("RF OFF (F12)", self.rf_off_all, "F12",
                                       "Switch every generator's RF output off")
        self.act_rf_toggle = self._action("Toggle RF (current generator)", self._toggle_rf, "Ctrl+R")
        self.act_run = self._action("Run / stop (current analyzer)", self._toggle_run, "F5")
        self.act_single = self._action("Single sweep", lambda: self._current_analyzer_call("single"), "F6")
        self.act_peak = self._action("Peak search", lambda: self._current_analyzer_call("peak_search"), "F7")
        self.act_run_all = self._action("Run all analyzers", lambda: [v.start() for _, v in self.analyzers.values()])
        self.act_stop_all = self._action("Stop all analyzers", self.stop_all)
        self.act_csv = self._action("Export trace CSV…", lambda: self._export("csv"), "Ctrl+E")
        self.act_img = self._action("Export plot PNG/JPG…", lambda: self._export("image"), "Ctrl+Shift+E")
        self.act_shot = self._action("Save window screenshot…", self._screenshot)
        self.act_state = self._action("Save instrument state (JSON)…", self._save_state)
        self.act_save = self._action("Save session…", self._save_session, "Ctrl+S")
        self.act_open = self._action("Open session…", self._open_session, "Ctrl+O")
        self.act_restore = self._action("Restore last session", self._restore_last)
        self.act_quit = self._action("Quit", self.close, "Ctrl+Q")
        self.act_about = self._action("About / SDK info", self._about)

        self.act_add_blx = self._action("Add simulated BLX generator", lambda: self._add_sim("sim-blx"))
        self.act_theme = self._action("Light theme", self._toggle_theme)
        self.act_theme.setCheckable(True)
        self.act_theme.setChecked(theme.current().name == "light")
        self.act_log = self._action("Log", lambda: self.btn_log.toggle(), "Ctrl+L")
        self.act_sequence = self._action("Test sequence…", lambda: self.select("__sequence__"), "Ctrl+T",
                                         "Run generator / analyzer steps with pass/fail limits and save a report")
        self.act_pulsecalc = self._action("Pulse calculator…", lambda: self.select("__pulsecalc__"), None,
                                          "Duty cycle, average power and the spectrum / zero-span readings to expect")
        self.act_scpi = self._action("SCPI console…", lambda: self.select("__scpi__"), None,
                                     "Send SCPI commands to any LAN / VISA instrument")
        self.act_mixer = self._action("Mixer…", lambda: self.select("__mixer__"), None,
                                      "Drive an IF and an LO generator as one generator at RF")
        self.act_iqview = self._action("IQ recordings…", lambda: self.select("__iqview__"), "Ctrl+I",
                                       "View, annotate and save SigMF and other IQ recordings")
        m = self.menuBar().addMenu("&File")
        for a in (self.act_open, self.act_save, self.act_restore, None, self.act_csv, self.act_img,
                  self.act_shot, self.act_state, None, self.act_quit):
            m.addSeparator() if a is None else m.addAction(a)
        m = self.menuBar().addMenu("&Instruments")
        for a in (self.act_connect, self.act_add_sa, self.act_add_sg, self.act_add_blx, None, self.act_disconnect_all):
            m.addSeparator() if a is None else m.addAction(a)
        m = self.menuBar().addMenu("&Measure")
        for a in (self.act_run, self.act_single, self.act_peak, None, self.act_run_all, self.act_stop_all, None,
                  self.act_sequence, self.act_pulsecalc, self.act_mixer, self.act_iqview, self.act_scpi):
            m.addSeparator() if a is None else m.addAction(a)
        m = self.menuBar().addMenu("&Generator")
        m.addAction(self.act_rf_toggle)
        m.addAction(self.act_rf_off)
        m = self.menuBar().addMenu("&View")
        m.addAction(self.act_log)
        m.addAction(self.act_theme)
        self.menuBar().addMenu("&Help").addAction(self.act_about)

    def _toggle_theme(self, light: bool) -> None:
        theme.apply(QApplication.instance(), "light" if light else "dark")
        self.statusBar().showMessage("Theme changed. Plots and icons fully update after a restart.", 8000)

    # ---- connecting --------------------------------------------------------------------
    def connected_keys(self) -> set[str]:
        return set(self.analyzers) | set(self.generators) | set(self.vnas)

    def open_device_dialog(self) -> None:
        dlg = DeviceDialog(self.connected_keys(), self)
        if dlg.exec():
            for addr in dlg.selected:
                tasks.run(self.connect_instrument(addr), f"Connect {addr}")

    def _add_sim(self, driver: str) -> None:
        n = self._sim_count[driver]
        self._sim_count[driver] += 1
        label = {"sim-analyzer": "SA", "sim-generator": "SG", "sim-blx": "BLX"}[driver] + str(n)
        tasks.run(self.connect_instrument(DeviceAddress(driver, label=label)), f"Connect {label}")

    async def connect_instrument(self, address: DeviceAddress | str):
        driver = registry.create(address)
        key = str(driver.address)
        if key in self.connected_keys():
            self.statusBar().showMessage(f"{key} is already connected", 5000)
            return None
        self.statusBar().showMessage(f"Connecting {key}… (USB analyzers can take up to 20 s)")
        if isinstance(driver, SpectrumAnalyzer):
            ctl: AnalyzerController | GeneratorController | VnaController = AnalyzerController(driver)
        elif isinstance(driver, SignalGenerator):
            ctl = GeneratorController(driver)
        elif isinstance(driver, VectorNetworkAnalyzer):
            ctl = VnaController(driver)
        else:  # pragma: no cover
            raise TypeError(type(driver))
        try:
            info = await ctl.connect()
        except BaseException:
            ctl.worker.shutdown()
            self.statusBar().showMessage(f"Could not connect {key}", 8000)
            raise
        key = str(info.address) if not info.address.host else str(info.address)
        if isinstance(ctl, AnalyzerController):
            await ctl.configure(ctl.settings)
            view = AnalyzerView(ctl)
            view.time_view.generators = lambda: [c for c, _ in self.generators.values()]
            view.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
            self.analyzers[key] = (ctl, view)
            kind = "analyzer"
        elif isinstance(ctl, VnaController):
            await ctl.configure(ctl.settings)
            view = VnaView(ctl, loss_targets=self._loss_targets)
            view.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
            self.vnas[key] = (ctl, view)
            kind = "vna"
        else:
            view = GeneratorView(ctl, analyzers=self._analyzer_choices)
            view.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
            self.generators[key] = (ctl, view)
            kind = "generator"
        self.stack.addWidget(view)
        self._add_card(key, ctl, kind)
        self.select(key)
        log.info("Connected %s %s (%s, firmware %s, API %s)", info.vendor, info.model, info.address,
                 info.firmware, info.api_version)
        self.statusBar().showMessage(f"Connected {info.title}", 5000)
        return ctl, view

    def _loss_targets(self):
        """Where a VNA's S21 can go as a loss table: (title, Corrections, refresh)."""
        out = [(f"Analyzer: {c.title}", c.corrections, v.corr_box.refresh_and_emit)
               for c, v in self.analyzers.values()]
        out += [(f"Generator: {c.title}", c.corrections, v.corr_box.refresh_and_emit)
                for c, v in self.generators.values()]
        if self.mixer_view.up is not None:
            mv = self.mixer_view
            out.append(("Mixer conversion loss", mv.config.conversion_loss, mv.loss_box.refresh_and_emit))
        return out

    def _analyzer_choices(self):
        """(title, controller, view) of connected analyzers, for generator sweeps."""
        return [(c.title, c, v) for c, v in self.analyzers.values() if c.connected]

    async def _disconnect(self, key: str) -> None:
        if key in self.analyzers:
            ctl, view = self.analyzers.pop(key)
            view.stop()
        elif key in self.generators:
            ctl, view = self.generators.pop(key)
            view.sweep.stop()
        elif key in self.vnas:
            ctl, view = self.vnas.pop(key)
            view.stop()
        else:
            return
        card = self.cards.pop(key, None)
        if card is not None:
            card.deleteLater()
        self.empty_rail.setVisible(not self.cards)
        self.stack.removeWidget(view)
        view.deleteLater()
        if self._selected == key:
            remaining = list(self.cards)
            self.select(remaining[-1] if remaining else None)
        try:
            if isinstance(ctl, GeneratorController) and ctl.connected:
                await ctl.set_rf(False)
            await ctl.disconnect()
        finally:
            ctl.worker.shutdown()
            if isinstance(ctl, GeneratorController):
                self.mixer_view.refresh_instruments()  # drop a mixer that used it, even if unplugged
        log.info("Disconnected %s", key)

    async def disconnect_all(self) -> None:
        for key in list(self.analyzers) + list(self.generators) + list(self.vnas):
            await self._disconnect(key)

    # ---- commands ------------------------------------------------------------------------
    def current_analyzer(self) -> AnalyzerView | None:
        """The selected analyzer, or the analyzer used most recently."""
        key = self._selected if self._selected in self.analyzers else self._last["analyzer"]
        return self.analyzers[key][1] if key in self.analyzers else None

    def current_generator(self) -> GeneratorView | None:
        key = self._selected if self._selected in self.generators else self._last["generator"]
        return self.generators[key][1] if key in self.generators else None

    def _current_analyzer_call(self, method: str) -> None:
        view = self.current_analyzer()
        if view is not None:
            getattr(view, method)()

    def _toggle_run(self) -> None:
        view = self.current_analyzer()
        if view is not None:
            view.btn_run.toggle()

    def _toggle_rf(self) -> None:
        view = self.current_generator()
        if view is not None:
            view.toggle_rf()

    def stop_all(self) -> None:
        for _, view in self.analyzers.values():
            view.stop()

    def rf_off_all(self) -> None:
        for ctl, view in self.generators.values():
            view.sweep.stop()  # a running sweep must not keep stepping after RF off
            tasks.run(view.rf_off(), f"RF off on {ctl.title}")
        if self.generators:
            self.statusBar().showMessage("RF OFF sent to all generators", 5000)

    def _export(self, kind: str) -> None:
        view = self.current_analyzer()
        if view is None:
            QMessageBox.information(self, APP_NAME, "Select an analyzer tab first.")
            return
        try:
            out = view.export_csv() if kind == "csv" else view.export_image()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        if out:
            self.statusBar().showMessage(f"Saved {out}", 8000)

    def _screenshot(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save screenshot", "rfbench.png",
                                              "PNG image (*.png);;JPEG image (*.jpg)")
        if path:
            self.grab().save(path)
            self.statusBar().showMessage(f"Saved {path}", 8000)

    def instrument_state(self) -> dict:
        return {"app": APP_NAME, "version": __version__,
                "analyzers": [c.state() for c, _ in self.analyzers.values()],
                "generators": [c.state() for c, _ in self.generators.values()]}

    def _save_state(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save instrument state", "rfbench_state.json", "JSON (*.json)")
        if path:
            export.save_json(self.instrument_state(), path)
            self.statusBar().showMessage(f"Saved {path}", 8000)

    # ---- sessions --------------------------------------------------------------------------
    def current_session(self) -> Session:
        s = Session()
        for ctl, view in self.analyzers.values():
            s.analyzers.append(AnalyzerEntry(ctl.address if ctl.info is None else ctl.info.address,
                                             ctl.settings, view.processor.mode.value, view.processor.average_count,
                                             Corrections.from_dict(ctl.corrections.to_dict()), view.view_state()))
        for ctl, view in self.generators.values():
            st = ctl.driver.state
            spec = ctl.waveform.spec if ctl.waveform is not None and st.mode == "iq" else None
            s.generators.append(GeneratorEntry(ctl.info.address if ctl.info else ctl.address, st.frequency_hz,
                                               ctl.requested_level_dbm, ctl.level_reference, spec,
                                               sweep=view.sweep.source(), pulse=view.pulse_state(),
                                               corrections=Corrections.from_dict(ctl.corrections.to_dict())))
        s.mixer = self.mixer_view.session_state()
        s.vnas = [{"address": str(c.info.address if c.info else c.address), "settings": c.settings.to_dict()}
                  for c, _ in self.vnas.values()]
        return s

    def _save_session(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save session", "session.rfbench.json", "Session (*.json)")
        if path:
            self.current_session().save(path)
            self.statusBar().showMessage(f"Saved session {path}", 8000)

    def _open_session(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open session", "", "Session (*.json)")
        if path:
            tasks.run(self.load_session(Session.load(path)), "Load session")

    def _restore_last(self) -> None:
        path = app_data_dir() / "last_session.json"
        if not path.exists():
            QMessageBox.information(self, APP_NAME, "No saved session yet.")
            return
        tasks.run(self.load_session(Session.load(path)), "Restore session")

    async def load_session(self, session: Session) -> None:
        """Connect the session's instruments and apply their settings. RF stays off."""
        for entry in session.analyzers:
            key = str(entry.address)
            pair = self.analyzers.get(key) or await self._connect_quietly(entry.address)
            if pair:
                _, view = pair
                view.cb_mode.setCurrentIndex(max(0, view.cb_mode.findData(TraceMode(entry.trace_mode).value)))
                view.sp_avg.setValue(entry.average_count)
                view.corr_box.set_corrections(entry.corrections)
                await view.apply(entry.settings)
                view.restore_view_state(entry.view)
        for entry in session.generators:
            key = str(entry.address)
            pair = self.generators.get(key) or await self._connect_quietly(entry.address)
            if pair:
                _, view = pair
                view.corr_box.blockSignals(True)  # the level is applied below, with the corrections in place
                view.corr_box.set_corrections(entry.corrections)
                view.corr_box.blockSignals(False)
                await view.apply(entry.frequency_hz, entry.level_dbm, entry.level_reference, entry.waveform)
                await view.restore_pulse(entry.pulse)
                if entry.sweep:
                    view.sweep.load_source(entry.sweep)  # restored, not started
        for entry in session.vnas:
            from ..instruments.vna import VnaSettings
            key = entry.get("address", "")
            pair = self.vnas.get(key) or await self._connect_quietly(DeviceAddress.parse(key))
            if pair:
                ctl, view = pair
                view._load(await ctl.configure(VnaSettings.from_dict(entry.get("settings") or {})))
        if session.mixer:
            self.mixer_view.restore(session.mixer)
        log.info("Session loaded (%d analyzers, %d generators)", len(session.analyzers), len(session.generators))

    async def _connect_quietly(self, address: DeviceAddress):
        try:
            return await self.connect_instrument(address)
        except Exception as exc:  # noqa: BLE001
            log.error("Could not connect %s: %s", address, exc)
            return None

    # ---- status / errors ------------------------------------------------------------------
    def _poll_diagnostics(self) -> None:
        if not self.isVisible():
            return
        for ctl, _ in list(self.analyzers.values()) + list(self.generators.values()):
            if ctl.connected and ctl.worker.pending == 0:
                tasks.run(self._diag(ctl), "")

    async def _diag(self, ctl) -> None:
        try:
            d = await ctl.diagnostics()
        except Exception:  # noqa: BLE001 - diagnostics are best effort
            return
        temps = [v for k, v in d.items() if k.startswith("temp")]
        if temps:
            ctl._last_temp = max(temps)  # noqa: SLF001
        parts = []
        for c, _ in list(self.analyzers.values()) + list(self.generators.values()):
            t = getattr(c, "_last_temp", None)
            if t is not None:
                parts.append(f"{c.title}: {t:.1f} °C")
        self.diag_label.setText("   ".join(parts))

    def _on_task_failed(self, what: str, message: str) -> None:
        if not what:
            return
        self.statusBar().showMessage(f"{what}: {message}", 10000)
        if self._error_box_open or self._closing:
            return
        self._error_box_open = True
        try:
            QMessageBox.warning(self, APP_NAME, f"{what} failed:\n\n{message}")
        finally:
            self._error_box_open = False

    def _about(self) -> None:
        lines = [f"<b>{APP_NAME} {__version__}</b>", f"Python {platform.python_version()} ({platform.architecture()[0]})",
                 f"Platform: {platform.platform()}", ""]
        for name, mod in (("BB60", bb_api), ("SM", sm_api), ("VSG60", vsg_api)):
            lib = mod.api.lib
            if lib.loaded:
                lines.append(f"{name} API {mod.api.api_version()} — {lib.path}")
            else:
                lines.append(f"{name} API: not loaded yet (connect or scan to load)")
        lines.append("")
        lines.append(f"Data folder: {app_data_dir()}")
        QMessageBox.about(self, f"About {APP_NAME}", "<br>".join(lines))

    # ---- shutdown -------------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        try:
            if self.analyzers or self.generators or self.vnas:
                self.current_session().save(app_data_dir() / "last_session.json")
        except Exception:  # noqa: BLE001
            log.exception("Could not save last session")
        settings = QSettings()
        settings.setValue("geometry", self.saveGeometry())
        self.diag_timer.stop()
        for ctl, view in list(self.analyzers.values()):
            view.btn_run.blockSignals(True)
            ctl.shutdown()
        for ctl, view in list(self.generators.values()):
            view.sweep.stop()
            ctl.shutdown()  # switches RF off first
        for ctl, view in list(self.vnas.values()):
            view.btn_run.blockSignals(True)
            ctl.shutdown()
        self.scpi_console.disconnect() if self.scpi_console.session is not None else None
        self.analyzers.clear()
        self.generators.clear()
        self.vnas.clear()
        super().closeEvent(event)


def excepthook(exc_type, exc, tb) -> None:
    log.critical("Unhandled error", exc_info=(exc_type, exc, tb))
    sys.__excepthook__(exc_type, exc, tb)
