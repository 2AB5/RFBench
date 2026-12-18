"""Test sequences and limit lines on the simulated bench."""

import json

import numpy as np
import pytest

from rfbench.core import testseq
from rfbench.core.controllers import AnalyzerController, GeneratorController
from rfbench.core.measurements import LimitLine, harmonics_from_trace
from rfbench.instruments.base import Trace
from rfbench.instruments.sim import BENCH, SimAnalyzer, SimGenerator


@pytest.fixture(autouse=True)
def clean_bench():
    BENCH.clear()
    yield
    BENCH.clear()


def _trace(levels, start=1e9, step=1e6):
    return Trace(start, step, np.asarray(levels, dtype=np.float32), rbw_hz=step)


def test_limit_lines():
    t = _trace([-50, -40, -20, -40, -50])
    r = LimitLine.flat(-30).check(t)
    assert not r.passed and r.margin_db == pytest.approx(-10) and r.worst_freq_hz == 1.002e9
    assert LimitLine.flat(-10).check(t).passed
    assert LimitLine.flat(-60, upper=False).check(t).passed
    mask = LimitLine.parse("1G, -45\n1.002G, -15\n1.004G, -45")
    assert mask.check(t).passed
    assert LimitLine.parse("-25").points[0][1] == -25
    assert LimitLine([(5e9, -10), (6e9, -10)]).check(t).passed  # outside the line: not checked


def test_harmonics_from_trace():
    lv = np.full(4001, -90.0)
    lv[1000], lv[2000], lv[3000] = -10, -40, -55
    hs = harmonics_from_trace(_trace(lv, 0, 1e6), 1e9, 3)
    assert [h.order for h in hs] == [1, 2, 3] and hs[1].dbc == pytest.approx(-30) and hs[2].dbc == pytest.approx(-45)


def test_validate_rejects_bad_steps():
    with pytest.raises(testseq.SequenceError):
        testseq.validate({"steps": []})
    with pytest.raises(testseq.SequenceError, match="unknown measurement"):
        testseq.validate({"steps": [{"measure": "magic"}]})
    with pytest.raises(testseq.SequenceError, match="exactly one"):
        testseq.validate({"steps": [{"wait": 1, "rf": True}]})
    testseq.validate(testseq.EXAMPLE)


async def test_example_sequence_passes_on_sim(tmp_path):
    sa = AnalyzerController(SimAnalyzer(seed=2, sweep_delay_s=0))
    sg = GeneratorController(SimGenerator())
    async with sa, sg:
        seen = []
        runner = testseq.SequenceRunner(testseq.EXAMPLE, analyzer=sa, generator=sg, on_result=seen.append)
        res = await runner.run()
        failed = [(r.name, r.value_text(), r.limits_text(), r.detail) for r in res.checks if not r.passed]
        assert res.error is None and not failed, failed
        assert res.verdict == "PASS" and len(seen) == len(testseq.EXAMPLE["steps"])
        assert not sg.driver.state.rf_on  # RF always off at the end
        duty = next(r for r in res.results if r.name == "Duty cycle")
        assert duty.value == pytest.approx(10.0, rel=0.03)
        sweep = next(r for r in res.results if r.kind == "sweep")
        assert len(sweep.data["points"]) == 11
        html = res.to_html()
        assert "PASS" in html and "data:image/png;base64" in html
        csv_text = res.save_csv(tmp_path / "r.csv").read_text()
        assert "Duty cycle" in csv_text and "PASS" in csv_text


async def test_failing_limit_and_missing_instrument():
    sa = AnalyzerController(SimAnalyzer(seed=2, sweep_delay_s=0))
    sg = GeneratorController(SimGenerator())
    seq = {"name": "x", "steps": [
        {"generator": {"frequency": "1G", "level": -20, "rf": True}},
        {"measure": "peak", "center": "1G", "span": "1M", "ref": 0, "min": -5},
    ]}
    async with sa, sg:
        res = await testseq.SequenceRunner(seq, analyzer=sa, generator=sg).run()
        assert res.verdict == "FAIL" and res.results[-1].passed is False
        res = await testseq.SequenceRunner(seq, analyzer=sa).run()
        assert res.verdict == "ERROR" and "needs a generator" in res.error


def test_units():
    assert testseq._num("915M", "Hz") == 915e6
    assert testseq._num("10us", "s") == pytest.approx(10e-6)
    assert testseq._num("-20 dBm", "dBm") == -20
    json.dumps(testseq.EXAMPLE)


async def test_pulse_shape_metrics_in_sequence():
    from rfbench.instruments.sim import SimBlxGenerator
    sa = AnalyzerController(SimAnalyzer(seed=4, sweep_delay_s=0))
    sg = GeneratorController(SimBlxGenerator())
    seq = {"name": "shape", "steps": [
        {"generator": {"frequency": "2G", "level": -10, "pulse": {"on": "20us", "period": "200us"}, "rf": True}},
        {"measure": "pulse", "metric": "overshoot", "center": "2G", "ref": 0, "max": 5},
        {"measure": "pulse", "metric": "droop", "center": "2G", "ref": 0, "min": -2, "max": 2},
        {"measure": "pulse", "metric": "freq_offset", "center": "2G", "ref": 0, "min": "-5k", "max": "5k"},
        {"measure": "pulse", "metric": "pri_std", "center": "2G", "ref": 0, "max": "100ns"},
    ]}
    async with sa, sg:
        res = await testseq.SequenceRunner(seq, analyzer=sa, generator=sg).run()
        assert res.verdict == "PASS", [(r.name, r.value_text(), r.detail) for r in res.results]
