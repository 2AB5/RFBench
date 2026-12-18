"""The pulse calculator must give the same numbers as the Pulse Calculator workbook."""

import pytest

from rfbench.core.pulse_calc import PulseCalcInput, calculate, on_time_until, window_share


def test_matches_workbook_example():
    # Workbook inputs: 0 dBm, 75 dB, 32 us on, PRI 533 us, 40 MS/s, RBW 10 kHz, sweep blank, trigger 10 %.
    r = calculate(PulseCalcInput(on_s=32e-6, pri_s=533e-6, rf_in_dbm=0, atten_db=75, sample_rate_hz=40e6,
                                 rbw_hz=10e3, sweep_s=None, trigger_pct=10))
    assert r.duty * 100 == pytest.approx(6.00375234521576)
    assert r.prf_hz / 1e3 == pytest.approx(1.87617260787993)
    assert r.pulse_dbm == -75
    assert r.average_dbm == pytest.approx(-87.2157723070667)
    assert r.fft_size == 15080
    assert r.segment_s * 1e6 == pytest.approx(377)
    assert r.bin_hz / 1e3 == pytest.approx(2.6525198938992)
    assert r.half_width_ratio == pytest.approx(0.0424403183023873)
    assert r.window_share == pytest.approx(0.382804840892453)
    assert r.spectrum_peak_dbm == pytest.approx(-83.3404515767551)
    assert r.peak_minus_pulse_db == pytest.approx(-8.34045157675514)
    assert r.sweep_s * 1e6 == pytest.approx(1066)
    assert r.t_start_s * 1e6 == pytest.approx(106.6)
    assert r.gate_start_s * 1e6 == pytest.approx(109.8)
    assert r.gate_length_s * 1e6 == pytest.approx(25.6)
    assert r.on_time_gate_s * 1e6 == pytest.approx(25.6)
    assert r.gate_average_dbm == pytest.approx(-75)
    assert r.on_time_sweep_s * 1e6 == pytest.approx(64)
    assert r.sweep_average_dbm == pytest.approx(-87.2157723070667)
    assert r.min_rbw_hz / 1e3 == pytest.approx(117.8125)


def test_branches():
    # RBW below the PRF: the line spectrum's centre line.
    r = calculate(PulseCalcInput(on_s=10e-6, pri_s=100e-6, rbw_hz=3e3, sweep_s=5e-3))
    assert r.spectrum_peak_dbm == pytest.approx(-20.0)  # 20·log10(0.1)
    # Sweep shorter than one FFT segment.
    assert calculate(PulseCalcInput(on_s=10e-6, pri_s=100e-6, rbw_hz=10e3, sweep_s=50e-6)).spectrum_peak_dbm is None
    # Several pulses per segment.
    r = calculate(PulseCalcInput(on_s=10e-6, pri_s=200e-6, rbw_hz=6e3, sweep_s=2e-3))
    assert r.spectrum_peak_dbm is None and "Not modelled" in r.spectrum_note
    # Wide RBW: the pulse fills the window, the peak is the pulse power.
    r = calculate(PulseCalcInput(on_s=100e-6, pri_s=10e-3, rbw_hz=1e6))
    assert r.window_share == 1.0 and r.spectrum_peak_dbm == pytest.approx(0)
    with pytest.raises(ValueError):
        calculate(PulseCalcInput(on_s=2e-3, pri_s=1e-3))


def test_helpers():
    assert window_share(0.6) == 1.0
    assert window_share(0.5 - 1e-12) == pytest.approx(1.0, abs=1e-6)
    assert on_time_until(-106.6, 32, 533) == pytest.approx(0)  # Excel INT/MOD: -1·32 + min(32, 426.4)
    assert on_time_until(1066 - 106.6, 32, 533) - on_time_until(-106.6, 32, 533) == pytest.approx(64)
