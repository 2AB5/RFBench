"""Driver logic against fake vendor APIs (no DLL needed)."""

import numpy as np
import pytest

from rfbench.instruments import bb60, sm, vsg60
from rfbench.instruments.base import AnalyzerSettings, Detector, InstrumentError, SweepSpeed
from rfbench.sdk import SdkError
from rfbench.sdk import bb_api, sm_api
from rfbench.sdk.bb_api import TraceInfo
from rfbench.sdk.sm_api import SweepParameters


class Recorder:
    """Records method calls; individual methods can be overridden."""

    def __init__(self):
        self.calls = []
        self.lib = type("Lib", (), {"warning_hook": None})()

    def __getattr__(self, name):
        def method(*args):
            self.calls.append((name, args))
            return None
        return method

    def names(self):
        return [c[0] for c in self.calls]


class FakeVSG(Recorder):
    def __init__(self):
        super().__init__()
        self.rf = True  # the real VSG60 powers up with RF on
        self.freq, self.level, self.rate = 1e9, -10.0, 50e6

    def open(self, serial):
        self.calls.append(("open", (serial,)))
        return 7

    def set_rf_output(self, h, on):
        self.calls.append(("set_rf_output", (h, on)))
        self.rf = on

    def serial(self, h): return 4242
    def firmware(self, h): return 5
    def api_version(self): return "1.0.9"
    def get_frequency(self, h): return self.freq
    def get_level(self, h): return self.level
    def get_sample_rate(self, h): return self.rate

    def set_frequency(self, h, hz):
        self.calls.append(("set_frequency", (h, hz)))
        self.freq = hz

    def set_level(self, h, dbm):
        self.calls.append(("set_level", (h, dbm)))
        self.level = dbm

    def set_sample_rate(self, h, sr):
        self.calls.append(("set_sample_rate", (h, sr)))
        self.rate = sr


@pytest.fixture
def fake_vsg(monkeypatch):
    fake = FakeVSG()
    monkeypatch.setattr(vsg60.vsg, "api", fake)
    return fake


def test_vsg_opens_with_rf_off(fake_vsg):
    g = vsg60.VSG60Generator()
    info = g.open()
    assert info.serial == "4242" and info.model == "VSG60A"
    assert fake_vsg.rf is False
    assert fake_vsg.names()[:2] == ["open", "set_rf_output"]


def test_vsg_restarts_waveform_when_rf_turns_on(fake_vsg):
    g = vsg60.VSG60Generator()
    g.open()
    iq = np.exp(1j * np.linspace(0, 2 * np.pi, 100, endpoint=False)).astype(np.complex64)
    g.play_iq(iq, 10e6, "tone")
    assert "repeat_waveform" not in fake_vsg.names()  # RF off: nothing is played yet
    assert ("set_sample_rate", (7, 10e6)) in fake_vsg.calls
    g.set_rf_output(True)
    assert fake_vsg.names()[-1] == "repeat_waveform"
    g.output_cw()
    assert fake_vsg.names()[-1] == "output_cw"
    g.set_rf_output(False)
    g.set_rf_output(True)
    assert fake_vsg.names()[-1] == "output_cw"


def test_vsg_rejects_overrange_iq(fake_vsg):
    g = vsg60.VSG60Generator()
    g.open()
    with pytest.raises(InstrumentError):
        g.play_iq(np.array([1.5 + 0j], dtype=np.complex64), 1e6)


def test_vsg_clamps_frequency(fake_vsg):
    g = vsg60.VSG60Generator()
    g.open()
    assert g.set_frequency(10e9) == pytest.approx(6e9)


def test_vsg_close_turns_rf_off(fake_vsg):
    g = vsg60.VSG60Generator()
    g.open()
    g.set_rf_output(True)
    g.close()
    assert fake_vsg.rf is False and fake_vsg.names()[-1] == "close"


class FakeBB(Recorder):
    def open(self, serial):
        return 3

    def serial(self, h): return 1111
    def device_type(self, h): return bb_api.BB_DEVICE_BB60D
    def firmware(self, h): return 9
    def api_version(self): return "5.0.9"

    def query_trace_info(self, h):
        return TraceInfo(1001, 1e4, 995e6)

    def fetch_trace(self, h, n, want_min):
        return (np.zeros(n, np.float32) if want_min else None), np.full(n, -90, np.float32), bb_api.bbADCOverflow


def test_bb60_configure_sequence_and_sweep(monkeypatch):
    fake = FakeBB()
    monkeypatch.setattr(bb60.bb, "api", fake)
    a = bb60.BB60Analyzer()
    assert a.open().model == "BB60D"
    s = a.configure(AnalyzerSettings(center_hz=1e9, span_hz=10e6, rbw_hz=10e3, detector=Detector.AVERAGE))
    names = fake.names()
    assert names.index("configure_ref_level") < names.index("initiate")
    assert ("configure_gain_atten", (3, -1, -1)) in fake.calls
    assert s.center_hz == 1e9
    t = a.sweep()
    assert len(t) == 1001 and t.start_hz == 995e6 and t.overload and t.min_dbm is None


def test_bb60_wraps_sdk_errors(monkeypatch):
    fake = FakeBB()

    def boom(h):
        raise SdkError("BB60", "bbQueryTraceInfo", -15, "USB timeout", transient=True)

    fake.query_trace_info = boom
    monkeypatch.setattr(bb60.bb, "api", fake)
    a = bb60.BB60Analyzer()
    a.open()
    with pytest.raises(InstrumentError) as e:
        a.configure(AnalyzerSettings())
    assert e.value.transient


class FakeSM(Recorder):
    def open(self, serial):
        self.calls.append(("open", (serial,)))
        return 5

    def open_networked(self, ip, port, nic):
        self.calls.append(("open_networked", (ip, port, nic)))
        return 6

    def device_info(self, h): return (sm_api.smDeviceTypeSM435B, 2222)
    def has_if_output(self, h): return False
    def firmware(self, h): return "8.6.2"
    def api_version(self): return "2.3.7"

    def configure(self, h, mode):
        self.calls.append(("configure", (h, mode)))
        return 0

    def sweep_parameters(self, h):
        return SweepParameters(30e3, 30e3, 27.5e9, 1e4, 501)

    def get_sweep(self, h, n, want_min):
        return None, np.full(n, -95, np.float32), 1_700_000_000_000_000_000, 0


def test_sm435b_caps_and_fast_sweep_rules(monkeypatch):
    fake = FakeSM()
    monkeypatch.setattr(sm.sm, "api", fake)
    a = sm.SMAnalyzer()
    info = a.open()
    assert info.model == "SM435B"
    assert a.capabilities.max_freq_hz == pytest.approx(sm_api.SM435_MAX_FREQ)
    s = a.configure(AnalyzerSettings(center_hz=28e9, span_hz=100e6, rbw_hz=10e3, sweep_speed=SweepSpeed.FAST,
                                     atten_db=12))
    assert s.sweep_speed == SweepSpeed.AUTO  # fast needs RBW >= 30 kHz
    assert ("set_attenuator", (5, 2)) in fake.calls  # 10 dB is the nearest 5 dB step
    t = a.sweep()
    assert t.start_hz == 27.5e9 and len(t) == 501 and t.timestamp == pytest.approx(1.7e9)


def test_sm_networked_open(monkeypatch):
    from rfbench.instruments.base import DeviceAddress
    fake = FakeSM()
    monkeypatch.setattr(sm.sm, "api", fake)
    a = sm.SMAnalyzer(DeviceAddress("sm", host="192.168.2.10", label="192.168.2.2"))
    a.open()
    assert ("open_networked", ("192.168.2.10", sm_api.SM_DEFAULT_PORT, "192.168.2.2")) in fake.calls
