"""Headless GUI run with simulated instruments (skipped if Qt cannot start)."""

import asyncio
import os

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")
qasync = pytest.importorskip("qasync")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication
    QCoreApplication.setOrganizationName("RFBenchTests")
    QCoreApplication.setApplicationName("RFBenchTests")
    try:
        app = QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Qt unavailable: {exc}")
    app.setQuitOnLastWindowClosed(False)  # closing the test window must not stop the loop
    return app


def run_in_qt(app, coro_factory, timeout=60):
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    result = {}

    async def wrapper():
        try:
            result["value"] = await asyncio.wait_for(coro_factory(), timeout)
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            loop.call_soon(loop.stop)

    asyncio.ensure_future(wrapper())
    with loop:
        loop.run_forever()
    asyncio.set_event_loop(None)
    if "error" in result:
        raise result["error"]
    return result.get("value")


def test_full_workflow(qapp, tmp_path):
    from rfbench.gui.main_window import MainWindow

    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        _, sa = await win.connect_instrument("sim-analyzer:SA1")
        sg_ctl, sg = await win.connect_instrument("sim-generator:SG1")
        sg.ed_freq.setValue(433.92e6, emit=True)
        sg.btn_rf.setChecked(True)
        await asyncio.sleep(0.3)
        assert sg_ctl.driver.state.rf_on
        sa._set_freq(center=433.92e6, span=5e6)
        await asyncio.sleep(0.5)
        sa.start()
        await asyncio.sleep(0.8)
        sa.peak_search()
        (f, level), = sa.marker_values()
        assert f == pytest.approx(433.92e6, abs=5e3) and level == pytest.approx(-30, abs=1.0)
        sg.cb_kind.setCurrentIndex(sg.cb_kind.findData("fsk"))
        sg._on_load()
        await asyncio.sleep(0.8)
        assert sg_ctl.driver.state.mode == "iq"
        assert sa.export_csv(str(tmp_path / "t.csv")).exists()
        assert sa.export_image(str(tmp_path / "t.jpg")).exists()
        session = win.current_session()
        sa.stop()
        win.rf_off_all()
        await asyncio.sleep(0.3)
        assert not sg_ctl.driver.state.rf_on
        await win.disconnect_all()
        await win.load_session(session)
        assert len(win.analyzers) == 1 and len(win.generators) == 1
        ctl, _ = next(iter(win.generators.values()))
        assert ctl.driver.state.rf_on is False and ctl.driver.state.mode == "iq"
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_generator_sweep_panel(qapp, tmp_path):
    from rfbench.gui.main_window import MainWindow

    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        sa_ctl, sa = await win.connect_instrument("sim-analyzer:SA1")
        sg_ctl, sg = await win.connect_instrument("sim-generator:SG1")
        panel = sg.sweep
        sg.tabs.setCurrentIndex(1)

        # 1) List sweep at 30 ms per step, repeated twice; RF is switched on by Start.
        panel.cb_mode.setCurrentIndex(panel.cb_mode.findData("list"))
        panel.ed_list.setPlainText("915M\n920M, -25\n925M, -20, 60ms")
        panel.sp_dwell.setValue(30)
        panel.sp_repeat.setValue(2)
        panel.start()
        await asyncio.sleep(0.05)
        assert panel.is_running and not sg.ed_freq.isEnabled()
        for _ in range(100):
            if not panel.is_running:
                break
            await asyncio.sleep(0.05)
        assert panel.result.completed and len(panel.result.records) == 6
        assert sg_ctl.driver.state.rf_on and sg.ed_freq.isEnabled()
        assert sg_ctl.driver.state.frequency_hz == pytest.approx(925e6)

        # 2) Frequency sweep measured by the analyzer.
        panel.cb_mode.setCurrentIndex(panel.cb_mode.findData("frequency"))
        panel.ed_start.setValue(100e6, emit=True)
        panel.ed_stop.setValue(500e6, emit=True)
        panel.sp_points.setValue(5)
        panel.sp_f_level.setValue(-30)
        panel.sp_repeat.setValue(1)
        panel.sp_dwell.setValue(10)
        panel._refresh_analyzers()
        panel.chk_measure.setChecked(True)
        panel.start()
        for _ in range(200):
            if not panel.is_running:
                break
            await asyncio.sleep(0.05)
        recs = panel.result.records
        assert [round(r.frequency_hz / 1e6) for r in recs] == [100, 200, 300, 400, 500]
        assert all(abs(r.measured_dbm + 30) < 1 for r in recs)
        assert panel.export_to(tmp_path / "sweep.csv").exists()
        assert sa.last_trace is not None  # analyzer tab showed the step traces

        # 3) Continuous sweep: F12 (RF off all) stops it.
        panel.chk_measure.setChecked(False)
        panel.sp_repeat.setValue(0)
        panel.start()
        await asyncio.sleep(0.2)
        assert panel.is_running
        shot = win.grab().toImage()  # save while Qt is running (pixmaps are invalid afterwards)
        shot.save(str(tmp_path / "sweep_window.png"))
        if os.environ.get("RFBENCH_SCREENSHOT_DIR"):
            shot.save(os.path.join(os.environ["RFBENCH_SCREENSHOT_DIR"], "sweep_window.png"))
        win.rf_off_all()
        for _ in range(40):
            if not panel.is_running:
                break
            await asyncio.sleep(0.05)
        assert not panel.is_running and panel.result.stopped
        await asyncio.sleep(0.2)
        assert not sg_ctl.driver.state.rf_on

        # 4) Sweep settings survive a session save/load.
        session = win.current_session()
        assert session.generators[0].sweep["mode"] == "frequency"
        await win.disconnect_all()
        await win.load_session(session)
        _, view = next(iter(win.generators.values()))
        assert view.sweep.cb_mode.currentData() == "frequency" and not view.sweep.is_running
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_pulse_tab_recording_and_sequence(qapp, tmp_path):
    from rfbench.core import iqfile
    from rfbench.gui.main_window import MainWindow
    from rfbench.gui.sequence_view import save_pdf

    async def scenario():
        win = MainWindow()
        win.show()
        _, sa = await win.connect_instrument("sim-analyzer:SA7")
        blx_ctl, _ = await win.connect_instrument("sim-blx:BLX7")
        sg_ctl, sg = await win.connect_instrument("sim-generator:SG7")
        await blx_ctl.set_frequency(1e9)
        await blx_ctl.set_level(-20)
        await blx_ctl.set_pulse(10e-6, 100e-6, True)
        await blx_ctl.set_rf(True)
        # Spectrum extras: waterfall, limit line, harmonics, delta markers.
        win.select(str(sa.ctl.address))
        sa.chk_waterfall.setChecked(True)
        sa._set_freq(center=1e9, span=2e6)
        await asyncio.sleep(0.4)
        sa.single()
        await asyncio.sleep(0.6)
        sa.cb_limit.setCurrentIndex(1)
        sa.ed_limit.setPlainText("-30")
        assert sa.lbl_limit.text().startswith("PASS")
        sa.ed_limit.setPlainText("-60")
        assert sa.lbl_limit.text().startswith("FAIL")
        sa.cb_measure.setCurrentIndex(2)
        assert "H1" in sa.lbl_chpow.text()
        # Time / pulse tab.
        sa.tabs.setCurrentIndex(1)
        tv = sa.time_view
        tv.follow_generator()
        tv.capture_once()
        for _ in range(50):
            await asyncio.sleep(0.1)
            if tv.report is not None:
                break
        assert tv.report.duty_cycle == pytest.approx(0.1, rel=0.05)
        assert tv.compare["duty"].text() == "10.00 %"
        meta = iqfile.save_sigmf(tv.capture, tmp_path / "cap")
        # Replay the recording on the vector generator.
        sg.cb_kind.setCurrentIndex(sg.cb_kind.findData("file"))
        sg.ed_file.setText(str(meta))
        sg._set_file(str(meta))
        sg._on_load()
        await asyncio.sleep(1.0)
        assert sg_ctl.driver.state.mode == "iq" and sg_ctl.driver.state.waveform_name == "cap.sigmf-meta"
        assert win.current_session().generators  # a file waveform is saved in sessions
        # Test sequence page.
        win.select("__sequence__")
        sv = win.sequence_view
        sv.refresh_instruments()
        sv.cb_sg.setCurrentIndex(sv.cb_sg.findText(blx_ctl.title))
        sv.run()
        for _ in range(200):
            await asyncio.sleep(0.1)
            if sv.result is not None:
                break
        assert sv.result.verdict == "PASS", [(r.name, r.value_text(), r.detail) for r in sv.result.checks]
        assert not blx_ctl.driver.state.rf_on
        assert save_pdf(sv.result, tmp_path / "r.pdf").stat().st_size > 5000
        win.close()

    run_in_qt(qapp, scenario, timeout=90)


def test_corrections_and_session_state(qapp, tmp_path):
    from rfbench.core.corrections import CorrectionTable, Corrections
    from rfbench.core.session import Session
    from rfbench.gui.main_window import MainWindow

    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        sa_ctl, sa = await win.connect_instrument("sim-analyzer:SA9")
        sg_ctl, sg = await win.connect_instrument("sim-generator:SG9")
        sg.ed_freq.setValue(915e6, emit=True)
        await asyncio.sleep(0.2)
        # Generator: 10 dB pad to the DUT. The level box stays the DUT level.
        sg.corr_box.set_corrections(Corrections(10.0))
        await asyncio.sleep(0.3)
        assert sg_ctl.driver.state.level_dbm == pytest.approx(sg.sp_level.value() + 10)
        assert "corr +10.00 dB" in sg.lbl_actual.text()
        # Analyzer: a loss table; the screen's top follows the correction at the centre.
        sa._set_freq(center=915e6, span=5e6)
        await asyncio.sleep(0.4)
        sa.corr_box.set_corrections(Corrections(0.0, [CorrectionTable("cable", [(900e6, 2.0), (930e6, 4.0)])]))
        assert sa.display_ref() == pytest.approx(sa.sp_ref.value() + 3.0)
        assert "corr +3.00 dB" in sa.annot["ref"].text()
        # View state and pulse are saved.
        sa.sp_range.setValue(60)
        sa.cb_limit.setCurrentIndex(sa.cb_limit.findData("upper"))
        sa.ed_limit.setPlainText("-25")
        sa.markers[1] = 915.5e6
        sg.ed_on.setValue(2e-6)
        sg.ed_period.setValue(20e-6)
        sg.chk_pulse.setChecked(True)
        await asyncio.sleep(0.5)
        path = win.current_session().save(tmp_path / "bench.json")
        await win.disconnect_all()
        await win.load_session(Session.load(path))
        (sa_ctl, sa), = win.analyzers.values()
        (sg_ctl, sg), = win.generators.values()
        assert sa_ctl.corrections.at(915e6) == pytest.approx(3.0)
        assert sa.sp_range.value() == 60 and sa.cb_limit.currentData() == "upper"
        assert sa.markers[1] == pytest.approx(915.5e6)
        assert sg_ctl.corrections.at(915e6) == pytest.approx(10.0)
        st = sg_ctl.driver.state
        assert st.pulse_enabled and st.pulse_on_s == pytest.approx(2e-6, rel=0.01)
        assert st.level_dbm == pytest.approx(sg.sp_level.value() + 10)
        assert not st.rf_on
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_iq_viewer_sigmf(qapp, tmp_path):
    import numpy as np

    from rfbench.core import iqfile
    from rfbench.instruments.base import IQCapture
    from rfbench.gui.main_window import MainWindow

    fs, n = 10e6, 200_000
    t = np.arange(n) / fs
    gate = ((t + 13e-6) % 100e-6) < 10e-6
    cap = IQCapture((0.1 * gate).astype(np.complex64) + 1e-6, fs, 2.4e9, bandwidth_hz=8e6, source="sim")
    meta = iqfile.save_sigmf(cap, tmp_path / "in")
    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        win.select("__iqview__")
        v = win.iq_viewer
        await v.open(meta)
        assert v.image.image.shape[0] == 1024 and "dBm" in v.info["units"].text()
        await v._annotate_pulses()
        assert v.table.rowCount() == 200  # 20 ms at a 100 us period
        v.region.setRegion((0.0, 5e-3))
        v.ed_label.setText("first half")
        v.add_annotation()
        assert v.table.rowCount() == 201
        v.ed_author.setText("bench")
        out = v.save(tmp_path / "out.sigmf")
        back = iqfile.load(out)
        assert len(back.annotations) == 201 and back.meta["core:author"] == "bench"
        assert {a.get("core:label") for a in back.annotations} >= {"first half", "pulse 1"}
        part = iqfile.load(v.save_selection(tmp_path / "part"))
        assert len(part.iq) == 50_000
        assert all(a["core:sample_start"] + a["core:sample_count"] <= 50_000 for a in part.annotations)
        # From an analyzer's Time / pulse tab, with its pulse report as annotations.
        _, sa = await win.connect_instrument("sim-analyzer:SA5")
        sa.time_view.show_capture(cap)
        for _ in range(50):
            await asyncio.sleep(0.05)
            if sa.time_view.report is not None:
                break
        v.from_analyzer()
        await asyncio.sleep(0.5)
        assert v.rec.annotations and v.lbl_title.text().startswith("Capture from")
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_bench_editor_production_history_and_mixer(qapp, tmp_path):
    import json

    from PySide6.QtWidgets import QMessageBox

    from rfbench.core.session import Session
    from rfbench.gui.main_window import MainWindow

    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        sa_ctl, _ = await win.connect_instrument("sim-analyzer:SA8")
        sg_ctl, _ = await win.connect_instrument("sim-generator:SG8")
        blx_ctl, _ = await win.connect_instrument("sim-blx:BLX8")
        win.select("__sequence__")
        sv = win.sequence_view
        sv.set_results_dir(tmp_path / "results")
        # Build a sequence with the form editor; the JSON follows.
        sv.new_sequence()
        ed = sv.steps
        ed.list.setCurrentRow(0)
        ed.add_step("generator")
        ed._set(1, "generator.frequency", "915M")
        ed._set(1, "generator.level", "-20")
        ed.add_step("wait")
        ed.add_step("measure")
        for path, value in (("center", "915M"), ("span", "1M"), ("min", "-21"), ("max", "-19")):
            ed._set(3, path, value)
        ed._set(3, "name", "Output level")
        seq = json.loads(sv.editor.toPlainText())
        assert [list(s)[0] for s in seq["steps"]] == ["prompt", "generator", "wait", "measure", "rf"]
        assert seq["steps"][1]["generator"]["level"] == -20 and seq["steps"][3]["name"] == "Output level"
        assert "OK" in sv.lbl_check.text()
        # JSON edits flow back into the step list.
        seq["steps"][2]["wait"] = "50ms"
        sv.editor.setPlainText(json.dumps(seq))
        assert ed.list.item(2).text().strip().endswith("Wait 50ms")
        sv.refresh_instruments()
        sv.cb_sg.setCurrentIndex(sv.cb_sg.findText(sg_ctl.title))
        # Production mode: serial in, prompt answered, PASS out, saved.
        sv.ed_model.setText("LNA-1")
        sv.btn_prod.setChecked(True)
        assert sv.production
        sv.run()  # no serial yet: refused
        assert sv.runner is None
        for serial in ("SN001", "SN002"):
            sv.ed_p_serial.setText(serial)
            sv.run()
            for _ in range(100):
                await asyncio.sleep(0.05)
                if sv._prompt_box is not None:  # the operator presses Continue
                    sv._prompt_box.done(QMessageBox.Ok)
                if sv.runner is None and sv.result is not None and sv.result.dut.get("serial") == serial:
                    break
            assert sv.result.verdict == "PASS", [(r.name, r.value_text()) for r in sv.result.results]
        assert sv.lbl_p_verdict.text() == "PASS" and "2 passed" in sv.lbl_p_counts.text()
        assert sv.ed_p_serial.text() == ""
        sv.btn_prod.setChecked(False)
        sv.res_tabs.setCurrentIndex(1)
        assert sv.history.rowCount() == 2 and sv.history.item(0, 1).text() == "SN002"
        assert "yield 100.0 %" in sv.lbl_stats.text()
        # Mixer page: VSG as IF, BLX as LO.
        win.select("__mixer__")
        mv = win.mixer_view
        mv.refresh_instruments()
        assert mv.cb_if.currentData() is sg_ctl and mv.cb_lo.currentData() is blx_ctl
        mv.ed_rf.setValue(12e9)
        mv._changed()
        mv.sp_level.setValue(-25)
        await asyncio.sleep(0.6)
        assert blx_ctl.driver.state.frequency_hz == pytest.approx(11e9)
        assert sg_ctl.driver.state.frequency_hz == pytest.approx(1e9)
        assert "11 GHz" in mv.out["lo"].text()
        mv.btn_rf.setChecked(True)
        await asyncio.sleep(0.4)
        assert blx_ctl.driver.state.rf_on and sg_ctl.driver.state.rf_on
        mv.btn_rf.setChecked(False)
        await asyncio.sleep(0.3)
        sv.refresh_instruments()
        assert sv.cb_sg.findText(mv.up.title) > 0  # sequences can drive the mixer
        state = win.current_session().to_dict()
        assert state["mixer"]["config"]["if_hz"] == 1e9
        mv.cb_side.setCurrentIndex(1)
        await win.load_session(Session.from_dict(state))
        assert mv.cb_side.currentData() == "upper" and mv.up is not None
        win.close()

    run_in_qt(qapp, scenario, timeout=90)
    assert errors == []


def test_vna_page_scpi_console_and_scpi_generator(qapp, tmp_path):
    from scpi_fake import FakeScpi

    from rfbench.gui.main_window import MainWindow

    errors = []
    fake_sg = FakeScpi("Keysight Technologies,N5183B,MY1,B.01")
    fake_vna = FakeScpi("Harogic,VNB-60,335B37863435,1.6.5", kind="vna")

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        sa_ctl, sa = await win.connect_instrument("sim-analyzer:SA6")
        vctl, vv = await win.connect_instrument("sim-vna")
        assert "sim-vna" in win.vnas
        vv.ed_start.setValue(800e6, emit=True)
        vv.ed_stop.setValue(1.2e9, emit=True)
        await asyncio.sleep(0.4)
        vv.single()
        for _ in range(60):
            await asyncio.sleep(0.05)
            if vv.data is not None:
                break
        assert vv.data is not None and vv.data.freqs_hz[0] == pytest.approx(800e6)
        vv.marker_search("max")
        assert "S21" in vv.lbl_marker.text()
        vv.marker_search("bw3")
        assert "BW" in vv.lbl_marker.text()
        assert vv.save_touchstone(str(tmp_path / "f.s2p")).exists()
        targets = win._loss_targets()
        title, corr, refresh = next(t for t in targets if t[0].startswith("Analyzer"))
        vv.send_loss(corr, refresh, title)
        assert sa_ctl.corrections.active and sa_ctl.corrections.tables[-1].name == "VNA S21"
        assert sa.corr_box.list.count() == 1
        vv.cb_format.setCurrentIndex(vv.cb_format.findData("delay"))
        # SCPI VNA (HAROGIC dialect) and SCPI generator over TCP.
        hctl, _ = await win.connect_instrument(f"vna@{fake_vna.target}")
        assert hctl.info.extra["dialect"] == "harogic"
        sg_ctl, sg = await win.connect_instrument(f"scpi-sg@{fake_sg.target}")
        sg.ed_freq.setValue(3e9, emit=True)
        await asyncio.sleep(0.3)
        assert fake_sg.state["FREQ"] == 3e9
        # SCPI console.
        win.select("__scpi__")
        con = win.scpi_console
        await con.connect(fake_sg.target)
        assert await con._send("FREQ?") == "3000000000"
        await con._send("POW -7")
        assert await con._send("POW?") == "-7"  # a query after a write: the write has been processed
        assert "connected: Keysight" in con.log_view.toPlainText()
        con.disconnect()
        state = win.current_session().to_dict()
        assert any(v["address"] == "sim-vna" for v in state["vnas"])
        await win.disconnect_all()
        assert not win.vnas
        win.close()

    try:
        run_in_qt(qapp, scenario, timeout=90)
    finally:
        fake_sg.close()
        fake_vna.close()
    assert errors == []


def _width_report(pages: dict) -> str:
    """Which widgets make each page wide (for a failing size check on another platform)."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget
    lines = []
    for name, page in pages.items():
        lines.append(f"{name}: minimum width {page.minimumSizeHint().width()}")
        rows = []
        for w in page.findChildren(QWidget):
            mw = w.minimumSizeHint().width()
            if mw >= 250:
                text = w.text()[:40] if hasattr(w, "text") and callable(w.text) else ""
                depth, p = 0, w.parentWidget()
                while p is not None and p is not page:
                    depth, p = depth + 1, p.parentWidget()
                rows.append((mw, depth, type(w).__name__, w.objectName(), text))
        for mw, depth, cls, obj, text in sorted(rows, reverse=True)[:12]:
            lines.append(f"    {mw:5d}  depth {depth:2d}  {cls} {obj} {ascii(text)}")
    return "\n".join(lines)


def test_ux_polish(qapp, tmp_path):
    """Small screens, plot zoom, empty-plot notes, the mixer banner and shortening labels."""
    from PySide6.QtCore import QPointF
    from rfbench.gui import theme
    from rfbench.gui.components import ElidedLabel
    from rfbench.gui.main_window import MainWindow

    # Sizes as users get them: the app applies its theme (Fusion style + stylesheet) at start.
    # Without it, Windows uses its native style, whose controls are much wider.
    theme.apply(qapp, "dark")

    errors = []

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        _, sa = await win.connect_instrument("sim-analyzer:SA1")
        sg_ctl, sg = await win.connect_instrument("sim-generator:SG1")
        lo_ctl, lo = await win.connect_instrument("sim-blx:LO1")
        _, vna = await win.connect_instrument("sim-vna:V1")

        # 1) Every page fits a 1280 x 720 screen (the window minimum is the widest page's).
        pages = {"sequence": win.sequence_view, "pulsecalc": win.pulse_calc_view, "mixer": win.mixer_view,
                 "iq": win.iq_viewer, "scpi": win.scpi_console}
        pages.update({f"instrument {k}": v for k, (_, v) in {**win.analyzers, **win.generators, **win.vnas}.items()})
        for key in ("__sequence__", "__pulsecalc__", "__mixer__", "__iqview__", "__scpi__"):
            win.select(key)
            await asyncio.sleep(0.05)
        size = win.minimumSizeHint()
        # Sizes are in logical pixels at the screen's logical DPI. A headless CI display may report
        # more than the usual 96 (text then measures wider), so compare at 96 DPI.
        from PySide6.QtGui import QFontInfo, QFontMetrics
        dpi = qapp.primaryScreen().logicalDotsPerInch() if qapp.primaryScreen() else 96.0
        scale = max(1.0, dpi / 96.0)
        font = QFontInfo(win.font())
        env = (f"logical DPI {dpi:g}, font {font.family()!r} {font.pointSizeF():g} pt / {font.pixelSize()} px, "
               f"'Run on the instrument' = {QFontMetrics(win.font()).horizontalAdvance('Run on the instrument')} px")
        print(f"\n[ux] window minimum {size.width()} x {size.height()} ({env})")
        if font.family() and font.pixelSize() > 0:  # without a real font, sizes mean nothing
            assert size.width() <= 1240 * scale and size.height() <= 700 * scale, \
                f"window minimum {size} ({env})\n" + _width_report(pages)
        else:
            print("[ux] size check skipped: no real font on this headless display")

        # 2) Zoom on the analyzer plot retunes; double-click (zoom_back) returns.
        win.select(next(iter(win.analyzers)))
        sa._set_freq(center=1e9, span=20e6)
        await asyncio.sleep(0.4)
        vb = sa.plot.getViewBox()
        vb.setXRange(995e6, 1.005e9, padding=0)
        vb.sigRangeChangedManually.emit(vb.state["mouseEnabled"])  # what a drag-zoom emits
        await asyncio.sleep(0.6)
        assert (sa.ed_start.value(), sa.ed_stop.value()) == pytest.approx((995e6, 1.005e9))
        vb.scaleBy(x=2, center=QPointF(1e9, -50))  # wheel out
        vb.sigRangeChangedManually.emit(vb.state["mouseEnabled"])
        await asyncio.sleep(0.6)
        assert sa.ed_span.value() == pytest.approx(20e6)
        sa.zoom_back()
        await asyncio.sleep(0.2)
        assert sa.ed_span.value() == pytest.approx(10e6)
        sa.zoom_back()
        await asyncio.sleep(0.2)
        assert sa.ed_span.value() == pytest.approx(20e6)

        # 3) Empty plots show a note until there is data.
        win.select(next(iter(win.vnas)))
        await asyncio.sleep(0.05)
        assert vna.empty.isVisible()
        vna.single()
        for _ in range(40):
            if vna.data is not None:
                break
            await asyncio.sleep(0.05)
        assert vna.data is not None and not vna.empty.isVisible()
        assert sorted(item[1].text for item in vna.legend.items) == ["S11", "S21"]  # only what is measured
        win.select("__iqview__")
        await asyncio.sleep(0.05)
        assert all(m.isVisible() for m in win.iq_viewer.empty_msgs)

        # 4) The mixer marks the generators it drives.
        mv = win.mixer_view
        win.select("__mixer__")
        await asyncio.sleep(0.05)
        mv.cb_if.setCurrentIndex(mv.cb_if.findText(sg_ctl.title))
        mv.cb_lo.setCurrentIndex(mv.cb_lo.findText(lo_ctl.title))
        await asyncio.sleep(0.05)
        assert mv.up is not None
        assert sg._banner_wrap.isVisibleTo(sg) and "IF" in sg._banner_text.text()
        assert lo._banner_wrap.isVisibleTo(lo) and "LO" in lo._banner_text.text()
        mv.cb_lo.setCurrentIndex(mv.cb_lo.findText("None") if mv.cb_lo.findText("None") >= 0 else 0)
        await asyncio.sleep(0.05)
        if mv.up is None:
            assert not sg._banner_wrap.isVisibleTo(sg)

        win.rf_off_all()
        await asyncio.sleep(0.2)
        await win.disconnect_all()
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []

    lbl = ElidedLabel("a fairly long instrument name #123456789")
    lbl.resize(80, 20)
    lbl.show()
    assert lbl.text() == "a fairly long instrument name #123456789"  # the full text stays available
    assert lbl.toolTip() == lbl.text()
    from PySide6.QtWidgets import QLabel
    shown = QLabel.text(lbl)
    assert shown.endswith("…") and len(shown) < len(lbl.text())
    lbl.close()
