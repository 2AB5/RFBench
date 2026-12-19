import json

import numpy as np
import pytest

from rfbench.core.export import load_trace_csv, save_json, save_trace_csv, save_trace_image
from rfbench.core.measurements import (
    TraceMode, TraceProcessor, channel_power_dbm, find_peaks, level_at, occupied_bandwidth,
)
from rfbench.core.session import SESSION_VERSION, AnalyzerEntry, GeneratorEntry, Session
from rfbench.core.waveforms import WaveformSpec
from rfbench.instruments.base import AnalyzerSettings, DeviceAddress, Detector, Trace
from rfbench.units import format_freq, nice_rbw, parse_value


def make_trace(levels, start=1e9, bin_hz=1e3, rbw=1e3):
    return Trace(start_hz=start, bin_hz=bin_hz, max_dbm=np.asarray(levels, dtype=np.float32), rbw_hz=rbw,
                 vbw_hz=rbw, source="test")


def two_tone_trace():
    y = np.full(1001, -100.0)
    y[300] = -20
    y[700] = -40
    return make_trace(y)


def test_find_peaks_orders_by_level():
    peaks = find_peaks(two_tone_trace(), 3)
    assert [p.index for p in peaks[:2]] == [300, 700]
    assert peaks[0].level_dbm == pytest.approx(-20, abs=0.1)


def test_level_at_interpolates():
    t = make_trace([0, -10], bin_hz=10)
    assert level_at(t, t.start_hz + 5) == pytest.approx(-5)


def test_channel_power_of_flat_noise():
    # -60 dBm per 1 kHz RBW over 100 kHz -> -60 + 20 = -40 dBm
    t = make_trace(np.full(1001, -60.0), bin_hz=1e3, rbw=1e3)
    assert channel_power_dbm(t, t.start_hz + 500e3, 100e3) == pytest.approx(-40, abs=0.1)


def test_occupied_bandwidth():
    y = np.full(1001, -200.0)
    y[400:600] = -50
    obw, lo, hi = occupied_bandwidth(make_trace(y), 99)
    assert obw == pytest.approx(200e3, rel=0.02)


def test_trace_processor_modes():
    p = TraceProcessor(TraceMode.MAX_HOLD)
    p.process(make_trace([-10, -50]))
    out = p.process(make_trace([-30, -20]))
    assert list(out.max_dbm) == [-10, -20]
    p = TraceProcessor(TraceMode.AVERAGE, 2)
    p.process(make_trace([-10.0]))
    out = p.process(make_trace([-20.0]))
    assert out.max_dbm[0] == pytest.approx(10 * np.log10((0.1 + 0.01) / 2), abs=0.01)
    out = p.process(make_trace([-10.0], start=2e9))  # new axis resets
    assert out.max_dbm[0] == pytest.approx(-10)


def test_csv_round_trip(tmp_path):
    t = two_tone_trace()
    t.min_dbm = t.max_dbm - 3
    path = save_trace_csv(t, tmp_path / "t.csv", {"note": "hello"})
    back, meta = load_trace_csv(path)
    assert meta["note"] == "hello" and meta["points"] == len(t)
    assert np.allclose(back.freqs_hz, t.freqs_hz)
    assert np.allclose(back.max_dbm, t.max_dbm, atol=1e-3)
    assert back.min_dbm is not None


@pytest.mark.parametrize("suffix", [".png", ".jpg"])
def test_images(tmp_path, suffix):
    path = save_trace_image(two_tone_trace(), tmp_path / f"t{suffix}", markers=[(1.0003e9, -20)])
    data = path.read_bytes()
    assert data[:4] == b"\x89PNG" if suffix == ".png" else data[:2] == b"\xff\xd8"


def test_image_rejects_unknown_format(tmp_path):
    with pytest.raises(ValueError):
        save_trace_image(two_tone_trace(), tmp_path / "t.bmp")


def test_session_round_trip(tmp_path):
    s = Session([AnalyzerEntry(DeviceAddress("sm", serial=1234),
                               AnalyzerSettings(center_hz=28e9, span_hz=1e9, detector=Detector.AVERAGE))],
                [GeneratorEntry(DeviceAddress("vsg60", serial=99), 2.4e9, -20, "average",
                                WaveformSpec("qam", 10e6, {"order": 64}))])
    path = s.save(tmp_path / "s.json")
    back = Session.load(path)
    assert back.analyzers[0].address == DeviceAddress("sm", serial=1234)
    assert back.analyzers[0].settings.detector == Detector.AVERAGE
    assert back.generators[0].waveform.params["order"] == 64
    assert json.loads(path.read_text())["version"] == SESSION_VERSION


def test_save_json_handles_numpy(tmp_path):
    p = save_json({"a": np.float32(1.5), "b": np.arange(3), "c": Detector.AVERAGE}, tmp_path / "x.json")
    assert json.loads(p.read_text()) == {"a": 1.5, "b": [0, 1, 2], "c": "average"}


@pytest.mark.parametrize("text,value", [("2.4G", 2.4e9), ("433.92 MHz", 433.92e6), ("10k", 1e4),
                                        ("1500e6", 1.5e9), ("915 mhz", 915e6), ("-1.5 MHz", -1.5e6),
                                        ("3 GHz", 3e9), ("100", 100.0)])
def test_parse_value(text, value):
    assert parse_value(text) == pytest.approx(value)


def test_format_and_rbw():
    assert format_freq(2.4e9) == "2.4 GHz"
    assert format_freq(433.92e6) == "433.92 MHz"
    assert nice_rbw(100e6) == 100e3
    assert nice_rbw(20e6) == 30e3


def test_address_parsing():
    assert DeviceAddress.parse("bb60:123") == DeviceAddress("bb60", serial=123)
    a = DeviceAddress.parse("sm@192.168.2.10:51665")
    assert (a.host, a.port) == ("192.168.2.10", 51665)
    assert str(a) == "sm@192.168.2.10:51665"
    assert DeviceAddress.parse(str(DeviceAddress("vsg60", serial=7))) == DeviceAddress("vsg60", serial=7)
