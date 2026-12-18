import asyncio
import time

import numpy as np
import pytest

from rfbench.core import AnalyzerController, GeneratorController
from rfbench.core.sweep import (
    SweepPlan, SweepRunner, SweepStep, analyzer_peak_measure, load_list_csv, parse_list_text,
)
from rfbench.instruments.sim import SimAnalyzer


# ---- plans -----------------------------------------------------------------------------

def test_linear_points_and_step():
    p = SweepPlan.frequency(900e6, 930e6, points=7, level_dbm=-20, dwell_s=0.5)
    assert [s.frequency_hz for s in p.steps] == pytest.approx(np.linspace(900e6, 930e6, 7))
    p = SweepPlan.frequency(900e6, 930e6, step_hz=5e6)
    assert len(p.steps) == 7 and p.steps[-1].frequency_hz == pytest.approx(930e6)
    p = SweepPlan.frequency(930e6, 900e6, step_hz=10e6)  # downward start/stop
    assert [s.frequency_hz for s in p.steps] == pytest.approx([930e6, 920e6, 910e6, 900e6])


def test_log_spacing():
    p = SweepPlan.frequency(100e6, 1e9, points=3, spacing="log")
    assert [s.frequency_hz for s in p.steps] == pytest.approx([100e6, 316.2278e6, 1e9], rel=1e-5)


def test_level_sweep():
    p = SweepPlan.level(1e9, -40, -10, 10)
    assert [s.level_dbm for s in p.steps] == [-40, -30, -20, -10]
    assert {s.frequency_hz for s in p.steps} == {1e9}


def test_directions_and_duration():
    p = SweepPlan.frequency(1e9, 4e9, points=4, dwell_s=0.25, direction="up_down", repeat=2)
    assert p.pass_order() == [0, 1, 2, 3, 2, 1]
    assert p.pass_duration_s == pytest.approx(1.5)
    assert p.total_duration_s == pytest.approx(3.0)
    p.direction = "down"
    assert p.pass_order() == [3, 2, 1, 0]
    p.repeat = 0
    assert p.total_duration_s is None


def test_list_text_parsing():
    rows = parse_list_text("""frequency, level, dwell
        915M, -20, 0.5
        2.4 GHz            # level and dwell from defaults
        433.92MHz, -30dBm, 250ms
    """)
    assert rows == [(915e6, -20.0, 0.5), (2.4e9, None, None), (433.92e6, -30.0, 0.25)]
    p = SweepPlan.from_list(rows, level_dbm=-10, dwell_s=1.0)
    assert p.steps[1] == SweepStep(2.4e9, -10.0, 1.0)


def test_list_csv_file(tmp_path):
    f = tmp_path / "hops.csv"
    f.write_text("freq_hz,level_dbm,dwell_s\n100e6,-10,0.1\n200e6,-12,0.2\n", encoding="utf-8")
    assert load_list_csv(f) == [(100e6, -10.0, 0.1), (200e6, -12.0, 0.2)]


@pytest.mark.parametrize("kwargs", [dict(points=0), dict(step_hz=-1), dict(points=3, dwell_s=0.001),
                                    dict(points=3, spacing="log", direction="sideways")])
def test_invalid_plans(kwargs):
    with pytest.raises(ValueError):
        SweepPlan.frequency(1e9, 2e9, **kwargs)


def test_bad_list_line():
    with pytest.raises(ValueError, match="line 2"):
        parse_list_text("915M\nbanana")


def test_plan_round_trip_and_limits():
    p = SweepPlan.frequency(10e6, 7e9, points=5, level_dbm=15, repeat=0, direction="up_down")
    q = SweepPlan.from_dict(p.to_dict())
    assert q.steps == p.steps and q.repeat == 0 and q.direction == "up_down"
    problems = p.check_limits(30e6, 6e9, -120, 10)
    assert len(problems) == 2


# ---- running ---------------------------------------------------------------------------

@pytest.fixture
async def gen():
    sg = GeneratorController.from_address("sim-generator")
    async with sg:
        await sg.set_rf(True)
        yield sg


async def test_runs_all_steps_on_time(gen):
    plan = SweepPlan.frequency(900e6, 920e6, points=5, level_dbm=-25, dwell_s=0.05, repeat=2)
    seen = []
    t0 = time.monotonic()
    result = await SweepRunner(gen, plan, on_step=lambda r, n, total: seen.append((n, total))).run()
    elapsed = time.monotonic() - t0
    assert result.completed and not result.stopped
    assert [r.frequency_hz for r in result.records] == pytest.approx(list(np.linspace(900e6, 920e6, 5)) * 2)
    assert seen[-1] == (10, 10)
    assert elapsed == pytest.approx(plan.total_duration_s, abs=0.15)  # schedule does not drift
    assert result.max_late_ms < 50
    assert gen.driver.state.frequency_hz == pytest.approx(920e6)
    assert gen.driver.state.rf_on  # rf_off_at_end defaults to False


async def test_stop_and_rf_off_at_end(gen):
    plan = SweepPlan.frequency(1e9, 2e9, points=3, dwell_s=0.05, repeat=0, rf_off_at_end=True)
    runner = SweepRunner(gen, plan)
    task = asyncio.ensure_future(runner.run())
    await asyncio.sleep(0.3)
    assert runner.running
    runner.stop()
    result = await asyncio.wait_for(task, 2)
    assert result.stopped and not result.completed
    assert len(result.records) >= 4
    assert not gen.driver.state.rf_on


async def test_pause_does_not_consume_dwell(gen):
    plan = SweepPlan.frequency(1e9, 1.1e9, points=2, dwell_s=0.2)
    runner = SweepRunner(gen, plan)
    task = asyncio.ensure_future(runner.run())
    await asyncio.sleep(0.05)
    runner.pause()
    await asyncio.sleep(0.4)
    assert len(runner.result.records) == 1 and runner.paused
    runner.resume()
    result = await asyncio.wait_for(task, 2)
    assert result.completed and len(result.records) == 2
    assert result.records[1].planned_s == pytest.approx(0.2, abs=0.02)  # pause time excluded


async def test_measure_with_analyzer(gen, tmp_path):
    async with AnalyzerController(SimAnalyzer(seed=3, sweep_delay_s=0)) as sa:
        plan = SweepPlan.frequency(500e6, 1.5e9, points=3, level_dbm=-30, dwell_s=0.01)
        result = await SweepRunner(gen, plan, measure=analyzer_peak_measure(sa)).run()
    assert result.completed
    for r in result.records:
        assert r.measured_freq_hz == pytest.approx(r.frequency_hz, abs=2e3)
        assert r.measured_dbm == pytest.approx(-30, abs=0.7)
    text = result.save_csv(tmp_path / "s.csv").read_text()
    assert "gain_db" in text and text.count("\n") == 2 + 1 + 3
