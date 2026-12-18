"""Application entry point: ``python -m rfbench`` or the ``rfbench`` launcher."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import logging.handlers
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from .. import APP_NAME, __version__


def _dark_palette(app: QApplication) -> None:
    app.setStyle("Fusion")
    p = QPalette()
    base, alt, text = QColor(30, 33, 38), QColor(40, 44, 52), QColor(220, 223, 228)
    p.setColor(QPalette.Window, alt)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, base)
    p.setColor(QPalette.AlternateBase, alt)
    p.setColor(QPalette.ToolTipBase, alt)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, alt)
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.Highlight, QColor(42, 122, 176))
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    p.setColor(QPalette.Link, QColor(79, 195, 247))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(120, 124, 130))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(120, 124, 130))
    app.setPalette(p)


def _setup_logging(debug: bool, log_dir: Path):
    from .widgets import QtLogHandler

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_dir / "rfbench.log", maxBytes=2_000_000, backupCount=3,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    gui_handler = QtLogHandler()
    gui_handler.setLevel(logging.INFO)
    root.addHandler(gui_handler)
    return gui_handler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="rfbench", description=f"{APP_NAME} {__version__}")
    p.add_argument("--sim", action="store_true", help="connect a simulated analyzer and generator on start")
    p.add_argument("--session", type=Path, help="load a session file on start")
    p.add_argument("--connect", action="append", default=[], metavar="ADDRESS",
                   help="connect an instrument on start, e.g. bb60, sm:12345, vsg60, sm@192.168.2.10")
    p.add_argument("--debug", action="store_true", help="verbose logging")
    p.add_argument("--self-test", type=Path, metavar="REPORT.json",
                   help="run a built-in check with simulated instruments, write a JSON report and exit "
                        "(exit code 0 = pass). Used to verify release builds.")
    return p.parse_args(argv)


async def self_test(window, report_path: Path) -> bool:
    """Exercise GUI, plotting, waveforms and export with simulated instruments."""
    import json
    import platform
    import tempfile
    import traceback

    from .. import sdk
    from ..core.measurements import find_peaks
    from ..core.waveforms import WaveformSpec

    checks: list[dict] = []

    async def check(name, coro_fn):
        try:
            detail = await coro_fn()
            checks.append({"name": name, "ok": True, "detail": detail})
        except Exception as exc:  # noqa: BLE001
            checks.append({"name": name, "ok": False, "detail": f"{exc}", "trace": traceback.format_exc()})

    state: dict = {}
    out = Path(tempfile.mkdtemp(prefix="rfbench-selftest-"))

    async def connect():
        state["sa"] = await window.connect_instrument("sim-analyzer:SA1")
        state["sg"] = await window.connect_instrument("sim-generator:SG1")
        return "simulated analyzer and generator connected"

    async def loopback():
        sa_ctl, sa_view = state["sa"]
        sg_ctl, _ = state["sg"]
        await sg_ctl.set_frequency(915e6)
        await sg_ctl.set_level(-30)
        await sg_ctl.set_rf(True)
        await sa_ctl.update(center_hz=915e6, span_hz=2e6, rbw_hz=10e3, ref_level_dbm=0)
        trace = await sa_ctl.sweep()
        sa_view._show(trace)  # noqa: SLF001 - draws through pyqtgraph
        peak = find_peaks(trace, 1)[0]
        if abs(peak.freq_hz - 915e6) > 5e3 or abs(peak.level_dbm + 30) > 1.5:
            raise AssertionError(f"peak {peak.freq_hz:.0f} Hz {peak.level_dbm:.2f} dBm, expected 915 MHz -30 dBm")
        return f"peak {peak.freq_hz / 1e6:.4f} MHz, {peak.level_dbm:.2f} dBm"

    async def modulation():
        sg_ctl, _ = state["sg"]
        wf = await sg_ctl.play(WaveformSpec("qam", 10e6, {"order": 64, "symbol_rate": 2e6}))
        return f"{wf.name}, PAPR {wf.papr_db:.2f} dB"

    async def pulse_capture():
        sa_ctl, sa_view = state["sa"]
        sg_ctl, _ = state["sg"]
        await sg_ctl.cw()
        await sg_ctl.set_pulse(10e-6, 100e-6, True)
        cap = await sa_ctl.capture_iq(915e6, 10e6, 50_000, ref_level_dbm=0)
        sa_view.time_view.show_capture(cap)  # draws through pyqtgraph
        rep = sa_view.time_view.report
        await sg_ctl.set_pulse(10e-6, 100e-6, False)
        if rep is None or rep.duty_cycle is None or abs(rep.duty_cycle - 0.1) > 0.01:
            raise AssertionError(f"duty cycle {rep and rep.duty_cycle}, expected 0.10")
        return f"{rep.count} pulses, duty {rep.duty_cycle * 100:.2f} %, width {rep.width_s * 1e6:.2f} us"

    async def exports():
        _, sa_view = state["sa"]
        files = [sa_view.export_csv(str(out / "t.csv")), sa_view.export_image(str(out / "t.png")),
                 sa_view.export_image(str(out / "t.jpg"))]
        sizes = {f.name: f.stat().st_size for f in files}
        if min(sizes.values()) < 500:
            raise AssertionError(f"export too small: {sizes}")
        return sizes

    async def rf_off():
        sg_ctl, _ = state["sg"]
        window.rf_off_all()
        for _ in range(50):
            if not sg_ctl.driver.state.rf_on:
                return "RF off"
            await asyncio.sleep(0.05)
        raise AssertionError("RF still on")

    for name, fn in (("connect", connect), ("loopback", loopback), ("pulse", pulse_capture),
                     ("modulation", modulation), ("export", exports), ("rf_off", rf_off)):
        await check(name, fn)
        if not checks[-1]["ok"] and name == "connect":
            break

    dll_dirs = [str(d) for d in sdk.search_dirs()]
    report = {
        "app": APP_NAME, "version": __version__, "python": sys.version.split()[0],
        "platform": platform.platform(), "frozen": bool(getattr(sys, "frozen", False)),
        "passed": all(c["ok"] for c in checks), "checks": checks, "dll_search_dirs": dll_dirs,
    }
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return report["passed"]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    QCoreApplication.setOrganizationName("RFBench")
    QCoreApplication.setApplicationName("RFBench")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationDisplayName(APP_NAME)
    from . import theme
    theme.apply(app)

    import qasync

    from . import tasks
    from .main_window import MainWindow, app_data_dir, excepthook

    handler = _setup_logging(args.debug, app_data_dir() / "logs")
    _enable_crash_traces(args.self_test and f"{args.self_test}.crash.txt" or app_data_dir() / "logs" / "crash.txt")
    sys.excepthook = excepthook
    log = logging.getLogger("rfbench")
    log.info("%s %s starting (Python %s)", APP_NAME, __version__, sys.version.split()[0])

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    window = MainWindow(handler)
    window.show()

    exit_code = {"value": 0}

    async def startup() -> None:
        if args.self_test:
            try:
                ok = await self_test(window, args.self_test)
            except Exception:  # noqa: BLE001
                log.exception("Self-test crashed")
                ok = False
            exit_code["value"] = 0 if ok else 1
            log.info("Self-test %s; report: %s", "PASSED" if ok else "FAILED", args.self_test)
            window.close()
            loop.call_later(0.2, loop.stop)
            return
        if args.sim:
            await window.connect_instrument("sim-analyzer:SA1")
            await window.connect_instrument("sim-generator:SG1")
            window._sim_count = {"sim-analyzer": 2, "sim-generator": 2}  # noqa: SLF001
        for address in args.connect:
            await window._connect_quietly(address)  # noqa: SLF001
        if args.session:
            from ..core.session import Session
            await window.load_session(Session.load(args.session))

    tasks.run(startup(), "Startup")
    with loop:
        loop.run_forever()  # returns when the last window closes
    code = exit_code["value"]
    if args.self_test:
        _arm_exit_watchdog(f"{args.self_test}.hang.txt", code)
    # Instruments are already closed (RF off) by MainWindow.closeEvent. Stop anything that could
    # still fire, and detach the handler that forwards log records to the GUI.
    for timer in (window.diag_timer, window.card_timer):
        timer.stop()
    logging.getLogger().removeHandler(handler)
    if sys.platform == "win32":
        # Windows: tearing Qt down (and even ExitProcess, which runs every DLL's detach code)
        # can block forever, leaving RFBench.exe running after its window closed. Nothing
        # remains to clean up, so end the process directly.
        _hard_exit(code)
    # Linux/macOS: delete the window tree from the top while Qt is fully alive, so Qt destroys
    # widgets and plot items parent-first. Left to PySide's shutdown, pyqtgraph items are
    # deleted in arbitrary order and their re-layouts can recurse until the stack overflows.
    import shiboken6
    shiboken6.delete(window)
    app.processEvents()
    app.shutdown()
    _hard_exit(code)  # skip interpreter teardown: leftover worker threads would block it
    return code


def _enable_crash_traces(path) -> None:
    """On a native crash (access violation etc.) write the Python stack of every thread.

    Goes to stderr when there is one; the windowed Windows EXE has none, so use *path*.
    """
    import faulthandler
    try:
        if sys.stderr is not None and sys.stderr.fileno() >= 0:
            faulthandler.enable(all_threads=True)
            return
    except (AttributeError, OSError, ValueError):
        pass
    global _CRASH_FILE  # noqa: PLW0603 - must stay open for the life of the process
    _CRASH_FILE = open(path, "w", encoding="utf-8")  # noqa: SIM115
    faulthandler.enable(file=_CRASH_FILE, all_threads=True)


_CRASH_FILE = None


def _hard_exit(code: int) -> None:
    """End the process now, after flushing logs and output."""
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream:
                stream.flush()
        except (OSError, ValueError):
            pass
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Declare the types: without them ctypes passes the 64-bit process handle as a 32-bit
        # int, TerminateProcess fails, and os._exit below runs Qt's DLL detach code, which crashes.
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), code)
    os._exit(code)


def _arm_exit_watchdog(path: str, code: int, seconds: float = 30.0) -> None:
    """Self-test only: if shutdown hangs, write every thread's stack to *path* and exit."""
    import faulthandler
    import threading

    def fire() -> None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"shutdown did not finish within {seconds:.0f} s\n")
            faulthandler.dump_traceback(file=f, all_threads=True)
        _hard_exit(code if code else 3)

    timer = threading.Timer(seconds, fire)
    timer.daemon = True
    timer.start()


if __name__ == "__main__":
    sys.exit(main())
