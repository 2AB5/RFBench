"""IQ capture, pulse measurements and IQ files."""

import wave

import numpy as np
import pytest

from rfbench.core import iqfile, pulse
from rfbench.core.waveforms import WaveformSpec, build
from rfbench.instruments.base import IQCapture, pick_decimation
from rfbench.instruments.sim import BENCH, SimAnalyzer, SimBlxGenerator, SimGenerator


@pytest.fixture(autouse=True)
def clean_bench():
    BENCH.clear()
    yield
    BENCH.clear()


def _pulse_train(fs=10e6, n=200_000, on=10e-6, period=100e-6, dbm=-20.0, rise_samples=0, delay=13e-6):
    t = np.arange(n) / fs
    gate = (((t + delay) % period) < on).astype(float)
    if rise_samples:
        k = np.ones(rise_samples) / rise_samples
        gate = np.convolve(gate, k, mode="same")
    amp = np.sqrt(10 ** (dbm / 10))
    return IQCapture((amp * gate).astype(np.complex64) + 1e-7, fs, 1e9)


def test_pick_decimation():
    assert pick_decimation(40e6, 40e6, 8192) == 1
    assert pick_decimation(40e6, 10e6, 8192) == 4
    assert pick_decimation(40e6, 9e6, 8192) == 4  # 10 MS/s is the lowest rate >= 9 MS/s
    assert pick_decimation(40e6, 1.0, 8192) == 8192


def test_pulse_measurements():
    r = pulse.analyze(_pulse_train())
    assert r.width_s == pytest.approx(10e-6, rel=0.005)  # unbiased to a fraction of a sample
    assert r.period_s == pytest.approx(100e-6, rel=0.01)
    assert r.prf_hz == pytest.approx(10e3, rel=0.01)
    assert r.duty_cycle == pytest.approx(0.1, rel=0.005)
    assert r.on_power_dbm == pytest.approx(-20.0, abs=0.1)
    assert r.average_dbm == pytest.approx(-30.0, abs=0.2)  # 10 % duty = -10 dB
    assert r.count >= 19


def test_rise_time():
    r = pulse.analyze(_pulse_train(rise_samples=20))  # 2 us linear ramp in amplitude
    assert r.rise_s is not None and 1.0e-6 < r.rise_s < 2.2e-6
    assert r.fall_s is not None and 1.0e-6 < r.fall_s < 2.2e-6


def test_cw_is_not_a_pulse_train():
    cap = IQCapture(np.full(10000, 0.1, dtype=np.complex64), 1e6, 1e9)
    r = pulse.analyze(cap)
    assert r.count == 0 and r.duty_cycle is None


def test_sim_capture_of_hardware_pulse():
    g = SimBlxGenerator()
    g.open()
    g.set_frequency(2.4e9)
    g.set_level(-10)
    g.set_pulse(20e-6, 200e-6, True)
    g.set_rf_output(True)
    a = SimAnalyzer(seed=3, sweep_delay_s=0)
    a.open()
    cap = a.capture_iq(2.4e9, 10e6, 400_000, ref_level_dbm=0)
    assert cap.sample_rate_hz == 10e6 and len(cap) == 400_000
    r = pulse.analyze(cap)
    assert r.duty_cycle == pytest.approx(0.1, rel=0.05)
    assert r.on_power_dbm == pytest.approx(-10.0, abs=0.3)


def test_sim_capture_of_iq_waveform_and_sweep_after():
    g = SimGenerator()
    g.open()
    g.set_frequency(1e9)
    g.set_level(-30)
    wf = build(WaveformSpec("psk", 10e6, {"order": 4}))
    g.play_iq(wf.iq, wf.sample_rate_hz, wf.name)
    g.set_rf_output(True)
    a = SimAnalyzer(seed=1, sweep_delay_s=0)
    a.open()
    cap = a.capture_iq(1e9, 20e6, 100_000, ref_level_dbm=0)
    mean_dbm = 10 * np.log10(np.mean(np.abs(cap.iq) ** 2))
    assert mean_dbm == pytest.approx(-30 - wf.papr_db, abs=0.5)
    assert len(a.sweep()) > 100  # sweeping still works after a capture


def test_sigmf_round_trip(tmp_path):
    cap = _pulse_train(n=5000)
    meta = iqfile.save_sigmf(cap, tmp_path / "rec")
    assert meta.name == "rec.sigmf-meta" and (tmp_path / "rec.sigmf-data").exists()
    rec = iqfile.load(meta)
    assert rec.sample_rate_hz == cap.sample_rate_hz and rec.center_hz == cap.center_hz and rec.calibrated
    np.testing.assert_array_equal(rec.iq, cap.iq)
    assert iqfile.load(tmp_path / "rec.sigmf-data").sample_rate_hz == cap.sample_rate_hz


def test_other_formats(tmp_path):
    iq = (np.exp(2j * np.pi * 0.01 * np.arange(1000)) * 0.5).astype(np.complex64)
    np.save(tmp_path / "a.npy", iq)
    iq.tofile(tmp_path / "a.cf32")
    (tmp_path / "a.csv").write_text("# sample_rate=2e6\nI,Q\n" + "\n".join(f"{v.real},{v.imag}" for v in iq))
    for name in ("a.npy", "a.cf32"):
        np.testing.assert_allclose(iqfile.load(tmp_path / name, 1e6).iq, iq)
    rec = iqfile.load(tmp_path / "a.csv")
    assert rec.sample_rate_hz == 2e6
    np.testing.assert_allclose(rec.iq, iq, atol=1e-6)
    cap = IQCapture(iq, 1e6, 0)
    iqfile.save_wav(cap, tmp_path / "a.wav")
    rec = iqfile.load(tmp_path / "a.wav")
    assert rec.sample_rate_hz == 1e6
    np.testing.assert_allclose(rec.iq, iq / np.max(np.abs(np.r_[iq.real, iq.imag])), atol=1e-4)
    with wave.open(str(tmp_path / "mono.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000), w.writeframes(b"\0\0" * 10)
    with pytest.raises(ValueError, match="stereo"):
        iqfile.load(tmp_path / "mono.wav")


def test_float_wav(tmp_path):
    x = np.array([[0.5, -0.25], [0.1, 0.2]], dtype="<f4")
    data = x.tobytes()
    fmt = (3).to_bytes(2, "little") + (2).to_bytes(2, "little") + (48000).to_bytes(4, "little") \
        + (48000 * 8).to_bytes(4, "little") + (8).to_bytes(2, "little") + (32).to_bytes(2, "little")
    body = b"WAVE" + b"fmt " + len(fmt).to_bytes(4, "little") + fmt + b"data" + len(data).to_bytes(4, "little") + data
    (tmp_path / "f.wav").write_bytes(b"RIFF" + len(body).to_bytes(4, "little") + body)
    rec = iqfile.load(tmp_path / "f.wav")
    np.testing.assert_allclose(rec.iq, [0.5 - 0.25j, 0.1 + 0.2j])


def test_to_waveform_resamples_and_normalises(tmp_path):
    fs = 100e6
    iq = (2.0 * np.exp(2j * np.pi * 1e6 * np.arange(10000) / fs)).astype(np.complex64)
    rec = iqfile.IQRecording(iq, fs, path=tmp_path / "x.npy")
    wf = iqfile.to_waveform(rec, max_rate_hz=50e6)
    assert wf.sample_rate_hz == 50e6 and len(wf) == 5000
    assert np.max(np.abs(wf.iq)) == pytest.approx(1.0, abs=1e-6)
    with pytest.raises(ValueError, match="sample rate"):
        iqfile.to_waveform(iqfile.IQRecording(iq, 0.0))


def test_file_waveform_spec_builds(tmp_path):
    iq = (0.3 * np.exp(2j * np.pi * 0.05 * np.arange(4000))).astype(np.complex64)
    meta = iqfile.save_sigmf(iqfile.IQRecording(iq, 5e6, 1e9), tmp_path / "w")
    wf = build(WaveformSpec("file", 5e6, {"path": str(meta)}))
    assert wf.sample_rate_hz == 5e6 and len(wf) == 4000


# ---- IEEE 181 pulse analysis ------------------------------------------------------------

def _shaped(fs=20e6, n=400_000, on=20e-6, period=200e-6, dbm=-10.0, droop=0.0, overshoot=0.0,
            freq=0.0, chirp_bw=0.0, code=None, delay=31e-6, noise=1e-5):
    t = np.arange(n) / fs
    tp = (t + delay) % period
    gate = tp < on
    a = np.sqrt(10 ** (dbm / 10)) * (1 - droop * tp / on)
    if overshoot:
        a = a * (1 + overshoot * np.exp(-tp / (0.03 * on)))
    phase = 2 * np.pi * (freq * tp + 0.5 * (chirp_bw / on) * (tp - on / 2) ** 2)
    if code is not None:
        chip = np.minimum((tp / (on / len(code))).astype(int), len(code) - 1)
        phase = phase + np.pi * (np.asarray(code)[chip] < 0)
    rng = np.random.default_rng(0)
    x = a * gate * np.exp(1j * phase) + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return IQCapture(x.astype(np.complex64), fs, 1e9)


def test_ieee181_levels_and_statistics():
    r = pulse.analyze(_shaped(droop=0.10, overshoot=0.15))
    p = r.complete[3]
    assert p.width_s == pytest.approx(20e-6, rel=0.02)
    assert p.pri_s == pytest.approx(200e-6, rel=1e-3)
    assert 7.0 < p.droop_pct < 11.0          # ~10 % amplitude droop over the top
    assert 10.0 < p.overshoot_pct < 25.0     # 15 % above the drooped top level
    assert p.modulation == "CW" and abs(p.freq_offset_hz) < 2e3
    st = r.stats()
    assert st["width_s"].count == len(r.complete) and st["width_s"].std < 0.05e-6
    assert st["pri_s"].mean == pytest.approx(200e-6, rel=1e-3)


def test_frequency_offset_and_chirp():
    r = pulse.analyze(_shaped(freq=250e3))
    assert r.complete[2].freq_offset_hz == pytest.approx(250e3, rel=0.01)
    r = pulse.analyze(_shaped(chirp_bw=2e6))
    p = r.complete[2]
    assert p.modulation == "LFM" and p.chirp_bw_hz == pytest.approx(2e6 * 0.8 * 20e-6 / 20e-6 / 0.8, rel=0.1)
    assert r.modulation == "LFM"


def test_barker_code():
    code13 = (1, 1, 1, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1)
    r = pulse.analyze(_shaped(code=code13, on=26e-6))
    mods = {p.modulation for p in r.complete}
    assert any(m.startswith("Barker") or m.startswith("Phase coded") for m in mods), mods


def test_settings_filters_and_absolute_threshold():
    cap = _shaped()
    assert pulse.analyze(cap, settings=pulse.PulseSettings(min_width_s=30e-6)).count == 0
    r = pulse.analyze(cap, settings=pulse.PulseSettings(threshold_dbm=-20.0))
    assert r.threshold_dbm == pytest.approx(-20.0) and r.count > 10
    # A dropout inside a pulse splits it unless it is ignored.
    x = _shaped().iq.copy()
    t = np.arange(len(x)) / 20e6
    x[((t + 31e-6) % 200e-6 > 9e-6) & ((t + 31e-6) % 200e-6 < 9.4e-6)] = 0
    cap2 = IQCapture(x, 20e6, 1e9)
    assert pulse.analyze(cap2).count > pulse.analyze(cap).count
    r2 = pulse.analyze(cap2, settings=pulse.PulseSettings(ignore_dropout_s=1e-6))
    assert r2.count == pulse.analyze(cap).count
