# PyInstaller spec for the Windows release (one-folder build).
# Build with packaging\build_windows.ps1, or:  pyinstaller packaging\rfbench.spec --noconfirm
# -*- mode: python ; coding: utf-8 -*-

import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent  # noqa: F821 - provided by PyInstaller
SDK = ROOT / "sdk"
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "src/rfbench/__init__.py").read_text()).group(1)

# Vendor libraries found in <repo>/sdk are copied to <dist>/RFBench/sdk.
binaries = [(str(p), "sdk") for pattern in ("*.dll", "*.so", "*.so.*", "*.dylib") for p in SDK.glob(pattern)]

# pyqtgraph loads some modules dynamically; skip its examples / OpenGL / Jupyter parts.
_skip = ("pyqtgraph.examples", "pyqtgraph.opengl", "pyqtgraph.jupyter", "pyqtgraph.canvas")
hidden = collect_submodules("pyqtgraph", filter=lambda name: not name.startswith(_skip))
hidden += collect_submodules("vaunix")  # imported lazily by the Vaunix driver
hidden += ["qasync", "matplotlib.backends.backend_agg"]

# Qt modules the app does not use (keeps the download small).
excludes = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuick3D",
    "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "tkinter", "PyQt5", "PyQt6", "IPython", "pytest", "pyqtgraph.examples", "pyqtgraph.opengl",
    "pkg_resources", "setuptools",  # unused; their runtime hook breaks with new setuptools
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=[(str(SDK / "README.md"), "sdk")],
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RFBench",
    console=False,
    icon=None,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="RFBench")  # noqa: F821

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="RFBench.app",
        bundle_identifier="app.rfbench",
        info_plist={"NSHighResolutionCapable": True, "CFBundleShortVersionString": VERSION},
    )
