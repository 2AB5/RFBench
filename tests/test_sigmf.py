"""SigMF archives, annotations and datatypes; spectrogram / spectrum / envelope display products."""

import json
import tarfile

import numpy as np
import pytest

from rfbench.core import iqfile, iqview, pulse
from rfbench.instruments.base import IQCapture


def _pulses(fs=10e6, n=200_000, on=10e-6, period=100e-6, dbm=-20.0):
    t = np.arange(n) / fs
    gate = ((t + 13e-6) % period) < on
    return IQCapture((np.sqrt(10 ** (dbm / 10)) * gate).astype(np.complex64) + 1e-7, fs, 1e9,
                     bandwidth_hz=8e6, source="SM435B 12345")


def test_pulse_annotations_written_sorted_and_read_back(tmp_path):
    cap = _pulses()
    rep = pulse.analyze(cap)
    anns = iqfile.pulse_annotations(rep, cap)
    assert len(anns) == len(rep.pulses) >= 19
    a0 = anns[0]
    assert a0["core:sample_count"] == pytest.approx(100, abs=1)  # 10 us at 10 MS/s
    assert "width 10" in a0["core:comment"]
    meta = iqfile.save_sigmf(cap, tmp_path / "p", annotations=list(reversed(anns)))
    doc = json.loads(meta.read_text())
    starts = [a["core:sample_start"] for a in doc["annotations"]]
    assert starts == sorted(starts)
    assert doc["global"]["core:hw"] == "SM435B 12345"
    rec = iqfile.load(meta)
    assert len(rec.annotations) == len(anns) and rec.datatype == "cf32_le"


def test_archive_round_trip_keeps_metadata(tmp_path):
    cap = _pulses(n=4000)
    out = iqfile.save_sigmf(cap, tmp_path / "a.sigmf", annotations=[
        {"core:sample_start": 10, "core:sample_count": 5, "core:label": "x"}])
    assert out.name == "a.sigmf" and tarfile.is_tarfile(out)
    with tarfile.open(out) as tar:
        assert sorted(tar.getnames()) == ["a/a.sigmf-data", "a/a.sigmf-meta"]
    rec = iqfile.load(out)
    np.testing.assert_array_equal(rec.iq, cap.iq)
    assert rec.center_hz == 1e9 and rec.annotations[0]["core:label"] == "x"
    # Re-saving a loaded recording keeps its own metadata and annotations.
    rec.meta["core:author"] = "bench"
    again = iqfile.load(iqfile.save_sigmf(rec, tmp_path / "b"))
    assert again.meta["core:author"] == "bench" and again.annotations[0]["core:label"] == "x"


@pytest.mark.parametrize("dtype,np_dtype,scale,offset", [
    ("ci16_le", "<i2", 32768, 0), ("ci16_be", ">i2", 32768, 0), ("ci8", "i1", 128, 0),
    ("cu8", "u1", 128, 128), ("cf64_le", "<f8", 1, 0), ("cf32_be", ">f4", 1, 0), ("ci32_le", "<i4", 2 ** 31, 0),
])
def test_sigmf_datatypes(tmp_path, dtype, np_dtype, scale, offset):
    iq = np.array([0.5 + 0.25j, -0.5 - 0.125j, 0.0 + 0.0j], dtype=np.complex64)
    raw = np.empty(6)
    raw[0::2], raw[1::2] = iq.real, iq.imag
    (raw * scale + offset).astype(np_dtype).tofile(tmp_path / "d.sigmf-data")
    (tmp_path / "d.sigmf-meta").write_text(json.dumps({
        "global": {"core:datatype": dtype, "core:sample_rate": 1e6, "core:version": "1.0.0"},
        "captures": [{"core:sample_start": 0, "core:frequency": 2.4e9}], "annotations": []}))
    rec = iqfile.load(tmp_path / "d.sigmf-meta")
    np.testing.assert_allclose(rec.iq, iq, atol=1.0 / scale + 1e-7)
    assert rec.center_hz == 2.4e9


def test_real_and_unsupported_datatypes(tmp_path):
    np.array([0.5, -0.5], dtype="<f4").tofile(tmp_path / "r.sigmf-data")
    meta = {"global": {"core:datatype": "rf32_le", "core:sample_rate": 1e3}, "captures": [], "annotations": []}
    (tmp_path / "r.sigmf-meta").write_text(json.dumps(meta))
    np.testing.assert_allclose(iqfile.load(tmp_path / "r.sigmf-meta").iq, [0.5, -0.5])
    meta["global"]["core:datatype"] = "cf16_le"
    (tmp_path / "r.sigmf-meta").write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="datatype"):
        iqfile.load(tmp_path / "r.sigmf-meta")


def test_spectrogram_tone_level_and_burst_visibility():
    fs, n = 1e6, 600_000
    t = np.arange(n) / fs
    iq = (0.1 * np.exp(2j * np.pi * 100e3 * t)).astype(np.complex64)  # -20 dBFS tone at +100 kHz
    iq[300_000:300_050] += 1.0  # 50 us burst at 0 dBFS
    sg = iqview.spectrogram(iq, fs, nfft=1000, columns=60, mode="mean")
    assert sg.db.shape == (60, 1000)
    peak_bin = int(np.argmax(sg.db[0]))
    assert sg.offsets_hz[peak_bin] == pytest.approx(100e3, abs=1e3)
    assert sg.db[0, peak_bin] == pytest.approx(-20, abs=0.1)
    burst_col = int(300_000 / (sg.column_s * fs))
    peak = iqview.spectrogram(iq, fs, nfft=1000, columns=60, mode="peak")
    dc = int(np.argmin(np.abs(peak.offsets_hz)))
    assert peak.db[burst_col, dc] > sg.db[burst_col, dc] + 5  # peak mode keeps the burst
    short = iqview.spectrogram(iq[:5000], fs, nfft=1000, columns=60)
    assert short.db.shape[0] == 60  # overlapped frames fill the image


def test_spectrum_and_envelope():
    fs = 2e6
    iq = (0.1 * np.exp(2j * np.pi * -250e3 * np.arange(200_000) / fs)).astype(np.complex64)
    f, avg, pk = iqview.spectrum(iq, fs, nfft=2000)
    i = int(np.argmax(avg))
    assert f[i] == pytest.approx(-250e3, abs=1e3) and avg[i] == pytest.approx(-20, abs=0.1)
    assert np.all(pk >= avg - 0.01)  # float32 FFT noise far below the tone
    t, mx, mean = iqview.envelope(iq, fs, points=1000)
    assert len(t) == 1000 and np.allclose(mean, -20, atol=0.01)


def test_short_recording_spectrogram_time_axis():
    """Columns sit at their frame centres, so a burst is drawn where it is."""
    fs = 10e6
    for n, nfft in ((10_000, 8192), (20_000, 4096), (50_000, 1024)):
        iq = np.full(n, 1e-4, dtype=np.complex64)
        burst = int(0.5 * n)
        iq[burst:burst + 50] = 1.0
        sg = iqview.spectrogram(iq, fs, nfft=nfft, columns=600)
        dc = int(np.argmin(np.abs(sg.offsets_hz)))
        col = int(np.argmax(sg.db[:, dc]))
        t_col = sg.t0_s + (col + 0.5) * sg.column_s  # centre of the brightest column
        assert t_col == pytest.approx(burst / fs, abs=nfft / fs / 2 + sg.column_s)
        # The image spans the recording (minus half a frame at each end).
        span_end = sg.t0_s + sg.db.shape[0] * sg.column_s
        assert span_end == pytest.approx(n / fs - nfft / fs / 2 + sg.column_s / 2, rel=0.02)
