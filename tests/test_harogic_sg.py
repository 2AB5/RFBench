"""HAROGIC signal generator driver (H2 API).

The first tests need nothing. The rest run against the simulated H2 device (tests/harogic_sim),
through HAROGIC's own h2_api.py, when RFBENCH_HAROGIC_DIR points at a build that includes it;
otherwise they are skipped.
"""

from __future__ import annotations

import ctypes
import os
import shutil
from pathlib import Path

import numpy as np
import pytest

from rfbench.instruments import registry
from rfbench.instruments.base import InstrumentError
from rfbench.instruments.harogic_sg import FULL_SCALE, MIN_WAVEFORM_POINTS, HarogicGenerator, waveform_to_int16
from rfbench.sdk import SdkError, SdkNotFoundError
from rfbench.sdk import harogic as hsdk

SIM_DIR = os.environ.get(hsdk.HAROGIC_DIR_ENV, "")
SIM_LIB = Path(SIM_DIR) / "api" / "libh2api.so" if SIM_DIR else None
HAVE_SIM = bool(SIM_LIB) and SIM_LIB.exists() and (Path(SIM_DIR) / "h2_api.py").exists()
needs_sim = pytest.mark.skipif(not HAVE_SIM, reason="set RFBENCH_HAROGIC_DIR to a tests/harogic_sim build with H2")

TX_CW, TX_PLAYBACK = 0, 2


# ---- no SDK needed ------------------------------------------------------------------------

def test_waveform_scaling_and_minimum_length():
    iq = np.array([1, 1j, -1, -0.5j], dtype=np.complex64)
    data = waveform_to_int16(iq)
    points = len(data) // 2
    assert points >= MIN_WAVEFORM_POINTS and points % len(iq) == 0  # whole copies: seamless loop
    assert list(data[:8]) == [FULL_SCALE, 0, 0, FULL_SCALE, -FULL_SCALE, 0, 0, -16384]  # -0.5 rounds to -16383.5 -> -16384
    long = np.full(MIN_WAVEFORM_POINTS + 3, 0.25, dtype=np.complex64)
    assert len(waveform_to_int16(long)) == 2 * len(long)  # long enough: not repeated


def test_h2_status_handling():
    warnings: list[str] = []
    assert hsdk.h2_check("tx_config_ffm", 98, warnings) == 98
    assert warnings == ["tx_config_ffm: WARNING_PARAMOUTRANGE (clamped)"]
    with pytest.raises(SdkError) as e:
        hsdk.h2_check("device_open_usb", -1)
    assert not e.value.transient and "BUS_OPEN_FAILED" in str(e.value)
    with pytest.raises(SdkError) as e:
        hsdk.h2_check("channel_start", -8)
    assert e.value.transient


def test_missing_h2_wrapper_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(hsdk, "candidate_dirs", lambda: [tmp_path])
    monkeypatch.setattr(hsdk, "_h2_module", None)
    with pytest.raises(SdkNotFoundError, match="h2_api.py not found"):
        hsdk.load_h2()
    result = registry.discover(include_sim=False, drivers=("harogic-sg",))
    assert result.devices == [] and "not found" in result.problems["harogic-sg"]


def test_registry():
    assert "harogic-sg" in registry.HARDWARE_DRIVERS
    assert isinstance(registry.create("h2:1"), HarogicGenerator)
    assert registry.create("harogic-sg@192.168.1.100").address.host == "192.168.1.100"


# ---- simulated device ---------------------------------------------------------------------

class RfPort:
    """What the simulated generator's RF connector carries (h2sim_output)."""

    def __init__(self, gen: HarogicGenerator):
        self.gen = gen
        h = hsdk.load_h2()
        self.lib = ctypes.CDLL(str(SIM_LIB))
        self.lib.h2sim_output.argtypes = [ctypes.POINTER(h.channel), ctypes.POINTER(ctypes.c_double),
                                          ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_uint8),
                                          ctypes.POINTER(ctypes.POINTER(ctypes.c_int16)),
                                          ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_double),
                                          ctypes.POINTER(ctypes.c_uint8)]

    def read(self) -> dict:
        fc, lv, md, n, sr, mod = (ctypes.c_double(), ctypes.c_float(), ctypes.c_uint8(), ctypes.c_uint32(),
                                  ctypes.c_double(), ctypes.c_uint8())
        iq = ctypes.POINTER(ctypes.c_int16)()
        on = self.lib.h2sim_output(ctypes.pointer(self.gen._ch[0]), ctypes.byref(fc), ctypes.byref(lv),
                                   ctypes.byref(md), ctypes.byref(iq), ctypes.byref(n), ctypes.byref(sr),
                                   ctypes.byref(mod))
        wave = np.ctypeslib.as_array(iq, shape=(2 * n.value,)).copy() if n.value else None
        return {"on": on == 1, "fc": fc.value, "level": lv.value, "mode": md.value, "points": n.value,
                "srate": sr.value, "mod": mod.value, "wave": wave}


@pytest.fixture
def sim(monkeypatch):
    for k in list(os.environ):
        if k.startswith("H2_SIM_"):
            monkeypatch.delenv(k)
    hsdk._reset_for_tests()
    yield monkeypatch
    hsdk._reset_for_tests()


@pytest.fixture
def gen(sim):
    g = HarogicGenerator()
    g.open()
    yield g
    g.close()


@needs_sim
def test_wrapper_matches_header(sim):
    """HAROGIC's h2_api.py declares every structure with the header's size."""
    h = hsdk.load_h2()
    lib = ctypes.CDLL(str(SIM_LIB))
    lib.h2sim_struct_size.argtypes = [ctypes.c_char_p]
    for name in ("eth_setting", "gnss_setting", "gnss_data", "device_info", "option", "channel", "stream_trigger",
                 "device_trigger_out", "tx_stream", "tx_channel_capabilities", "aux_data"):
        assert ctypes.sizeof(getattr(h, name)) == lib.h2sim_struct_size(name.encode()), name


@needs_sim
def test_discover_and_open(sim):
    sim.setenv("H2_SIM_DEVICES", "2")
    sim.setenv("H2_SIM_MODEL", "SGX-60")
    found = registry.discover(include_sim=False, drivers=("harogic-sg",))
    assert [str(d.address) for d in found.devices] == ["harogic-sg:0", "harogic-sg:1"]
    assert found.devices[1].model == "SGX-60" and found.problems == {}
    g = registry.create("harogic-sg:1")
    info = g.open()
    try:
        assert info.vendor == "HAROGIC" and info.api_version == "2.1.43" and info.extra["experimental"]
        assert info.serial.endswith("01") and info.firmware == "MCU 1.2.3 / FPGA 2.3.4"
        assert g.capabilities.model == "HAROGIC SGX-60" and g.capabilities.has_iq
        assert g.diagnostics()["temperature_c"] == pytest.approx(41.5)
    finally:
        g.close()


@needs_sim
def test_open_failures(sim):
    with pytest.raises(InstrumentError, match="not found"):
        registry.create("harogic-sg:3").open()
    sim.setenv("H2_SIM_OPEN_ERROR", "-1")
    g = HarogicGenerator()
    with pytest.raises(InstrumentError, match="BUS_OPEN_FAILED"):
        g.open()
    assert not g.is_open


@needs_sim
def test_ethernet_open(sim):
    g = registry.create("harogic-sg@192.168.1.100")
    g.open()
    try:
        assert g.info.address.host == "192.168.1.100"
    finally:
        g.close()
    with pytest.raises(InstrumentError, match="IPv4"):
        registry.create("harogic-sg@sg.local").open()


@needs_sim
def test_capabilities_from_device(sim):
    sim.setenv("H2_SIM_MAX_HZ", "3e9")
    sim.setenv("H2_SIM_MAX_DBM", "5")
    sim.setenv("H2_SIM_MAX_SRATE", "50e6")
    g = HarogicGenerator()
    g.open()
    try:
        c = g.capabilities
        assert (c.max_freq_hz, c.max_level_dbm, c.max_sample_rate_hz) == (3e9, 5.0, 50e6)
        assert g.set_frequency(10e9) == 3e9 and g.set_level(20) == 5.0
    finally:
        g.close()


@needs_sim
def test_rf_off_until_switched_on(gen):
    port = RfPort(gen)
    assert not gen.state.rf_on and not port.read()["on"]
    gen.set_frequency(2.4e9)
    gen.set_level(-20)
    assert not port.read()["on"]
    gen.set_rf_output(True)
    out = port.read()
    assert out["on"] and out["mode"] == TX_CW and out["fc"] == 2.4e9 and out["level"] == -20
    gen.set_rf_output(False)
    assert not port.read()["on"] and not gen.state.rf_on


@needs_sim
def test_changes_while_on_take_effect(gen):
    """Settings apply at channel_start (HAROGIC's reconfigure example); the driver restarts."""
    port = RfPort(gen)
    gen.set_rf_output(True)
    gen.set_frequency(915e6)
    assert port.read()["fc"] == 915e6
    gen.set_level(-42.5)
    out = port.read()
    assert out["on"] and out["level"] == -42.5 and gen.state.level_dbm == -42.5


@needs_sim
def test_iq_playback(gen):
    port = RfPort(gen)
    n = 1000
    iq = (0.5 * np.exp(2j * np.pi * np.arange(n) / 100)).astype(np.complex64)
    gen.play_iq(iq, 10e6, "tone")
    assert not port.read()["on"]  # RF still off
    gen.set_rf_output(True)
    out = port.read()
    assert out["on"] and out["mode"] == TX_PLAYBACK and out["mod"] == 1 and out["srate"] == 10e6
    assert out["points"] % n == 0 and out["points"] >= MIN_WAVEFORM_POINTS
    wave = out["wave"]
    got = (wave[0::2] + 1j * wave[1::2]) / FULL_SCALE
    assert np.max(np.abs(got[:n] - iq)) < 1e-4 and np.max(np.abs(got[n:2 * n] - iq)) < 1e-4
    assert gen.state.mode == "iq" and gen.state.waveform_samples == n
    # a second waveform replaces the first (the device memory is cleared)
    gen.play_iq(np.ones(MIN_WAVEFORM_POINTS, dtype=np.complex64) * 0.1, 125e6, "dc")
    out = port.read()
    assert out["points"] == MIN_WAVEFORM_POINTS and out["srate"] == 125e6
    lib = ctypes.CDLL(str(SIM_LIB))
    assert lib.h2sim_waveform_count(ctypes.byref(gen._dev)) == 1
    gen.output_cw()
    out = port.read()
    assert out["on"] and out["mode"] == TX_CW and out["mod"] == 0


@needs_sim
def test_iq_rejects_bad_waveforms(gen):
    with pytest.raises(InstrumentError, match="<= 1.0"):
        gen.play_iq(np.array([2.0], dtype=np.complex64), 1e6)
    with pytest.raises(InstrumentError, match="non-empty"):
        gen.play_iq(np.array([], dtype=np.complex64), 1e6)
    gen.play_iq(np.ones(10, dtype=np.complex64), 1e12)
    assert gen.state.sample_rate_hz == gen.capabilities.max_sample_rate_hz


@needs_sim
def test_stop_turns_output_off(gen):
    port = RfPort(gen)
    gen.set_rf_output(True)
    gen.stop()
    assert not port.read()["on"]


@needs_sim
def test_library_installed_elsewhere(sim, tmp_path):
    """A wrapper with the library in another folder (as after HAROGIC's install script) still loads."""
    if os.name == "nt":
        pytest.skip("Linux layout")
    wrapper_dir = tmp_path / "harogic"
    libdir = tmp_path / "lib"
    wrapper_dir.mkdir()
    libdir.mkdir()
    shutil.copy(Path(SIM_DIR) / "h2_api.py", wrapper_dir)
    os.symlink(SIM_LIB.resolve(), libdir / "libh2api.so.2.1.43")  # versioned name only
    sim.setattr(hsdk, "candidate_dirs", lambda: [wrapper_dir])
    sim.setattr(hsdk, "_h2_linux_libdir", lambda _d: libdir)
    mod = hsdk.load_h2()
    assert hsdk.h2_version(mod) == "2.1.43"
    g = HarogicGenerator()
    g.open()
    g.close()


@needs_sim
def test_worker_drives_generator(sim):
    from rfbench.core.worker import InstrumentWorker
    g = HarogicGenerator()
    w = InstrumentWorker("harogic-sg", default_timeout_s=10)
    try:
        w.call_sync(g.open)
        w.call_sync(g.set_frequency, 1.5e9)
        w.call_sync(g.set_rf_output, True)
        assert RfPort(g).read()["fc"] == 1.5e9
    finally:
        w.call_sync(g.close)
        w.shutdown()
