import numpy as np
import pytest

from rfbench.core.waveforms import (
    KINDS, WaveformSpec, build, default_params, psk_constellation, qam_constellation, spectrum_db,
)


@pytest.mark.parametrize("kind", list(KINDS))
def test_every_kind_builds_with_defaults(kind):
    wf = build(WaveformSpec(kind, 10e6, default_params(kind)))
    assert wf.iq.dtype == np.complex64
    assert np.isclose(np.max(np.abs(wf.iq)), 1.0, atol=1e-6)
    assert wf.papr_db >= -1e-6
    assert wf.name


@pytest.mark.parametrize("kind", ["cw", "multitone", "am", "fm", "chirp", "fsk", "psk", "qam"])
def test_waveforms_loop_without_a_jump(kind):
    """The step from the last sample back to the first must look like any other step."""
    wf = build(WaveformSpec(kind, 10e6, default_params(kind) | ({"offset_hz": 123e3} if kind == "cw" else {})))
    iq = wf.iq.astype(np.complex128)
    if len(iq) < 32:
        return
    steps = np.abs(np.diff(iq))
    wrap = abs(iq[0] - iq[-1])
    assert wrap <= np.percentile(steps, 99.9) * 1.5 + 1e-6


def test_cw_is_constant_envelope():
    wf = build(WaveformSpec("cw", 1e6))
    assert wf.papr_db == pytest.approx(0, abs=1e-6)


def test_offset_tone_lands_on_requested_frequency():
    wf = build(WaveformSpec("cw", 10e6, {"offset_hz": 250e3}))
    f, p = spectrum_db(wf.iq, wf.sample_rate_hz, 4096)
    assert f[np.argmax(p)] == pytest.approx(250e3, abs=10e6 / 4096)


def test_qam_papr_and_sample_rate_rounding():
    wf = build(WaveformSpec("qam", 10.3e6, {"order": 16, "symbol_rate": 1e6, "rolloff": 0.35, "symbols": 1024}))
    assert wf.sample_rate_hz == pytest.approx(10e6)  # whole samples per symbol
    assert len(wf) == 1024 * 10
    assert 4.0 < wf.papr_db < 9.0
    assert wf.symbols is not None and len(wf.symbols) == 1024


def test_qam_spectrum_is_band_limited():
    wf = build(WaveformSpec("qam", 8e6, {"order": 64, "symbol_rate": 1e6, "rolloff": 0.25, "symbols": 2048}))
    n = len(wf.iq)
    spec = np.abs(np.fft.fft(wf.iq)) ** 2
    f = np.fft.fftfreq(n, 1 / wf.sample_rate_hz)
    outside = spec[np.abs(f) > 1e6 * (1 + 0.25) / 2 * 1.01].sum() / spec.sum()
    assert outside < 1e-6


def test_constellations_have_unit_power():
    for order in (16, 64, 256):
        assert np.mean(np.abs(qam_constellation(order)) ** 2) == pytest.approx(1.0)
    for order in (2, 4, 8):
        assert np.allclose(np.abs(psk_constellation(order)), 1.0)


def test_multitone_has_requested_tones():
    wf = build(WaveformSpec("multitone", 10e6, {"tones": 4, "spacing_hz": 500e3}))
    spec = np.abs(np.fft.fft(wf.iq)) ** 2
    strong = np.sum(spec > spec.max() * 0.5)
    assert strong == 4
    assert wf.papr_db < 6.5  # Schroeder phases keep 4 tones well below 10*log10(4^2/4)+3


def test_fsk_deviation():
    wf = build(WaveformSpec("fsk", 1e6, {"order": 2, "symbol_rate": 10e3, "deviation_hz": 50e3, "bt": 0,
                                         "symbols": 64}))
    inst_f = np.diff(np.unwrap(np.angle(wf.iq.astype(np.complex128)))) * wf.sample_rate_hz / (2 * np.pi)
    assert np.percentile(np.abs(inst_f), 50) == pytest.approx(50e3, rel=0.02)


def test_errors_are_value_errors():
    with pytest.raises(ValueError):
        build(WaveformSpec("nope", 1e6))
    with pytest.raises(ValueError):
        build(WaveformSpec("qam", 1e6, {"order": 32}))
    with pytest.raises(ValueError):
        build(WaveformSpec("chirp", 1e6, {"start_hz": -1e6, "stop_hz": 1e6, "period_s": 1e-3}))


def test_spec_round_trip():
    spec = WaveformSpec("psk", 5e6, {"order": 8})
    assert WaveformSpec.from_dict(spec.to_dict()) == spec
