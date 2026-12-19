"""Edge cases across the GUI: bad input, operator aborts, missing instruments, unwritable folders."""

import asyncio
import json

import numpy as np
import pytest

from test_gui import qapp, run_in_qt  # noqa: F401 - shared Qt fixtures


def _window(errors):
    from rfbench.gui.main_window import MainWindow
    win = MainWindow()
    win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
    win.show()
    return win


async def _wait(cond, seconds=5.0):
    for _ in range(int(seconds / 0.05)):
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


def test_corrections_edges(qapp, tmp_path):
    from rfbench.core.corrections import Corrections
    from rfbench.gui.corrections_box import TableDialog
    errors = []

    async def scenario():
        win = _window(errors)
        sg_ctl, sg = await win.connect_instrument("sim-generator:SGR1")
        # A 40 dB pad asks for more than the generator can give: it clamps, nothing breaks.
        sg.corr_box.set_corrections(Corrections(40.0))
        await asyncio.sleep(0.3)
        cap = sg_ctl.capabilities.max_level_dbm
        assert sg_ctl.driver.state.level_dbm <= cap + 1e-9
        assert "corr +40.00 dB" in sg.lbl_actual.text()
        # The level box's limits follow the loss (DUT level).
        assert sg.sp_level.maximum == pytest.approx(cap - 40.0)
        # A bad table is refused in the dialog with a message, not an exception.
        dlg = TableDialog()
        dlg.ed_text.setPlainText("1G, 1\nnonsense")
        dlg._accept()
        assert dlg.table is None and "line 2" in dlg.lbl_err.text()
        bad = tmp_path / "bad.s2p"
        bad.write_text("# GHz S DB R 50\n1 2 3\n")
        from rfbench.core.corrections import CorrectionTable
        with pytest.raises(ValueError):
            CorrectionTable.load(bad)
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_sequence_edges(qapp, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    errors = []

    async def scenario():
        win = _window(errors)
        _, _ = await win.connect_instrument("sim-analyzer:SAR2")
        sg_ctl, _ = await win.connect_instrument("sim-generator:SGR2")
        win.select("__sequence__")
        sv = win.sequence_view
        sv.refresh_instruments()
        sv.cb_sg.setCurrentIndex(sv.cb_sg.findText(sg_ctl.title))
        # Broken JSON: Run reports it and nothing is left running.
        sv.editor.setPlainText('{"steps": [ {"wait": "1ms"} ')
        assert "JSON error" in sv.lbl_check.text()
        sv.run()
        assert sv.runner is None and sv.btn_run.isEnabled()
        assert errors and errors[-1][0] == "Test sequence"
        errors.clear()
        # Empty sequence: production mode refuses to start.
        sv.load_sequence({"name": "x", "steps": [{"wait": "1ms"}]})
        sv.steps.list.setCurrentRow(0)
        sv.steps.delete()
        assert "non-empty" in sv.lbl_check.text()
        sv.btn_prod.setChecked(True)
        assert not sv.production and not sv.btn_prod.isChecked()
        assert errors and errors[-1][0] == "Production mode"
        errors.clear()
        # Results folder that cannot be created (a file is in the way): the run still finishes.
        blocker = tmp_path / "blocked"
        blocker.write_text("not a folder")
        sv.set_results_dir(blocker)
        sv.load_sequence({"name": "Stop me", "steps": [
            {"generator": {"frequency": "1G", "level": -20, "rf": True}},
            {"prompt": "Press Abort"}, {"wait": "10ms"}]})
        sv.btn_prod.setChecked(True)
        sv.ed_p_serial.setText("U-STOP")
        sv.run()
        assert await _wait(lambda: sv._prompt_box is not None)
        sv._prompt_box.done(QMessageBox.Abort)  # operator aborts at the prompt
        assert await _wait(lambda: sv.runner is None)
        assert sv.result.verdict == "STOPPED" and not sg_ctl.driver.state.rf_on
        assert sv.btn_p_start.isEnabled() and not sv.ed_p_serial.isReadOnly()
        assert sv.last_saved is None  # could not save, reported instead of crashing
        assert "STOPPED" in sv.p_recent.item(0).text()
        # Stop pressed while a prompt is open also ends the run.
        sv.ed_p_serial.setText("U-STOP2")
        sv.run()
        assert await _wait(lambda: sv._prompt_box is not None)
        sv.stop()
        assert await _wait(lambda: sv.runner is None)
        assert sv.result.verdict == "STOPPED"
        sv.btn_prod.setChecked(False)
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []


def test_mixer_vna_iq_and_session_edges(qapp, tmp_path):
    from rfbench.core.session import Session
    errors = []

    async def scenario():
        win = _window(errors)
        sg_ctl, _ = await win.connect_instrument("sim-generator:SGR3")
        blx_ctl, _ = await win.connect_instrument("sim-blx:BLXR3")
        win.select("__mixer__")
        mv = win.mixer_view
        mv.refresh_instruments()
        assert mv.up is not None
        # Impossible plan: shown, not applied.
        mv.cb_tune.setCurrentIndex(mv.cb_tune.findData("if"))
        mv.ed_lo.setValue(10e9)
        mv.ed_rf.setValue(9e9)
        mv._changed()
        assert "not above" in mv.lbl_warn.text()
        # The LO generator goes away: the mixer lets go of it.
        await win._disconnect(next(k for k, (c, _) in win.generators.items() if c is blx_ctl))
        assert mv.up is None or mv.up.lo_gen is not blx_ctl
        # VNA: nothing ticked -> S11; reversed span is clamped; change points while running.
        vctl, vv = await win.connect_instrument("sim-vna")
        for cb in vv.chk_params.values():
            cb.setChecked(False)
        vv.ed_start.setValue(2e9, emit=True)
        vv.ed_stop.setValue(1e9, emit=True)
        await asyncio.sleep(0.4)
        assert vctl.settings.params == ("S11",) and vctl.settings.stop_hz >= vctl.settings.start_hz
        vv.btn_run.setChecked(True)
        await asyncio.sleep(0.4)
        vv.sp_points.setValue(51)
        await asyncio.sleep(0.6)
        vv.btn_run.setChecked(False)
        await asyncio.sleep(0.2)
        assert vctl.settings.points == 51 and vv.data is not None
        # IQ viewer: empty file and a raw file without a sample rate.
        empty = tmp_path / "empty.cf32"
        empty.write_bytes(b"")
        with pytest.raises(ValueError, match="no samples"):
            await win.iq_viewer.open(empty)
        raw = tmp_path / "x.cf32"
        (np.exp(2j * np.pi * 0.1 * np.arange(4096)) * 0.5).astype(np.complex64).tofile(raw)
        await win.iq_viewer.open(raw)
        assert win.iq_viewer.rec.sample_rate_hz == 1.0  # time shown in samples
        # A saved session whose VNA is no longer reachable still loads the rest.
        state = win.current_session().to_dict()
        state["vnas"].append({"address": "vna@127.0.0.1:1", "settings": {}})
        await win.disconnect_all()
        await win.load_session(Session.from_dict(json.loads(json.dumps(state))))
        assert win.generators and "sim-vna" in win.vnas
        win.close()

    run_in_qt(qapp, scenario, timeout=90)
    assert errors == []


def test_scpi_console_unreachable(qapp):
    errors = []

    async def scenario():
        win = _window(errors)
        con = win.scpi_console
        with pytest.raises(Exception):
            await con.connect("127.0.0.1:1")
        assert con.session is None and con.btn_connect.text() == "Connect"
        assert "could not connect" in con.log_view.toPlainText()
        win.close()

    run_in_qt(qapp, scenario)
    assert errors == []
