"""Path loss corrections: parsing, interpolation, and application through the controllers."""

import json

import numpy as np
import pytest

from rfbench.core import AnalyzerController, GeneratorController, find_peaks
from rfbench.core.corrections import CorrectionTable, Corrections
from rfbench.core.session import SESSION_VERSION, AnalyzerEntry, GeneratorEntry, Session
from rfbench.instruments import AnalyzerSettings, DeviceAddress, Detector
from rfbench.instruments.base import Trace
from rfbench.instruments.sim import SimAnalyzer


def test_parse_csv_units_comments_and_header():
    t = CorrectionTable.parse("freq,loss\n# cable A\n100 MHz, 0.5\n1G; 1.5dB\n3e9\t3\n2.5 GHz 2.6\n")
    assert [p[0] for p in t.points] == [100e6, 1e9, 2.5e9, 3e9]  # sorted
    assert t.loss_db(1e9) == pytest.approx(1.5)
    assert t.loss_db(550e6) == pytest.approx(1.0)       # linear in frequency
    assert t.loss_db(10e6) == pytest.approx(0.5)        # held below the first point
    assert t.loss_db(6e9) == pytest.approx(3.0)         # held above the last point


def test_gain_header_negates():
    t = CorrectionTable.parse("frequency,gain\n1G, 20\n2G, 18")
    assert t.loss_db(1e9) == pytest.approx(-20)


def test_parse_errors():
    with pytest.raises(ValueError, match="line 2"):
        CorrectionTable.parse("1G, 1\nabc, 2")
    with pytest.raises(ValueError):
        CorrectionTable.parse("# nothing\n")


@pytest.mark.parametrize("fmt,s21", [("DB", "-3.0 10"), ("MA", "0.7079458 10"), ("RI", "0.7079458 0")])
def test_touchstone_s21(fmt, s21):
    text = (f"! cable\n# MHz S {fmt} R 50\n"
            f"1000 0.1 0 {s21} {s21} 0.1 0\n"
            f"2000 0.1 0 {s21} {s21} 0.1 0\n")
    t = CorrectionTable.parse_touchstone(text)
    assert t.points[0][0] == 1e9
    assert t.loss_db(1.5e9) == pytest.approx(3.0, abs=1e-3)


def test_tables_and_offset_add_up_and_can_be_disabled():
    c = Corrections(1.0, [CorrectionTable("a", [(1e9, 2.0)]), CorrectionTable("b", [(1e9, -10.0)], enabled=False)])
    assert c.at(1e9) == pytest.approx(3.0)
    c.tables[1].enabled = True
    assert c.at(1e9) == pytest.approx(-7.0)
    c.enabled = False
    assert not c.active and c.at(1e9) == 0
    trace = Trace(1e9, 1e6, np.zeros(3), np.full(3, -5.0))
    assert c.apply_trace(trace) is trace
    c.enabled = True
    out = c.apply_trace(trace)
    assert np.allclose(out.max_dbm, -7) and np.allclose(out.min_dbm, -12)
    assert np.allclose(trace.max_dbm, 0)  # input untouched


def test_round_trip_dict():
    c = Corrections(0.5, [CorrectionTable("cable", [(1e9, 1.2), (6e9, 3.4)], source="c.csv")])
    back = Corrections.from_dict(json.loads(json.dumps(c.to_dict())))
    assert back.at(3.5e9) == pytest.approx(c.at(3.5e9))
    assert back.tables[0].source == "c.csv"


@pytest.fixture
async def bench():
    sa = AnalyzerController(SimAnalyzer(seed=1, sweep_delay_s=0))
    sg = GeneratorController.from_address("sim-generator")
    async with sa, sg:
        yield sa, sg


async def test_generator_and_analyzer_corrections_cancel(bench):
    """A 6 dB pad after the generator and the same pad before the analyzer: DUT level = set level."""
    sa, sg = bench
    sg.corrections.offset_db = 6.0
    await sg.set_frequency(915e6)
    achieved = await sg.set_level(-30)
    assert achieved == pytest.approx(-30)
    assert sg.driver.state.level_dbm == pytest.approx(-24)  # instrument set 6 dB higher
    await sg.cw()
    await sg.set_rf(True)
    await sa.configure(AnalyzerSettings(center_hz=915e6, span_hz=2e6, rbw_hz=10e3, ref_level_dbm=0,
                                        detector=Detector.AVERAGE))
    raw = find_peaks(await sa.sweep(), 1)[0].level_dbm
    assert raw == pytest.approx(-24, abs=0.5)  # sim has no real pad: analyzer sees the instrument level
    sa.corrections.tables.append(CorrectionTable("pad", [(100e6, 6.0), (3e9, 6.0)]))
    peak = find_peaks(await sa.sweep(), 1)[0].level_dbm
    assert peak == pytest.approx(raw + 6, abs=0.3)


async def test_generator_relevels_when_frequency_changes(bench):
    _, sg = bench
    sg.corrections.tables.append(CorrectionTable("cable", [(1e9, 1.0), (2e9, 3.0)]))
    await sg.set_frequency(1e9)
    await sg.set_level(-20)
    assert sg.driver.state.level_dbm == pytest.approx(-19)
    await sg.set_frequency(2e9)
    assert sg.driver.state.level_dbm == pytest.approx(-17)
    assert sg.requested_level_dbm == pytest.approx(-20)


async def test_iq_capture_is_corrected(bench):
    sa, sg = bench
    await sg.set_frequency(915e6)
    await sg.set_level(-20)
    await sg.cw()
    await sg.set_rf(True)
    cap = await sa.capture_iq(915e6, 10e6, 20_000, ref_level_dbm=0)
    sa.corrections.offset_db = 10.0
    cap2 = await sa.capture_iq(915e6, 10e6, 20_000, ref_level_dbm=0)
    p1, p2 = (10 * np.log10(np.mean(np.abs(c.iq) ** 2)) for c in (cap, cap2))
    assert p2 - p1 == pytest.approx(10, abs=0.3)


def test_session_v2_round_trip_and_v1_compat(tmp_path):
    corr = Corrections(1.0, [CorrectionTable("cable", [(1e9, 2.0)])])
    s = Session([AnalyzerEntry(DeviceAddress("sim-analyzer"), corrections=corr, view={"display_range_db": 80})],
                [GeneratorEntry(DeviceAddress("sim-generator"), pulse={"on_s": 1e-6, "period_s": 1e-5,
                                                                       "enabled": True}, corrections=corr)])
    back = Session.load(s.save(tmp_path / "s.json"))
    assert back.analyzers[0].corrections.at(1e9) == pytest.approx(3.0)
    assert back.analyzers[0].view["display_range_db"] == 80
    assert back.generators[0].pulse["enabled"] is True
    assert json.loads((tmp_path / "s.json").read_text())["version"] == SESSION_VERSION == 2
    v1 = {"version": 1, "analyzers": [{"address": "sim-analyzer", "settings": {}}],
          "generators": [{"address": "sim-generator"}]}
    old = Session.from_dict(v1)
    assert not old.analyzers[0].corrections.active and old.generators[0].pulse is None


def test_headers_with_s21_and_units():
    t = CorrectionTable.parse("Freq (GHz), S21 (dB)\n1, -3\n2, -4.5")
    assert t.points == [(1e9, 3.0), (2e9, 4.5)]  # S21 header: gain, negated to loss
    t = CorrectionTable.parse("frequency [MHz]; loss\n100; 0.4\n1000; 1.3")
    assert t.loss_db(1e9) == pytest.approx(1.3) and t.points[0][0] == 100e6
    t = CorrectionTable.parse("Freq (GHz), loss\n1.5G, 2")  # an explicit unit wins over the header
    assert t.points[0][0] == 1.5e9
    with pytest.raises(ValueError, match="line 1"):
        CorrectionTable.parse("1G, abc")  # a broken first data line is an error, not a header
