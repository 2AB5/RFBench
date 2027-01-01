"""Design tokens, Qt style sheet and plot styling. One source of truth for the look.

Two palettes (dark, light) share the same token names. Red is reserved for RF-on and
destructive actions; the accent marks selection, focus and active state only.
"""

from __future__ import annotations

from dataclasses import dataclass

import pyqtgraph as pg
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

UI_FONTS = ["Inter", "Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Helvetica Neue", "Noto Sans",
            "Ubuntu", "Cantarell", "DejaVu Sans"]
MONO_FONTS = ["JetBrains Mono", "Cascadia Mono", "SF Mono", "Menlo", "Consolas", "Ubuntu Mono",
              "DejaVu Sans Mono"]


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str          # window background
    surface: str     # panels, rail
    surface_2: str   # raised controls, cards
    field: str       # inputs
    border: str
    border_strong: str
    text: str
    text_muted: str
    text_faint: str
    accent: str
    accent_text: str
    danger: str
    danger_soft: str
    warning: str
    success: str
    plot_bg: str
    plot_grid: str
    trace: str
    trace_2: str
    markers: tuple[str, str, str, str]


# Graphite neutrals, like bench-instrument software: colour is kept for meaning (trace,
# markers, RF on, pass/fail), not decoration. The trace is the classic analyzer yellow.
DARK = Palette(
    name="dark", bg="#1c1d1f", surface="#232426", surface_2="#2c2d30", field="#18191a", border="#36383b",
    border_strong="#4a4c50", text="#e4e3df", text_muted="#a09f99", text_faint="#706f6a", accent="#5b9bd5",
    accent_text="#ffffff", danger="#e5484d", danger_soft="#3b2022", warning="#e3a33b", success="#4cb782",
    plot_bg="#0e0f10", plot_grid="#2e3033", trace="#f0d000", trace_2="#4fc1e9",
    markers=("#ff8a3d", "#4fc1e9", "#8fd16a", "#d59ff0"),
)
LIGHT = Palette(
    name="light", bg="#e9e8e4", surface="#f4f3f0", surface_2="#ffffff", field="#ffffff", border="#cfcdc7",
    border_strong="#b3b0a9", text="#1e1e1c", text_muted="#5e5d58", text_faint="#8d8b85", accent="#2f6db0",
    accent_text="#ffffff", danger="#c9302c", danger_soft="#f8e3e2", warning="#a86b00", success="#2b8a4b",
    plot_bg="#fbfbf9", plot_grid="#dcdad5", trace="#1f5fbf", trace_2="#c2410c",
    markers=("#d9480f", "#1971c2", "#2b8a3e", "#862e9c"),
)

_current: Palette = DARK


def current() -> Palette:
    return _current


def font_family(candidates: list[str]) -> str:
    available = set(QFontDatabase.families())
    for name in candidates:
        if name in available:
            return name
    return candidates[-1]


def mono_font(point_size: float = 10, weight: QFont.Weight = QFont.Normal) -> QFont:
    f = QFont(font_family(MONO_FONTS))
    f.setStyleHint(QFont.Monospace)
    f.setPointSizeF(point_size)
    f.setWeight(weight)
    return f


def _check_icon(p: Palette) -> str:
    """Write the checkbox tick as an SVG file (style sheets need a file URL) and return its path."""
    import tempfile
    from pathlib import Path
    path = Path(tempfile.gettempdir()) / f"rfbench-check-{p.name}.svg"
    if not path.exists():
        path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14"><path d="M3 7.2l2.6 2.6L11 4.4" '
                        f'fill="none" stroke="{p.accent_text}" stroke-width="2" stroke-linecap="round" '
                        f'stroke-linejoin="round"/></svg>', encoding="utf-8")
    return path.as_posix()


def stylesheet(p: Palette) -> str:
    ui = font_family(UI_FONTS)
    mono = font_family(MONO_FONTS)
    return f"""
* {{ font-family: "{ui}"; font-size: 9.5pt; color: {p.text}; outline: 0; }}
QMainWindow, QDialog, #Page {{ background: {p.bg}; }}
QWidget#Rail {{ background: {p.surface}; border-right: 1px solid {p.border}; }}
QWidget#RailList, QWidget#Rail QScrollArea, QWidget#Rail QScrollArea > QWidget {{ background: {p.surface}; border: none; }}
QWidget#Inspector, QWidget#SignalPanel {{ background: {p.surface}; }}
QFrame#Divider {{ background: {p.border}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#VDivider {{ background: {p.border}; max-width: 1px; min-width: 1px; border: none; }}

QLabel[role="h1"] {{ font-size: 12.5pt; font-weight: 600; }}
QLabel[role="h2"] {{ font-size: 10.5pt; font-weight: 600; }}
QLabel[role="eyebrow"] {{ font-size: 8.5pt; font-weight: 600; color: {p.text_muted}; }}
QLabel[role="muted"] {{ color: {p.text_muted}; }}
QLabel[role="faint"] {{ color: {p.text_faint}; font-size: 8.5pt; }}
QLabel[role="mono"] {{ font-family: "{mono}"; }}
QLabel[role="value"] {{ font-family: "{mono}"; font-size: 9pt; }}
QLabel[role="annot"] {{ font-family: "{mono}"; font-size: 8.5pt; color: {p.text_muted}; }}
QLabel[role="warning"] {{ color: {p.warning}; }}
QLabel[role="danger"] {{ color: {p.danger}; }}
QLabel[role="pass"] {{ color: {p.success}; font-weight: 700; }}
QLabel[role="fail"] {{ color: {p.danger}; font-weight: 700; }}

QPushButton, QToolButton {{
    background: {p.surface_2}; border: 1px solid {p.border_strong}; border-radius: 3px; padding: 4px 11px;
    min-height: 18px;
}}
QPushButton:hover, QToolButton:hover {{ background: {p.border}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {p.field}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {p.text_faint}; border-color: {p.border}; background: {p.surface}; }}
QPushButton:checked, QToolButton:checked {{ background: {p.field}; border-color: {p.accent}; color: {p.text}; }}
QPushButton[variant="primary"] {{ background: {p.accent}; color: {p.accent_text}; border-color: {p.accent}; font-weight: 600; }}
QPushButton[variant="primary"]:hover {{ border-color: {p.text}; }}
QPushButton[variant="ghost"], QToolButton[variant="ghost"] {{ background: transparent; border-color: transparent; }}
QPushButton[variant="ghost"]:hover, QToolButton[variant="ghost"]:hover {{ background: {p.surface_2}; }}
QPushButton[variant="danger-outline"] {{ background: transparent; color: {p.danger}; border-color: {p.danger}; font-weight: 600; }}
QPushButton[variant="danger-outline"]:hover {{ background: {p.danger_soft}; }}
QPushButton[segment="left"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QPushButton[segment="mid"] {{ border-radius: 0; border-left: none; }}
QPushButton[segment="right"] {{ border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: none; }}

QPushButton#RfSwitch {{
    background: {p.surface_2}; color: {p.text_muted}; border: 1px solid {p.border_strong}; border-radius: 3px;
    padding: 6px 16px; font-weight: 700; min-height: 22px; min-width: 84px;
}}
QPushButton#RfSwitch:checked {{ background: {p.danger}; color: #ffffff; border-color: {p.danger}; }}

QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit {{
    background: {p.field}; border: 1px solid {p.border}; border-radius: 2px; padding: 3px 6px;
    selection-background-color: {p.accent}; selection-color: {p.accent_text};
}}
QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover {{ border-color: {p.border_strong}; }}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QPlainTextEdit:focus {{ border-color: {p.accent}; }}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ color: {p.text_faint}; }}
QLineEdit[invalid="true"] {{ border-color: {p.danger}; }}
QComboBox::drop-down {{ border: none; width: 16px; }}
QComboBox QAbstractItemView {{ background: {p.surface_2}; border: 1px solid {p.border_strong}; padding: 2px;
    selection-background-color: {p.accent}; selection-color: {p.accent_text}; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}
QPlainTextEdit {{ font-family: "{mono}"; font-size: 9pt; }}

QLineEdit#Readout {{
    font-family: "{mono}"; font-size: 21pt; background: transparent; border: 1px solid transparent;
    border-radius: 2px; padding: 0 4px;
}}
QLineEdit#Readout:hover {{ border-color: {p.border}; }}
QLineEdit#Readout:focus {{ border-color: {p.accent}; background: {p.field}; }}
QLabel#ReadoutUnit {{ font-family: "{mono}"; font-size: 12pt; color: {p.text_muted}; }}

QCheckBox {{ spacing: 7px; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border-radius: 2px; border: 1px solid {p.border_strong}; background: {p.field}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({_check_icon(p)}); }}
QRadioButton {{ spacing: 7px; }}

QTabBar::tab {{ background: {p.surface}; border: 1px solid {p.border}; border-bottom: none; padding: 5px 14px;
    color: {p.text_muted}; margin-right: -1px; }}
QTabBar::tab:selected {{ background: {p.bg}; color: {p.text}; border-top: 2px solid {p.accent}; }}
QTabBar::tab:hover:!selected {{ color: {p.text}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {p.border}; top: -1px; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 1px; }}
QScrollBar::handle:vertical {{ background: {p.border_strong}; border-radius: 1px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 1px; }}
QScrollBar::handle:horizontal {{ background: {p.border_strong}; border-radius: 1px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ width: 0; height: 0; background: none; }}

QTableWidget {{ background: {p.field}; border: 1px solid {p.border}; gridline-color: {p.border}; }}
QTableWidget::item {{ padding: 1px 6px; }}
QTableWidget::item:selected {{ background: {p.border}; color: {p.text}; }}
QHeaderView::section {{ background: {p.surface_2}; border: none; border-right: 1px solid {p.border};
    border-bottom: 1px solid {p.border}; color: {p.text_muted}; padding: 3px 6px; }}

QProgressBar {{ background: {p.field}; border: 1px solid {p.border}; border-radius: 0; max-height: 6px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {p.accent}; }}

QMenuBar {{ background: {p.surface}; border-bottom: 1px solid {p.border}; }}
QMenuBar::item {{ padding: 5px 10px; background: transparent; }}
QMenuBar::item:selected {{ background: {p.surface_2}; }}
QMenu {{ background: {p.surface_2}; border: 1px solid {p.border_strong}; padding: 3px 0; }}
QMenu::item {{ padding: 5px 26px 5px 14px; }}
QMenu::item:selected {{ background: {p.accent}; color: {p.accent_text}; }}
QMenu::separator {{ height: 1px; background: {p.border}; margin: 3px 0; }}
QToolTip {{ background: {p.surface_2}; color: {p.text}; border: 1px solid {p.border_strong}; padding: 5px; }}
QStatusBar {{ background: {p.surface}; border-top: 1px solid {p.border}; color: {p.text_muted}; }}
QStatusBar QLabel {{ color: {p.text_muted}; }}
QSplitter::handle {{ background: {p.border}; }}
QPlainTextEdit#Log {{ font-size: 8.5pt; background: {p.bg}; border: none; }}
QGroupBox {{ border: none; margin: 0; padding: 0; }}
QFrame#Card {{ background: {p.surface_2}; border: 1px solid {p.border}; border-radius: 2px; }}
QFrame#NavCard {{ background: transparent; border: none; border-left: 3px solid transparent; }}
QFrame#NavCard:hover {{ background: {p.surface_2}; }}
QFrame#NavCard[selected="true"] {{ background: {p.bg}; border-left-color: {p.accent}; }}
QFrame#Chip {{ background: transparent; border: none; }}
QFrame#Banner {{ background: {p.danger_soft}; border: 1px solid {p.danger}; border-radius: 2px; }}
QFrame#Banner {{ border: 1px solid {p.warning}; border-radius: 2px; background: {p.surface_2}; }}
QFrame#Verdict {{ border: 1px solid {p.border_strong}; border-radius: 2px; background: {p.surface_2}; }}
QFrame#Verdict[state="pass"] {{ border-color: {p.success}; }}
QFrame#Verdict[state="fail"] {{ border-color: {p.danger}; }}
"""


def apply(app: QApplication, name: str | None = None) -> Palette:
    """Apply the dark or light theme to the whole application (and remember the choice)."""
    global _current
    settings = QSettings()
    name = name or settings.value("theme", "dark")
    _current = LIGHT if name == "light" else DARK
    settings.setValue("theme", _current.name)
    p = _current
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in ((QPalette.Window, p.bg), (QPalette.WindowText, p.text), (QPalette.Base, p.field),
                        (QPalette.AlternateBase, p.surface_2), (QPalette.Text, p.text), (QPalette.Button, p.surface_2),
                        (QPalette.ButtonText, p.text), (QPalette.Highlight, p.accent),
                        (QPalette.HighlightedText, p.accent_text), (QPalette.ToolTipBase, p.surface_2),
                        (QPalette.ToolTipText, p.text), (QPalette.PlaceholderText, p.text_faint)):
        pal.setColor(role, QColor(color))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(p.text_faint))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(p.text_faint))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(p))
    pg.setConfigOptions(antialias=True, background=p.plot_bg, foreground=p.text_muted)
    return p


def style_plot(plot: pg.PlotWidget, *, x_label: str = "", x_units: str = "", y_label: str = "",
               y_units: str = "") -> None:
    """Consistent plot look: flat background, faint grid, muted axes, mono tick labels."""
    p = current()
    plot.setBackground(p.plot_bg)
    item = plot.getPlotItem()
    item.showGrid(x=True, y=True, alpha=1.0)
    tick_font = mono_font(8)
    for name in ("left", "bottom"):
        ax = item.getAxis(name)
        ax.setPen(pg.mkPen(p.border_strong))
        ax.setTextPen(pg.mkPen(p.text_faint))
        ax.setTickFont(tick_font)
        ax.setStyle(tickLength=0, tickTextOffset=5)
        ax.setGrid(70)
    if x_label:
        item.setLabel("bottom", x_label, units=x_units, **{"color": p.text_faint, "font-size": "8pt"})
    if y_label:
        item.setLabel("left", y_label, units=y_units, **{"color": p.text_faint, "font-size": "8pt"})
    plot.setMenuEnabled(False)
    plot.hideButtons()
    vb = item.getViewBox()
    vb.setBorder(pg.mkPen(p.border_strong))


def graticule(plot: pg.PlotWidget, x0: float, x1: float, y0: float, y1: float, divisions: int = 10,
              y_labels: bool = True) -> None:
    """Instrument-style 10 x 10 graticule: grid lines at every division, few labels."""
    item = plot.getPlotItem()
    xs = [x0 + (x1 - x0) * k / divisions for k in range(divisions + 1)]
    ys = [y0 + (y1 - y0) * k / divisions for k in range(divisions + 1)]
    item.getAxis("bottom").setTicks([[(x, "") for x in xs], []])
    if y_labels:
        item.getAxis("left").setTicks([[(y, f"{y:.0f}" if abs(y) >= 10 or y == round(y) else f"{y:.1f}") for y in ys], []])
    else:
        item.getAxis("left").setTicks([[(y, "") for y in ys], []])
