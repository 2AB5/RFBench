"""Pulse modulation (hardware and IQ-gated) and the output preview model."""

import math

import numpy as np
import pytest

from rfbench.core import GeneratorController, WaveformSpec, build
from rfbench.core.output_model import describe
from rfbench.core.sweep import SweepPlan
from rfbench.core.waveforms import pulsed
from rfbench.instruments.base import GeneratorState
from rfbench.instruments.sim import SIM_BLX_CAPS, SIM_GENERATOR_CAPS, pulse_lines


def test_pulsed_cw_waveform():
    wf = pulsed(None, 10e-6, 100e-6)
    duty = np.mean(np.abs(wf.iq) > 0.5)
    assert duty == pytest.approx(0.1, rel=1e-3)
    assert wf.papr_db == pytest.approx(10.0, abs=0.05)
    assert wf.spec.params["period_s"] == pytest.approx(100e-6)


def test_pulsed_modulated_waveform_keeps_rate():
    base = build(WaveformSpec("qam", 10e6, {"order": 16, "symbol_rate": 1e6}))
    wf = pulsed(base, 50e-6, 200e-6)
    assert wf.sample_rate_hz == base.sample_rate_hz and len(wf) == 2000
    assert np.all(wf.iq[500:] == 0) and np.any(wf.iq[:500] != 0)


@pytest.mark.parametrize("on,period", [(0, 1e-3), (2e-3, 1e-3), (1e-9, 1e-6)])
def test_pulsed_rejects_bad_times(on, period):
    with pytest.raises(ValueError):
        pulsed(None, on, period)


def test_pulse_line_spectrum_conserves_average_power():
    f, p = pulse_lines(np.zeros(1), np.ones(1), 10e-6, 100e-6)
    assert p.sum() == pytest.approx(0.1, rel=0.03)  # duty cycle
    assert f[np.argmax(p)] == 0 and np.diff(np.unique(f))[0] == pytest.approx(10e3)


def test_describe_hardware_pulse():
    st = GeneratorState(frequency_hz=10e9, level_dbm=0.0, rf_on=True, pulse_enabled=True, pulse_on_s=1e-6,
                        pulse_period_s=4e-6, pulse_source="hardware")
    pv = describe(st, SIM_BLX_CAPS)
    m = {x.label: x.value for x in pv.metrics}
    assert m["Duty cycle"] == "25 %" and m["PRF"] == "250 kHz"
    assert m["Average power"] == f"{10 * math.log10(0.25):.2f} dBm"
    assert np.mean(pv.envelope) == pytest.approx(0.25, abs=0.01)
    assert len(pv.on_spans) >= 3 and pv.rf_carrier_hz * 1e-6 >= 10  # >= 10 cycles per pulse


def test_describe_iq_waveform_and_plan():
    wf = build(WaveformSpec("chirp", 10e6, {"start_hz": -1e6, "stop_hz": 1e6, "period_s": 1e-4}))
    st = GeneratorState(frequency_hz=2.4e9, level_dbm=-10, mode="iq", rf_on=False)
    plan = SweepPlan.frequency(2.4e9, 2.5e9, points=3, dwell_s=0.1)
    pv = describe(st, SIM_GENERATOR_CAPS, wf, plan=plan)
    f = pv.freq_hz[~np.isnan(pv.freq_hz)]
    assert f.min() == pytest.approx(2.399e9, abs=50e3) and f.max() == pytest.approx(2.401e9, abs=50e3)
    assert "OFF" in pv.notes[0]
    assert list(pv.plan_freq_hz[:3]) == pytest.approx([2.4e9, 2.45e9, 2.5e9])
    assert len(pv.t_s) <= 6000


def test_describe_cw():
    pv = describe(GeneratorState(level_dbm=-20, rf_on=True), SIM_GENERATOR_CAPS)
    assert pv.title.startswith("CW") and np.all(pv.envelope == 1)


async def test_controller_pulse_paths():
    async with GeneratorController.from_address("sim-generator") as vsg, \
            GeneratorController.from_address("sim-blx") as blx:
        await vsg.set_pulse(5e-6, 50e-6, True)
        assert vsg.driver.state.pulse_source == "iq" and vsg.waveform.papr_db == pytest.approx(10, abs=0.1)
        await vsg.set_pulse(5e-6, 50e-6, False)
        assert vsg.driver.state.mode == "cw" and vsg.waveform is None
        await blx.set_pulse(5e-6, 50e-6, True)
        assert blx.driver.state.pulse_source == "hardware" and blx.waveform is None
        assert await blx.set_level(-12.3) == pytest.approx(-12.5)
        with pytest.raises(Exception):
            await blx.play(WaveformSpec("qam", 10e6))


async def test_iq_pulse_on_a_chirp_keeps_the_pulse_period():
    from rfbench.core.controllers import GeneratorController
    from rfbench.core.waveforms import WaveformSpec
    from rfbench.instruments.sim import SimGenerator
    async with GeneratorController(SimGenerator()) as sg:
        await sg.play(WaveformSpec("chirp", 10e6, {"start_hz": -1e6, "stop_hz": 1e6, "period_s": 20e-6}))
        await sg.set_pulse(20e-6, 200e-6, True)
        st = sg.driver.state
        assert st.pulse_period_s == pytest.approx(200e-6) and st.pulse_on_s == pytest.approx(20e-6)
