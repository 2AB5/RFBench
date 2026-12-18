"""Remote bench: a real server (simulated instruments) on localhost, used through the normal controllers."""

import asyncio
import socket
import threading

import numpy as np
import pytest

from rfbench.core import AnalyzerController, GeneratorController, WaveformSpec, find_peaks
from rfbench.instruments import AnalyzerSettings, Detector
from rfbench.instruments.base import InstrumentError
from rfbench.instruments.sim import BENCH
from rfbench.remote import client, protocol, server

TOKEN = "test-token-123"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def bench_server():
    port = _free_port()
    ready = threading.Event()
    loop = asyncio.new_event_loop()
    holder = {}

    def run():
        asyncio.set_event_loop(loop)
        ev = asyncio.Event()

        async def main():
            holder["task"] = asyncio.ensure_future(server.serve("127.0.0.1", port, TOKEN, allow_sim=True, ready=ev))
            await ev.wait()
            ready.set()
            await holder["task"]

        try:
            loop.run_until_complete(main())
        except asyncio.CancelledError:
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert ready.wait(10)
    yield port
    loop.call_soon_threadsafe(holder["task"].cancel)
    t.join(5)


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setenv(client.TOKEN_ENV, TOKEN)


def test_protocol_round_trip():
    from rfbench.instruments.base import GeneratorState, Trace
    tr = Trace(1e9, 10.0, np.arange(5, dtype=np.float32), None, rbw_hz=3.0)
    msg = protocol.loads(protocol.dumps({"t": tr, "s": GeneratorState(level_dbm=-3), "a": np.ones(3, np.complex64)}))
    assert msg["t"].start_hz == 1e9 and msg["t"].max_dbm.dtype == np.float32 and list(msg["t"].max_dbm) == [0, 1, 2, 3, 4]
    assert msg["s"].level_dbm == -3 and msg["a"].dtype == np.complex64


def test_wrong_token_is_refused(bench_server):
    with pytest.raises(InstrumentError, match="access denied"):
        client.Session("127.0.0.1", bench_server, token="nope")


def test_discover(bench_server):
    result = client.discover("127.0.0.1", bench_server)
    drivers = {d.address.driver for d in result["devices"]}
    assert {"sim-analyzer", "sim-generator", "sim-blx"} <= drivers


async def test_remote_loopback(bench_server):
    BENCH.clear()
    base = f"remote@127.0.0.1:{bench_server}"
    async with AnalyzerController.from_address(f"{base}/sim-analyzer:SA1") as sa, \
            GeneratorController.from_address(f"{base}/sim-generator:SG1") as sg:
        assert sa.info.extra["remote_host"] == "127.0.0.1" and str(sa.address).startswith("remote@")
        await sg.set_frequency(915e6)
        assert await sg.set_level(-25) == pytest.approx(-25)
        await sg.set_rf(True)
        assert sg.driver.state.rf_on
        await sa.configure(AnalyzerSettings(center_hz=915e6, span_hz=2e6, rbw_hz=10e3, ref_level_dbm=0,
                                            detector=Detector.AVERAGE))
        peak = find_peaks(await sa.sweep(), 1)[0]
        assert peak.freq_hz == pytest.approx(915e6, abs=3e3) and peak.level_dbm == pytest.approx(-25, abs=0.7)
        wf = await sg.play(WaveformSpec("qam", 8e6, {"order": 16}))   # IQ travels over the network
        assert sg.driver.state.mode == "iq" and sg.driver.state.waveform_samples == len(wf)
        await sg.set_pulse(10e-6, 100e-6, True)
        assert sg.driver.state.pulse_enabled


async def test_remote_iq_capture(bench_server):
    from rfbench.core import pulse
    BENCH.clear()
    base = f"remote@127.0.0.1:{bench_server}"
    async with AnalyzerController.from_address(f"{base}/sim-analyzer:SA1") as sa, \
            GeneratorController.from_address(f"{base}/sim-blx:BLX1") as blx:
        assert sa.can_capture_iq
        await blx.set_frequency(1e9)
        await blx.set_level(-20)
        await blx.set_pulse(10e-6, 100e-6, True)
        await blx.set_rf(True)
        cap = await sa.capture_iq(1e9, 10e6, 200_000, ref_level_dbm=0)
        assert len(cap) == 200_000 and cap.iq.dtype == np.complex64
        assert pulse.analyze(cap).duty_cycle == pytest.approx(0.1, rel=0.05)
        await blx.set_rf(False)


async def test_remote_hw_pulse_and_list(bench_server):
    async with GeneratorController.from_address(f"remote@127.0.0.1:{bench_server}/sim-blx:BLX1") as blx:
        assert blx.capabilities.has_hw_pulse and blx.capabilities.hw_list_max_steps == 50
        await blx.set_pulse(5e-6, 50e-6, True)
        assert blx.driver.state.pulse_source == "hardware"
        await blx.run_hw_list([(1e9, -10.0), (2e9, None)], 0.02, repeat=True)
        await blx.stop_hw_list()


def test_disconnect_turns_rf_off(bench_server):
    s = client.Session("127.0.0.1", bench_server)
    opened = s.request("open", address="sim-generator:SG9")
    s.request("call", inst=opened["inst"], method="set_rf_output", args=[True], kwargs={})
    s.close()  # connection drops without closing the instrument
    for _ in range(50):
        if not any(e.rf_on for e in BENCH.snapshot()) and not BENCH._emitters:  # noqa: SLF001
            break
        threading.Event().wait(0.05)
    assert not BENCH._emitters  # noqa: SLF001 - generator released (closed) by the server


def test_instrument_is_exclusive(bench_server):
    a = client.Session("127.0.0.1", bench_server)
    b = client.Session("127.0.0.1", bench_server)
    try:
        a.request("open", address="sim-analyzer:EX1")
        with pytest.raises(InstrumentError, match="in use"):
            b.request("open", address="sim-analyzer:EX1")
    finally:
        a.close()
        b.close()


def test_unknown_method_refused(bench_server):
    s = client.Session("127.0.0.1", bench_server)
    try:
        inst = s.request("open", address="sim-analyzer:M1")["inst"]
        with pytest.raises(InstrumentError, match="not available remotely"):
            s.request("call", inst=inst, method="__class__", args=[], kwargs={})
    finally:
        s.close()
