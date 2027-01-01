"""Simulated HAROGIC generator -> virtual RF bus -> simulated HAROGIC analyzer.

Runs when RFBENCH_HAROGIC_DIR points at a tests/harogic_sim build with both simulators.
Each test gets its own bus file, and the analyzer's built-in test tones are switched off,
so the analyzer sees only what the generator emits.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from rfbench.core import pulse, waveforms
from rfbench.instruments.base import AnalyzerSettings, Detector
from rfbench.instruments.harogic import HarogicAnalyzer
from rfbench.instruments.harogic_sg import HarogicGenerator
from rfbench.sdk import harogic as hsdk

SIM_DIR = os.environ.get(hsdk.HAROGIC_DIR_ENV, "")
HAVE_SIMS = bool(SIM_DIR) and all((Path(SIM_DIR) / p).exists()
                                  for p in ("htraapi/libhtraapi.so", "api/libh2api.so", "h2_api.py"))
pytestmark = [
    pytest.mark.skipif(not HAVE_SIMS, reason="set RFBENCH_HAROGIC_DIR to a tests/harogic_sim build with both SDKs"),
    pytest.mark.skipif(sys.platform == "win32", reason="the simulators are Linux libraries"),
]


@pytest.fixture
def bus(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("H2_SIM_", "HTRA_SIM_")):
            monkeypatch.delenv(k)
    path = tmp_path / "bus"
    monkeypatch.setenv("HAROGIC_SIM_BUS", str(path))
    monkeypatch.setenv("HTRA_SIM_TONES", "")  # only what the generator emits
    hsdk._reset_for_tests()
    yield path
    hsdk._reset_for_tests()


@pytest.fixture
def pair(bus):
    sa, sg = HarogicAnalyzer(), HarogicGenerator()
    sa.open()
    sg.open()
    yield sa, sg
    sg.close()
    sa.close()


def peak(trace):
    k = int(np.argmax(trace.max_dbm))
    return float(trace.freqs_hz[k]), float(trace.max_dbm[k])


def test_cw_reaches_the_analyzer(pair):
    sa, sg = pair
    sa.configure(AnalyzerSettings(center_hz=1.5e9, span_hz=10e6, rbw_hz=10e3))
    assert peak(sa.sweep())[1] < -100  # nothing yet: RF off
    sg.set_frequency(1.501e9)
    sg.set_level(-25)
    assert peak(sa.sweep())[1] < -100  # still off
    sg.set_rf_output(True)
    f, p = peak(sa.sweep())
    assert f == pytest.approx(1.501e9, abs=5e3) and p == pytest.approx(-25, abs=0.2)
    sg.set_level(-40)  # changes while on reach the output (the driver restarts the channel)
    assert peak(sa.sweep())[1] == pytest.approx(-40, abs=0.2)
    sg.set_frequency(1.497e9)
    assert peak(sa.sweep())[0] == pytest.approx(1.497e9, abs=5e3)
    sg.set_rf_output(False)
    assert peak(sa.sweep())[1] < -100


def test_cw_in_iq(pair):
    sa, sg = pair
    sg.set_frequency(2.0e9 + 300e3)
    sg.set_level(-30)
    sg.set_rf_output(True)
    c = sa.capture_iq(2.0e9, 2e6, 32768)
    assert 10 * np.log10(np.mean(np.abs(c.iq) ** 2)) == pytest.approx(-30, abs=0.1)
    freq = np.fft.fftfreq(32768, 1 / c.sample_rate_hz)
    assert freq[np.argmax(np.abs(np.fft.fft(c.iq)))] == pytest.approx(300e3, abs=2 * c.sample_rate_hz / 32768)


def test_pulses_measured_by_pulse_analysis(pair):
    sa, sg = pair
    sg.set_frequency(2e9)
    sg.set_level(-20)
    w = waveforms.pulsed(None, 10e-6, 100e-6)
    sg.play_iq(w.iq, w.sample_rate_hz, w.name)
    sg.set_rf_output(True)
    report = pulse.analyze(sa.capture_iq(2e9, 15e6, 60000, ref_level_dbm=-10))
    full = [p for p in report.pulses if not p.partial]
    assert len(full) >= 3
    assert np.median([p.width_s for p in full]) == pytest.approx(10e-6, rel=0.02)
    assert np.median([p.pri_s for p in full if p.pri_s]) == pytest.approx(100e-6, rel=0.01)
    assert np.median([p.on_power_dbm for p in full]) == pytest.approx(-20, abs=0.3)
    # the average-detector sweep integrates to the average power (10 % duty -> -30 dBm)
    sa.configure(AnalyzerSettings(center_hz=2e9, span_hz=2e6, rbw_hz=10e3, detector=Detector.AVERAGE))
    t = sa.sweep()
    noise_bw = 10e3 * 1.0645  # Gaussian RBW filter: noise bandwidth / FWHM
    total = 10 * np.log10(np.sum(10 ** (t.max_dbm / 10)) * t.bin_hz / noise_bw)
    assert total == pytest.approx(-30, abs=0.3)


def test_peak_and_average_detectors(pair):
    """A pulse shows its on-power with a peak detector and a wide RBW, its average with the
    average detector, and the same spectral lines with both when the RBW is narrow."""
    sa, sg = pair
    sg.set_frequency(2e9)
    sg.set_level(-20)
    w = waveforms.pulsed(None, 10e-6, 100e-6)
    sg.play_iq(w.iq, w.sample_rate_hz, w.name)
    sg.set_rf_output(True)

    def top(rbw, det):
        sa.configure(AnalyzerSettings(center_hz=2e9, span_hz=20e6, rbw_hz=rbw, detector=det))
        return float(sa.sweep().max_dbm.max())

    # bins are RBW/2 apart, so a wide-RBW reading can sit up to ~0.4 dB low (scalloping)
    assert top(3e6, Detector.MIN_MAX) == pytest.approx(-20, abs=0.6)
    assert top(3e6, Detector.AVERAGE) == pytest.approx(-30, abs=0.6)
    narrow_peak, narrow_avg = top(10e3, Detector.MIN_MAX), top(10e3, Detector.AVERAGE)
    assert narrow_peak == pytest.approx(narrow_avg, abs=0.2) and narrow_peak < -33
    sg.output_cw()  # a CW carrier reads the same with both
    assert top(3e6, Detector.MIN_MAX) == pytest.approx(top(3e6, Detector.AVERAGE), abs=0.3)


def test_fsk_spectrum_and_deviation(pair):
    sa, sg = pair
    w = waveforms.build(waveforms.WaveformSpec("fsk", 10e6, waveforms.default_params("fsk")))
    sg.set_frequency(915e6)
    sg.set_level(-20)
    sg.play_iq(w.iq, w.sample_rate_hz, w.name)
    sg.set_rf_output(True)
    c = sa.capture_iq(915e6, 2e6, 40000)
    assert 10 * np.log10(np.mean(np.abs(c.iq) ** 2)) == pytest.approx(-20, abs=0.1)
    inst = np.diff(np.unwrap(np.angle(c.iq))) * c.sample_rate_hz / (2 * np.pi)
    lo, hi = np.percentile(inst, [10, 90])
    assert lo == pytest.approx(-50e3, abs=8e3) and hi == pytest.approx(50e3, abs=8e3)
    sa.configure(AnalyzerSettings(center_hz=915e6, span_hz=1e6, rbw_hz=3e3))
    t = sa.sweep()
    tops = sorted(t.freqs_hz[np.argsort(t.max_dbm)[-2:]] - 915e6)
    assert tops[0] == pytest.approx(-50e3, abs=2e3) and tops[1] == pytest.approx(50e3, abs=2e3)


def test_two_generators_add(bus, monkeypatch):
    monkeypatch.setenv("H2_SIM_DEVICES", "2")
    sa, g1, g2 = HarogicAnalyzer(), HarogicGenerator(), HarogicGenerator()
    g2.address = g2.address.__class__("harogic-sg", serial=1)
    sa.open(); g1.open(); g2.open()
    try:
        g1.set_frequency(1.0e9); g1.set_level(-30); g1.set_rf_output(True)
        g2.set_frequency(1.002e9); g2.set_level(-40); g2.set_rf_output(True)
        sa.configure(AnalyzerSettings(center_hz=1.001e9, span_hz=10e6, rbw_hz=10e3))
        t = sa.sweep()
        at = lambda f: float(t.max_dbm[int(round((f - t.start_hz) / t.bin_hz))])
        assert at(1.0e9) == pytest.approx(-30, abs=0.3) and at(1.002e9) == pytest.approx(-40, abs=0.3)
        g1.close()  # closing releases its bus slot
        t = sa.sweep()
        assert peak(t)[0] == pytest.approx(1.002e9, abs=5e3)
    finally:
        g2.close(); g1.close(); sa.close()


GEN_SCRIPT = textwrap.dedent("""
    import sys
    from rfbench.instruments.harogic_sg import HarogicGenerator
    g = HarogicGenerator()
    g.open()
    g.set_frequency(1.2e9)
    g.set_level(-33)
    g.set_rf_output(True)
    print("ready", flush=True)
    sys.stdin.readline()
    g.close()
    print("closed", flush=True)
    sys.stdin.readline()
""")


def _start_generator_process(tmp_path):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).parents[1] / "src"),
                                                       os.environ.get("PYTHONPATH", "")]))
    proc = subprocess.Popen([sys.executable, "-c", GEN_SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, env=env, cwd=tmp_path)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def test_generator_in_another_process(bus, tmp_path):
    sa = HarogicAnalyzer()
    sa.open()
    proc = _start_generator_process(tmp_path)
    try:
        sa.configure(AnalyzerSettings(center_hz=1.2e9, span_hz=5e6, rbw_hz=10e3))
        f, p = peak(sa.sweep())
        assert f == pytest.approx(1.2e9, abs=5e3) and p == pytest.approx(-33, abs=0.2)
        proc.stdin.write("\n"); proc.stdin.flush()
        assert proc.stdout.readline().strip() == "closed"
        assert peak(sa.sweep())[1] < -100  # closed: RF gone
    finally:
        proc.kill(); proc.wait()
        sa.close()


def test_crashed_generator_leaves_no_signal(bus, tmp_path):
    sa = HarogicAnalyzer()
    sa.open()
    proc = _start_generator_process(tmp_path)
    try:
        sa.configure(AnalyzerSettings(center_hz=1.2e9, span_hz=5e6, rbw_hz=10e3))
        assert peak(sa.sweep())[1] == pytest.approx(-33, abs=0.2)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        assert peak(sa.sweep())[1] < -100
    finally:
        sa.close()


def test_bus_off(bus, monkeypatch):
    monkeypatch.setenv("HAROGIC_SIM_BUS", "off")
    sa, sg = HarogicAnalyzer(), HarogicGenerator()
    sa.open(); sg.open()
    try:
        sg.set_frequency(1e9); sg.set_level(-20); sg.set_rf_output(True)
        sa.configure(AnalyzerSettings(center_hz=1e9, span_hz=5e6, rbw_hz=10e3))
        assert peak(sa.sweep())[1] < -100
    finally:
        sg.close(); sa.close()


def test_gui_generator_sweep_measured_by_analyzer(bus):
    """The app's generator sweep panel, measuring each step with the HAROGIC analyzer."""
    pytest.importorskip("PySide6")
    qasync = pytest.importorskip("qasync")
    from PySide6.QtWidgets import QApplication
    from rfbench.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    errors: list = []
    result: dict = {}

    async def scenario():
        win = MainWindow()
        win._on_task_failed = lambda what, msg: errors.append((what, msg)) if what else None
        win.show()
        await win.connect_instrument("harogic")
        sg_ctl, sg = await win.connect_instrument("harogic-sg")
        panel = sg.sweep
        sg.tabs.setCurrentIndex(1)
        panel.cb_mode.setCurrentIndex(panel.cb_mode.findData("frequency"))
        panel.ed_start.setValue(500e6, emit=True)
        panel.ed_stop.setValue(2.5e9, emit=True)
        panel.sp_points.setValue(5)
        panel.sp_f_level.setValue(-27)
        panel.sp_repeat.setValue(1)
        panel.sp_dwell.setValue(10)
        panel._refresh_analyzers()
        panel.chk_measure.setChecked(True)
        panel.start()
        for _ in range(400):
            if not panel.is_running:
                break
            await asyncio.sleep(0.05)
        result["records"] = [(r.frequency_hz, r.measured_dbm) for r in panel.result.records]
        win.rf_off_all()
        await asyncio.sleep(0.2)
        result["rf_on"] = sg_ctl.driver.state.rf_on
        await win.disconnect_all()
        win.close()

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    with loop:
        loop.run_until_complete(asyncio.wait_for(scenario(), 90))
    assert errors == []
    recs = result["records"]
    assert [round(f / 1e6) for f, _ in recs] == [500, 1000, 1500, 2000, 2500]
    assert all(m == pytest.approx(-27, abs=0.5) for _, m in recs), recs
    assert result["rf_on"] is False
