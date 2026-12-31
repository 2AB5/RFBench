"""End-to-end with simulated instruments: generator -> analyzer through the async controllers."""

import numpy as np
import pytest

from rfbench.core import AnalyzerController, GeneratorController, WaveformSpec, channel_power_dbm, find_peaks
from rfbench.instruments import AnalyzerSettings, Detector, create, discover
from rfbench.instruments.sim import SimAnalyzer


@pytest.fixture
async def bench():
    sa = AnalyzerController(SimAnalyzer(seed=1, sweep_delay_s=0))
    sg = GeneratorController.from_address("sim-generator")
    async with sa, sg:
        yield sa, sg


async def test_cw_loopback_level_and_frequency(bench):
    sa, sg = bench
    await sg.set_frequency(915e6)
    await sg.set_level(-30)
    await sg.cw()
    await sa.configure(AnalyzerSettings(center_hz=915e6, span_hz=2e6, rbw_hz=10e3, ref_level_dbm=0,
                                        detector=Detector.AVERAGE))
    t = await sa.sweep()
    assert not find_peaks(t, 1)[0].level_dbm > -60  # RF still off
    await sg.set_rf(True)
    peak = find_peaks(await sa.sweep(), 1)[0]
    assert peak.freq_hz == pytest.approx(915e6, abs=2e3)
    assert peak.level_dbm == pytest.approx(-30, abs=0.5)


async def test_average_level_reference_for_modulation(bench):
    sa, sg = bench
    await sg.set_frequency(2.45e9)
    await sg.set_rf(True)
    wf = await sg.play(WaveformSpec("qam", 8e6, {"order": 64, "symbol_rate": 2e6, "rolloff": 0.3}))
    achieved = await sg.set_level(-20, reference="average")
    assert achieved == pytest.approx(-20)
    assert sg.driver.state.level_dbm == pytest.approx(-20 + wf.papr_db)
    await sa.configure(AnalyzerSettings(center_hz=2.45e9, span_hz=10e6, rbw_hz=10e3, ref_level_dbm=0,
                                        detector=Detector.AVERAGE))
    cp = channel_power_dbm(await sa.sweep(), 2.45e9, 2e6 * 1.3)
    assert cp == pytest.approx(-20, abs=0.6)


async def test_overload_flag(bench):
    sa, sg = bench
    await sg.set_frequency(1e9)
    await sg.set_level(5)
    await sg.set_rf(True)
    await sa.configure(AnalyzerSettings(center_hz=1e9, span_hz=1e6, ref_level_dbm=-30))
    assert (await sa.sweep()).overload


async def test_update_keeps_other_settings(bench):
    sa, _ = bench
    await sa.configure(AnalyzerSettings(center_hz=1e9, span_hz=5e6, rbw_hz=3e3))
    s = await sa.update(center_hz=2e9)
    assert s.center_hz == 2e9 and s.span_hz == 5e6 and s.rbw_hz == 3e3


async def test_settings_are_clamped(bench):
    sa, _ = bench
    s = await sa.configure(AnalyzerSettings(center_hz=7e9, span_hz=100e6, rbw_hz=0.01))
    assert s.stop_hz <= 6.4e9 and s.rbw_hz >= 1.0


async def test_transient_sweep_errors_are_retried(bench):
    sa, _ = bench
    sa.driver.fail_next_sweeps = 2
    t = await sa.sweep()
    assert len(t) > 0


def test_registry_and_discovery():
    found = discover(include_sim=True)
    assert {d.address.driver for d in found.devices} >= {"sim-analyzer", "sim-generator"}
    assert set(found.problems) <= {"bb60", "sm", "harogic", "vsg60", "harogic-sg", "vaunix"}  # libraries absent on CI
    assert create("sim:generator").driver_name == "sim-generator"
    assert create("bb60d:123").address.serial == 123
    with pytest.raises(ValueError):
        create("nonsense")


async def test_state_is_json_serialisable(bench):
    import json
    from rfbench.core.export import to_jsonable
    sa, sg = bench
    await sg.play(WaveformSpec("fm", 1e6))
    json.dumps(to_jsonable({"a": sa.state(), "g": sg.state()}))


async def test_plain_cw_spec_uses_native_cw(bench):
    _, sg = bench
    await sg.play(WaveformSpec("qam", 8e6, {"order": 16}))
    assert sg.driver.state.mode == "iq"
    wf = await sg.play(WaveformSpec("cw", 10e6, {"offset_hz": 0}))
    assert sg.driver.state.mode == "cw" and sg.waveform is None and wf.papr_db == 0.0
    await sg.play(WaveformSpec("cw", 10e6, {"offset_hz": 100e3}))  # offset tone still needs IQ
    assert sg.driver.state.mode == "iq"
