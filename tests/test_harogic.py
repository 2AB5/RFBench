"""HAROGIC driver.

The first tests need nothing. The rest run against the simulated HAROGIC device
(tests/harogic_sim), through HAROGIC's own wrapper, when RFBENCH_HAROGIC_DIR points at a
build of it; otherwise they are skipped.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

import numpy as np
import pytest

from rfbench.instruments import registry
from rfbench.instruments.base import AnalyzerSettings, DeviceAddress, Detector, InstrumentError
from rfbench.instruments.harogic import HarogicAnalyzer, _boot_profile
from rfbench.sdk import SdkError, SdkNotFoundError
from rfbench.sdk import harogic as hsdk

SIM_DIR = os.environ.get(hsdk.HAROGIC_DIR_ENV, "")
HAVE_SIM = bool(SIM_DIR) and (Path(SIM_DIR) / "htraapi" / "libhtraapi.so").exists()
needs_sim = pytest.mark.skipif(not HAVE_SIM, reason="set RFBENCH_HAROGIC_DIR to a tests/harogic_sim build")


# ---- no SDK needed ------------------------------------------------------------------------

def test_status_classification():
    assert not hsdk.is_error(0)
    assert hsdk.is_error(-1) and hsdk.is_error(-97) and hsdk.is_error(-201)
    # negative codes that are only warnings
    assert not hsdk.is_error(-12) and not hsdk.is_error(-14) and not hsdk.is_error(-44)
    # positive Ethernet codes are errors
    assert hsdk.is_error(10060) and hsdk.is_error(10054)
    assert hsdk.status_name(-201) == "ERROR_DecimateFactorOutRange"
    assert hsdk.status_name(-12345) == "status -12345"


def test_check_raises_and_collects_warnings():
    warnings: list[str] = []
    assert hsdk.check("SWP_Configuration", -14, warnings) == -14
    assert warnings == ["SWP_Configuration: WARNING_ReconfigurationIsRecommended"]
    with pytest.raises(SdkError) as e:
        hsdk.check("Device_Open", -1)
    assert e.value.code == -1 and not e.value.transient
    with pytest.raises(SdkError) as e:
        hsdk.check("SWP_GetPartialSweep", 10060)
    assert e.value.transient


def test_version_decode():
    assert hsdk.decode_version((0 << 16) | (55 << 8) | 100) == (0, 55, 100)


def test_missing_wrapper_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(hsdk, "candidate_dirs", lambda: [tmp_path])
    monkeypatch.setattr(hsdk, "_module", None)
    with pytest.raises(SdkNotFoundError, match="htra_api.py not found"):
        hsdk.load()
    result = registry.discover(include_sim=False, drivers=("harogic",))
    assert result.devices == [] and "not found" in result.problems["harogic"]


def test_missing_library_is_reported(monkeypatch, tmp_path):
    if Path("/opt/htraapi").exists():
        pytest.skip("HAROGIC library installed in /opt/htraapi")
    (tmp_path / "htra_api.py").write_text("raise AssertionError('must not be imported')\n")
    monkeypatch.setattr(hsdk, "candidate_dirs", lambda: [tmp_path])
    monkeypatch.setattr(hsdk, "_module", None)
    if os.name == "nt":
        with pytest.raises(SdkNotFoundError, match="htra_api.dll"):
            hsdk.load()
    else:
        with pytest.raises(SdkNotFoundError, match="libhtraapi.so not found"):
            hsdk.load()


def test_registry_and_aliases():
    assert "harogic" in registry.HARDWARE_DRIVERS
    assert isinstance(registry.create("harogic"), HarogicAnalyzer)
    assert isinstance(registry.create("htra:2"), HarogicAnalyzer)
    a = registry.create("harogic@192.168.1.100")
    assert a.address.host == "192.168.1.100"


def test_boot_profile_rejects_hostnames():
    class FakeWrapper:
        class BootProfile_TypeDef:  # noqa: N801
            ETH_IPAddress = [0] * 16
    with pytest.raises(InstrumentError, match="IPv4"):
        _boot_profile(FakeWrapper, DeviceAddress("harogic", host="nx.local"))


# ---- simulated device ---------------------------------------------------------------------

@pytest.fixture
def sim(monkeypatch):
    for k in list(os.environ):
        if k.startswith("HTRA_SIM_"):
            monkeypatch.delenv(k)
    hsdk._reset_for_tests()
    yield monkeypatch
    hsdk._reset_for_tests()


@pytest.fixture
def analyzer(sim):
    a = HarogicAnalyzer()
    a.open()
    yield a
    a.close()


@needs_sim
def test_wrapper_struct_sizes_are_completed(sim):
    h = hsdk.load()
    # HAROGIC's wrapper declares these too short; the buffers RF Bench passes are full size.
    assert ctypes.sizeof(hsdk.meas_aux_info(h)) == 80 > ctypes.sizeof(h.MeasAuxInfo_TypeDef)
    assert ctypes.sizeof(hsdk.device_state(h)) == 72 > ctypes.sizeof(h.DeviceState_TypeDef)


@needs_sim
def test_discover_and_open(sim):
    sim.setenv("HTRA_SIM_DEVICES", "2")
    found = registry.discover(include_sim=False, drivers=("harogic",))
    assert [str(d.address) for d in found.devices] == ["harogic:0", "harogic:1"]
    assert found.devices[0].model == "N60" and found.problems == {}
    a = registry.create("harogic:1")
    info = a.open()
    try:
        assert info.vendor == "HAROGIC" and info.api_version == "0.55.100"
        assert info.serial.endswith("01") and info.extra["experimental"]
        assert a.capabilities.max_freq_hz == 6.3e9
        assert a.capabilities.max_iq_rate_hz == pytest.approx(122.88e6)
        assert a.diagnostics()["temperature_c"] == pytest.approx(35.12)
    finally:
        a.close()
    assert not a.is_open


@needs_sim
def test_open_failure_becomes_instrument_error(sim):
    sim.setenv("HTRA_SIM_OPEN_ERROR", "-1")
    a = HarogicAnalyzer()
    with pytest.raises(InstrumentError, match="BusOpenFailed"):
        a.open()
    assert not a.is_open


@needs_sim
def test_ethernet_address_opens(sim):
    a = registry.create("harogic@192.168.1.100:5000")
    info = a.open()
    try:
        assert info.address.host == "192.168.1.100"
        assert info.extra["bus_speed"] == 1000  # the simulator reports Ethernet speed for ETH
    finally:
        a.close()


@needs_sim
def test_model_sets_frequency_range(sim):
    sim.setenv("HTRA_SIM_MODEL", "55")  # N45
    a = HarogicAnalyzer()
    a.open()
    try:
        assert a.info.model == "N45" and a.capabilities.max_freq_hz == 4.5e9
    finally:
        a.close()


@needs_sim
def test_sweep_finds_tone(analyzer):
    s = analyzer.configure(AnalyzerSettings(center_hz=1e9, span_hz=20e6, rbw_hz=10e3))
    t = analyzer.sweep()
    assert t.start_hz == pytest.approx(990e6) and t.stop_hz == pytest.approx(1010e6)
    assert len(t) == pytest.approx(s.span_hz / t.bin_hz + 1)
    k = int(np.argmax(t.max_dbm))
    assert t.freqs_hz[k] == pytest.approx(1e9, abs=t.bin_hz)
    assert t.max_dbm[k] == pytest.approx(-30.0, abs=0.5)
    assert np.median(t.max_dbm) == pytest.approx(-160 + 10 * np.log10(10e3), abs=3)
    assert t.rbw_hz == 10e3 and not t.overload and t.source.startswith("N60")


@needs_sim
def test_wide_multi_hop_sweep(analyzer):
    analyzer.configure(AnalyzerSettings(center_hz=1.7e9, span_hz=1.4e9, rbw_hz=100e3, detector=Detector.AVERAGE))
    t = analyzer.sweep()
    assert t.start_hz == pytest.approx(1.0e9) and t.stop_hz == pytest.approx(2.4e9)
    hi = t.freqs_hz > 2.0e9
    k = int(np.argmax(np.where(hi, t.max_dbm, -300)))
    assert t.freqs_hz[k] == pytest.approx(2.4e9, abs=t.bin_hz) and t.max_dbm[k] == pytest.approx(-55, abs=0.5)
    assert t.max_dbm[0] == pytest.approx(-30, abs=0.5)  # the 1 GHz tone sits on the first bin


@needs_sim
def test_iq_capture_power_and_offset(analyzer):
    c = analyzer.capture_iq(1e9 - 200e3, 1e6, 50_000, ref_level_dbm=-10)
    assert len(c) == 50_000 and not c.sample_loss
    assert c.sample_rate_hz == pytest.approx(122.88e6 / 64)
    assert 10 * np.log10(np.mean(np.abs(c.iq) ** 2)) == pytest.approx(-30.0, abs=0.2)
    spec = np.abs(np.fft.fft(c.iq[:16384]))
    freq = np.fft.fftfreq(16384, 1 / c.sample_rate_hz)
    assert freq[np.argmax(spec)] == pytest.approx(200e3, abs=c.sample_rate_hz / 16384 * 2)
    # sweeping works again afterwards
    analyzer.configure(AnalyzerSettings(center_hz=1e9, span_hz=10e6, rbw_hz=10e3))
    assert analyzer.sweep().max_dbm.max() == pytest.approx(-30, abs=0.5)


@needs_sim
def test_iq_partial_last_packet(analyzer):
    c = analyzer.capture_iq(1e9, 30e6, 16242 * 2 + 100)
    assert len(c) == 16242 * 2 + 100 and np.all(np.isfinite(c.iq))


@needs_sim
def test_pulsed_iq(sim):
    sim.setenv("HTRA_SIM_PULSE", "10e-6:100e-6")
    a = HarogicAnalyzer()
    a.open()
    try:
        c = a.capture_iq(1e9, 15e6, 20_000)
        p = c.power_dbm()
        on = p > -40
        duty = on.mean()
        assert duty == pytest.approx(0.1, abs=0.02)
        assert np.median(p[on]) == pytest.approx(-30, abs=1.0)
    finally:
        a.close()


@needs_sim
def test_out_of_range_iq_is_error(analyzer):
    with pytest.raises(InstrumentError, match="ParamOutRange"):
        analyzer.capture_iq(10e9, 1e6, 1000)


@needs_sim
def test_worker_sweep_loop(sim):
    """The instrument worker thread runs the HAROGIC driver's sweep loop like any analyzer's."""
    import threading
    from rfbench.core.worker import InstrumentWorker
    a = HarogicAnalyzer()
    w = InstrumentWorker("harogic", default_timeout_s=10)
    traces, errors, done = [], [], threading.Event()

    def got(t):
        traces.append(t)
        if len(traces) >= 3:
            done.set()

    try:
        w.call_sync(a.open)
        w.call_sync(a.configure, AnalyzerSettings(center_hz=2.4e9, span_hz=10e6, rbw_hz=30e3))
        w.start_loop(a.sweep, got, errors.append)
        assert done.wait(10), errors
        w.stop_loop()
        c = w.call_sync(a.capture_iq, 2.4e9, 1e6, 4096)  # IQ between sweeps, then sweeping again
        assert len(c) == 4096
        assert w.call_sync(a.sweep).max_dbm.max() == pytest.approx(-55, abs=0.5)
    finally:
        w.call_sync(a.close)
        w.shutdown()
    assert not errors and all(t.max_dbm.max() == pytest.approx(-55, abs=0.5) for t in traces)


@needs_sim
def test_wrapper_sizes_against_header(sim):
    """Which of HAROGIC's analyzer wrapper structures differ from the header (the simulator knows sizeof)."""
    h = hsdk.load()
    lib = ctypes.CDLL(str(Path(SIM_DIR) / "htraapi" / "libhtraapi.so"))
    lib.htrasim_struct_size.argtypes = [ctypes.c_char_p]
    short = {}
    for name in ("BootProfile_TypeDef", "BootInfo_TypeDef", "DeviceInfo_TypeDef", "DeviceState_TypeDef",
                 "SWP_Profile_TypeDef", "SWP_TraceInfo_TypeDef", "MeasAuxInfo_TypeDef", "IQS_Profile_TypeDef",
                 "IQS_StreamInfo_TypeDef", "TriggerInfo_TypeDef"):
        c = lib.htrasim_struct_size(name.encode())
        if ctypes.sizeof(getattr(h, name)) != c:
            short[name] = c
    # the two RF Bench works around; anything else is new and needs looking at
    assert set(short) <= {"MeasAuxInfo_TypeDef", "DeviceState_TypeDef"}, short
    assert ctypes.sizeof(hsdk.meas_aux_info(h)) >= short.get("MeasAuxInfo_TypeDef", 0)
    assert ctypes.sizeof(hsdk.device_state(h)) >= short.get("DeviceState_TypeDef", 0)
