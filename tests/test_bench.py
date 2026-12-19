"""Step editor schema, operator prompts, run history and mixer mode."""

import json

import numpy as np
import pytest

from rfbench.core import GeneratorController, seqedit, testseq
from rfbench.core.corrections import Corrections
from rfbench.core.history import ResultsStore, export_csv, safe_name, yield_stats
from rfbench.core.mixer import MixerConfig, Upconverter, plan
from rfbench.core.waveforms import WaveformSpec


# ---- step editor schema ---------------------------------------------------------------------

def test_every_default_step_validates_and_summarises():
    steps = [seqedit.new_step(k) for k in seqedit.DEFAULTS]
    testseq.validate({"steps": steps})
    for s in steps:
        assert seqedit.summary(s)
        assert seqedit.fields_for(s)


def test_get_set_paths_and_unknown_keys_kept():
    s = {"generator": {"frequency": "1G", "waveform": {"kind": "qam"}}, "name": "x"}
    seqedit.set_value(s, "generator.level", "-20")
    assert s["generator"]["level"] == -20 and isinstance(s["generator"]["level"], int)
    seqedit.set_value(s, "generator.frequency", "2.4G")
    assert s["generator"]["frequency"] == "2.4G"
    seqedit.set_value(s, "generator.pulse", "on")
    assert seqedit.get(s, "generator.pulse") == "on"
    assert "generator.pulse.on" in [f.path for f in seqedit.fields_for(s)]
    seqedit.set_value(s, "generator.pulse.on", "5us")
    assert s["generator"]["pulse"]["on"] == "5us"
    seqedit.set_value(s, "generator.pulse", "off")
    assert s["generator"]["pulse"] is False and seqedit.get(s, "generator.pulse.on") == ""
    seqedit.set_value(s, "generator.rf", "on")
    assert s["generator"]["rf"] is True
    seqedit.set_value(s, "generator.rf", "")
    assert "rf" not in s["generator"]
    seqedit.set_value(s, "generator.level", "")
    assert "level" not in s["generator"]
    assert s["generator"]["waveform"] == {"kind": "qam"}  # untouched
    assert seqedit.summary(s).startswith("x — Generator · 2.4G")


def test_measure_fields_follow_the_measurement():
    s = seqedit.new_step("measure")
    paths = [f.path for f in seqedit.fields_for(s)]
    assert "span" in paths and "metric" not in paths
    s["measure"] = "pulse"
    paths = [f.path for f in seqedit.fields_for(s)]
    assert "metric" in paths and "span" not in paths and "duration" in paths


# ---- prompts and results --------------------------------------------------------------------

async def test_prompt_continue_and_abort():
    seq = {"name": "p", "steps": [{"prompt": "plug in"}, {"wait": "1ms"}]}
    seen = []

    async def yes(text):
        seen.append(text)
        return True

    res = await testseq.SequenceRunner(seq, on_prompt=yes, dut={"serial": "A1", "operator": ""}).run()
    assert seen == ["plug in"] and len(res.results) == 2 and not res.stopped
    assert res.dut == {"serial": "A1"}

    async def no(_):
        return False

    res = await testseq.SequenceRunner(seq, on_prompt=no).run()
    assert res.stopped and res.verdict == "STOPPED" and len(res.results) == 1
    res = await testseq.SequenceRunner({"steps": [{"prompt": "x"}]}).run()  # no operator: continue
    assert res.verdict == "PASS"


def _result(serial, verdict_ok, t, value=-20.0):
    r = testseq.SequenceResult("Check", started_at=t, finished_at=t + 1,
                               dut={"model": "LNA-1", "serial": serial, "operator": "AB"})
    r.results.append(testseq.StepResult(1, "Gain", "peak", value, "dB", 10, 30, verdict_ok))
    r.results.append(testseq.StepResult(2, "Wait", "wait"))
    return r


def test_result_round_trip_and_report_has_dut():
    r = _result("SN 7/1", True, 1.7e9)
    r.results[0].data = {"points": [(1e9, np.float64(-3.0)), (2e9, None)]}
    back = testseq.SequenceResult.from_dict(json.loads(json.dumps(r.to_dict())))
    assert back.verdict == "PASS" and back.dut["serial"] == "SN 7/1"
    assert back.results[0].data["points"][0] == [1e9, -3.0]
    assert "Device under test" in r.to_html() and "SN 7/1" in r.to_html()


def test_history_store_entries_yield_and_csv(tmp_path):
    store = ResultsStore(tmp_path / "results")
    t0 = 1.75e9
    store.save(_result("U1", False, t0, 5.0), {"steps": [{"wait": "1ms"}]})
    store.save(_result("U1", True, t0 + 60, 21.0))
    p = store.save(_result("U2", True, t0 + 120, 22.0))
    store.save(_result("U3", False, t0 + 180, 40.0))
    stopped = _result("U4", True, t0 + 200)
    stopped.stopped = True
    store.save(stopped)
    assert p.with_suffix(".html").exists() and "_PASS" in p.name and p.parent.name.count("-") == 1
    (tmp_path / "results" / "junk").mkdir()
    (tmp_path / "results" / "junk" / "x.json").write_text("{not json")
    entries = store.entries()
    assert [e.serial for e in entries] == ["U4", "U3", "U2", "U1", "U1"]
    assert entries[0].verdict == "STOPPED"
    entries = entries[1:] + entries[:1]
    assert entries[0].failed == ["Gain"] and entries[0].load().results[0].value == 40.0
    st = yield_stats(entries)
    assert st["units"] == 3 and st["passed"] == 2 and st["stopped"] == 1 and st["runs"] == 5 and st["yield_pct"] == pytest.approx(66.67, abs=0.01)
    assert st["first_pass_pct"] == pytest.approx(33.33, abs=0.01)
    out = export_csv(entries, tmp_path / "h.csv").read_text().splitlines()
    assert out[0].endswith("Gain (dB)") and len(out) == 6
    assert safe_name(" a/b:c ") == "a-b-c" and safe_name("") == "unit"


# ---- mixer ----------------------------------------------------------------------------------

def test_mixer_plan_sidebands_and_tuning():
    p = plan(MixerConfig(if_hz=1e9), 12e9)
    assert (p.lo_hz, p.if_hz, p.image_hz, p.inverted) == (11e9, 1e9, 10e9, False)
    p = plan(MixerConfig(if_hz=1e9, sideband="lower", lo_multiplier=2), 12e9)
    assert (p.lo_hz, p.lo_set_hz, p.image_hz, p.inverted) == (13e9, 6.5e9, 14e9, True)
    p = plan(MixerConfig(tune="if", lo_hz=10e9), 10.3e9)
    assert p.if_hz == pytest.approx(300e6) and p.lo_hz == 10e9
    with pytest.raises(ValueError, match="not above"):
        plan(MixerConfig(tune="if", lo_hz=10e9), 9e9)


@pytest.fixture
async def gens():
    if_gen = GeneratorController.from_address("sim-generator")
    lo_gen = GeneratorController.from_address("sim-blx")
    async with if_gen, lo_gen:
        yield if_gen, lo_gen


async def test_upconverter_drives_both_generators(gens):
    if_gen, lo_gen = gens
    up = Upconverter(if_gen, lo_gen, MixerConfig(if_hz=1e9, sideband="lower", lo_level_dbm=13,
                                                 conversion_loss=Corrections(8.0)))
    await up.set_frequency(12e9)
    await up.set_level(-20)
    assert lo_gen.driver.state.frequency_hz == 13e9 and lo_gen.driver.state.level_dbm == 13
    assert if_gen.driver.state.frequency_hz == 1e9 and if_gen.driver.state.level_dbm == pytest.approx(-12)
    assert up.driver.state.frequency_hz == 12e9 and up.driver.state.level_dbm == -20
    wf = await up.play(WaveformSpec("chirp", 10e6, {"start_hz": 1e6, "stop_hz": 2e6, "period_s": 1e-4}))
    played = if_gen.waveform.iq
    np.testing.assert_allclose(played, np.conj(wf.iq), atol=1e-6)  # lower sideband: mirrored
    await up.set_rf(True)
    assert lo_gen.driver.state.rf_on and if_gen.driver.state.rf_on and up.driver.state.rf_on
    await up.set_pulse(1e-6, 10e-6)
    assert lo_gen.driver.state.pulse_enabled and not if_gen.driver.state.pulse_enabled  # BLX hw pulse
    with pytest.raises(ValueError, match="outside"):
        await up.set_frequency(45e9)
    assert up.rf_hz == 12e9  # unchanged after a refused plan
    res = await testseq.SequenceRunner({"steps": [{"generator": {"frequency": "10G", "level": -30, "rf": True}}]},
                                       generator=up).run()
    assert res.verdict == "PASS" and lo_gen.driver.state.frequency_hz == 11e9
    assert not lo_gen.driver.state.rf_on and not if_gen.driver.state.rf_on  # RF off at the end


def test_mixer_config_round_trip():
    c = MixerConfig(2e9, 9e9, "lower", "if", 7.0, 2, Corrections(6.5))
    back = MixerConfig.from_dict(json.loads(json.dumps(c.to_dict())))
    assert back.to_dict() == c.to_dict()
    g = object()
    with pytest.raises(ValueError, match="different"):
        Upconverter(g, g)


def test_pulse_off_to_on_with_enabled_false():
    s = {"generator": {"pulse": {"on": "5us", "period": "50us", "enabled": False}}}
    assert seqedit.get(s, "generator.pulse") == "off"
    seqedit.set_value(s, "generator.pulse", "on")
    assert seqedit.get(s, "generator.pulse") == "on" and s["generator"]["pulse"]["on"] == "5us"
