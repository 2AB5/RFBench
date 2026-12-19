"""Test sequences: generator and analyzer steps, measurements with limits, and a report.

A sequence is a JSON file (or a Python dict)::

    {
      "name": "BLX pulse check",
      "steps": [
        {"generator": {"frequency": "2.4G", "level": -10, "pulse": {"on": "10us", "period": "100us"}, "rf": true}},
        {"wait": "200ms"},
        {"measure": "pulse", "name": "Duty cycle", "metric": "duty_cycle", "min": 9.5, "max": 10.5},
        {"measure": "peak", "name": "Output level", "center": "2.4G", "span": "1M", "min": -11, "max": -9},
        {"sweep": {"start": "900M", "stop": "930M", "points": 7, "level": -20},
         "name": "Flatness", "flatness_db": 1.0},
        {"prompt": "Move the cable to port B"},
        {"rf": false}
      ]
    }

Numbers can be written with units ("915M", "10us", "-20 dBm"). Every step may have a
``"name"``. Measurements with ``min``/``max`` pass or fail; without them they are recorded.
Duty cycle is in percent. A ``prompt`` step pauses for the operator (continue or abort).
The run always switches RF off at the end, also when it fails or is stopped.
"""

from __future__ import annotations

import asyncio
import base64
import csv
import html
import io
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..instruments.base import Detector
from ..units import format_freq, parse_value
from . import pulse as pulse_mod
from .measurements import (
    LimitLine, channel_power_dbm, find_peaks, harmonics_from_trace, level_at, noise_floor_dbm,
    occupied_bandwidth,
)
from .waveforms import WaveformSpec

log = logging.getLogger(__name__)

MEASUREMENTS = ("peak", "peak_freq", "level_at", "channel_power", "obw", "noise_floor", "harmonics",
                "pulse", "limit_line")
PULSE_METRICS = {"duty_cycle": "%", "width": "s", "period": "s", "prf": "Hz", "on_power": "dBm",
                 "average_power": "dBm", "peak_power": "dBm", "rise": "s", "fall": "s", "count": "",
                 "overshoot": "%", "droop": "%", "ripple": "%", "freq_offset": "Hz", "chirp_bw": "Hz",
                 "width_std": "s", "pri_std": "s"}


def _num(value: Any, unit: str = "") -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if unit == "s":
        t = text.lower().replace(" ", "")
        for suffix, scale in (("ns", 1e-9), ("us", 1e-6), ("µs", 1e-6), ("ms", 1e-3), ("s", 1.0)):
            if t.endswith(suffix):
                return float(t[: -len(suffix)]) * scale
        return float(t)
    if unit == "dBm":
        return float(text.lower().replace("dbm", "").replace("db", "").strip())
    return parse_value(text, unit or "Hz")


def _opt(d: dict, key: str, unit: str = "", default: Any = None) -> Any:
    return _num(d[key], unit) if key in d and d[key] is not None else default


@dataclass
class StepResult:
    index: int
    name: str
    kind: str
    value: float | None = None
    unit: str = ""
    low: float | None = None
    high: float | None = None
    #: True / False for checked measurements, None for actions and unchecked readings.
    passed: bool | None = None
    detail: str = ""
    #: Extra data for the report, e.g. a sweep's points.
    data: dict[str, Any] = field(default_factory=dict)
    elapsed_s: float = 0.0

    def value_text(self) -> str:
        return _fmt(self.value, self.unit)

    def limits_text(self) -> str:
        if self.low is None and self.high is None:
            return ""
        lo = _fmt(self.low, self.unit) if self.low is not None else "–∞"
        hi = _fmt(self.high, self.unit) if self.high is not None else "+∞"
        return f"{lo} … {hi}"


def _fmt(v: float | None, unit: str) -> str:
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "—"
    if unit == "Hz":
        return format_freq(v)
    if unit == "s":
        a = abs(v)
        for scale, u in ((1, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
            if a >= scale or u == "ns":
                return f"{v / scale:.4g} {u}"
    if unit == "%":
        return f"{v:.3f} %"
    if unit in ("dBm", "dB", "dBc"):
        return f"{v:.2f} {unit}"
    return f"{v:.6g}" + (f" {unit}" if unit else "")


@dataclass
class SequenceResult:
    name: str
    results: list[StepResult] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    stopped: bool = False
    instruments: dict[str, str] = field(default_factory=dict)
    #: Device under test: model, serial, operator, notes (all optional).
    dut: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "verdict": self.verdict, "started_at": self.started_at,
                "finished_at": self.finished_at, "error": self.error, "stopped": self.stopped,
                "instruments": self.instruments, "dut": self.dut,
                "results": [{"index": r.index, "name": r.name, "kind": r.kind, "value": r.value, "unit": r.unit,
                             "low": r.low, "high": r.high, "passed": r.passed, "detail": r.detail,
                             "elapsed_s": r.elapsed_s, "data": _jsonable(r.data)} for r in self.results]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SequenceResult":
        res = cls(d.get("name", "Test sequence"), started_at=float(d.get("started_at", 0.0)),
                  finished_at=d.get("finished_at"), error=d.get("error"), stopped=bool(d.get("stopped", False)),
                  instruments=dict(d.get("instruments") or {}), dut=dict(d.get("dut") or {}))
        for r in d.get("results", []):
            res.results.append(StepResult(int(r["index"]), r.get("name", ""), r.get("kind", ""), r.get("value"),
                                          r.get("unit", ""), r.get("low"), r.get("high"), r.get("passed"),
                                          r.get("detail", ""), dict(r.get("data") or {}),
                                          float(r.get("elapsed_s", 0.0))))
        return res

    @property
    def checks(self) -> list[StepResult]:
        return [r for r in self.results if r.passed is not None]

    @property
    def passed(self) -> bool:
        return self.error is None and not self.stopped and all(r.passed for r in self.checks)

    @property
    def verdict(self) -> str:
        if self.error:
            return "ERROR"
        if self.stopped:
            return "STOPPED"
        return "PASS" if self.passed else "FAIL"

    # -- reports ---------------------------------------------------------------------------
    def save_csv(self, path: str | Path) -> Path:
        path = Path(path)
        with path.open("w", newline="", encoding="utf-8") as fh:
            fh.write(f"# {self.name}: {self.verdict}\n# started {_stamp(self.started_at)}\n")
            for k, v in self.dut.items():
                if v:
                    fh.write(f"# {k}: {v}\n")
            for k, v in self.instruments.items():
                fh.write(f"# {k}: {v}\n")
            if self.error:
                fh.write(f"# error: {self.error}\n")
            w = csv.writer(fh)
            w.writerow(["step", "name", "kind", "value", "unit", "low", "high", "result", "detail"])
            for r in self.results:
                w.writerow([r.index, r.name, r.kind, "" if r.value is None else f"{r.value:.9g}", r.unit,
                            "" if r.low is None else r.low, "" if r.high is None else r.high,
                            {True: "PASS", False: "FAIL", None: ""}[r.passed], r.detail])
        return path

    def to_html(self) -> str:
        colour = {"PASS": "#1a7f37", "FAIL": "#cf222e"}.get(self.verdict, "#9a6700")
        rows = []
        for r in self.results:
            res = {True: '<td class="pass">PASS</td>', False: '<td class="fail">FAIL</td>',
                   None: "<td></td>"}[r.passed]
            rows.append(f"<tr><td>{r.index}</td><td>{html.escape(r.name)}</td><td>{html.escape(r.value_text())}"
                        f"</td><td>{html.escape(r.limits_text())}</td>{res}<td>{html.escape(r.detail)}</td></tr>")
        plots = "".join(_plot_html(r) for r in self.results if r.data.get("points"))
        inst = "".join(f"<tr><td>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>"
                       for k, v in self.instruments.items())
        dut_rows = "".join(f"<tr><td>{html.escape(k.capitalize())}</td><td>{html.escape(str(v))}</td></tr>"
                           for k, v in self.dut.items() if v)
        dut = f"<table><tr><th>Device under test</th><th></th></tr>{dut_rows}</table>" if dut_rows else ""
        err = f'<p class="fail">Error: {html.escape(self.error)}</p>' if self.error else ""
        dur = f"{(self.finished_at or time.time()) - self.started_at:.1f} s"
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(self.name)}</title>
<style>
body {{ font-family: Segoe UI, Helvetica, Arial, sans-serif; color: #1f2328; margin: 32px; font-size: 13px; }}
h1 {{ font-size: 20px; margin: 0 0 4px; }} .meta {{ color: #59636e; margin-bottom: 16px; }}
.verdict {{ display: inline-block; padding: 2px 10px; border-radius: 4px; color: white; background: {colour};
           font-weight: 600; }}
table {{ border-collapse: collapse; margin: 12px 0 20px; }}
th, td {{ border-bottom: 1px solid #d1d9e0; padding: 5px 12px 5px 0; text-align: left; vertical-align: top; }}
th {{ font-weight: 600; color: #59636e; }} .pass {{ color: #1a7f37; font-weight: 600; }}
.fail {{ color: #cf222e; font-weight: 600; }} img {{ max-width: 680px; }}
</style></head><body>
<h1>{html.escape(self.name)} &nbsp;<span class="verdict">{self.verdict}</span></h1>
<div class="meta">Started {_stamp(self.started_at)} · duration {dur} · RF Bench</div>{err}
{dut}<table><tr><th>Instrument</th><th></th></tr>{inst}</table>
<table><tr><th>#</th><th>Step</th><th>Value</th><th>Limits</th><th>Result</th><th>Detail</th></tr>
{''.join(rows)}</table>{plots}</body></html>"""

    def save_html(self, path: str | Path) -> Path:
        path = Path(path)
        path.write_text(self.to_html(), encoding="utf-8")
        return path


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, float) and not np.isfinite(obj):
        return None
    return obj


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def _plot_html(r: StepResult) -> str:
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib.figure import Figure
    except Exception:  # noqa: BLE001
        return ""
    pts = r.data["points"]
    f = np.array([p[0] for p in pts]) / 1e6
    y = np.array([np.nan if p[1] is None else p[1] for p in pts])
    fig = Figure(figsize=(6.8, 2.6), dpi=110)
    ax = fig.add_subplot(111)
    ax.plot(f, y, marker="o", color="#0969da", lw=1.5)
    for key in ("low", "high"):
        v = r.data.get(key)
        if v is not None:
            ax.axhline(v, color="#cf222e", lw=1, ls="--")
    ax.set_xlabel("Frequency (MHz)")
    ax.set_ylabel(r.data.get("ylabel", "dBm"))
    ax.grid(True, alpha=0.3)
    ax.set_title(r.name, fontsize=10)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return f'<p><img alt="{html.escape(r.name)}" src="data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}"></p>'


#: The key that identifies each kind of step.
STEP_KINDS = ("generator", "analyzer", "wait", "measure", "sweep", "rf", "prompt")


class SequenceError(ValueError):
    pass


def load(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    validate(data)
    return data


def validate(seq: dict) -> None:
    """Raise :class:`SequenceError` for steps that cannot run (before touching instruments)."""
    if not isinstance(seq, dict) or not isinstance(seq.get("steps"), list) or not seq["steps"]:
        raise SequenceError('a sequence needs a non-empty "steps" list')
    for i, step in enumerate(seq["steps"], 1):
        if not isinstance(step, dict):
            raise SequenceError(f"step {i}: must be an object")
        kinds = [k for k in STEP_KINDS if k in step]
        if len(kinds) != 1:
            raise SequenceError(f"step {i}: needs exactly one of {' / '.join(STEP_KINDS)}")
        if "measure" in step and step["measure"] not in MEASUREMENTS:
            raise SequenceError(f"step {i}: unknown measurement {step['measure']!r} (use {', '.join(MEASUREMENTS)})")
        if step.get("measure") == "pulse" and step.get("metric", "duty_cycle") not in PULSE_METRICS:
            raise SequenceError(f"step {i}: unknown pulse metric (use {', '.join(PULSE_METRICS)})")


class SequenceRunner:
    """Runs a sequence on an analyzer and/or generator controller."""

    def __init__(self, seq: dict, *, analyzer=None, generator=None,
                 on_result: Callable[[StepResult], None] | None = None,
                 on_trace: Callable[[Any], None] | None = None,
                 on_prompt: Callable[[str], Any] | None = None,
                 dut: dict[str, str] | None = None):
        """``on_prompt(text)`` is awaited for ``prompt`` steps and returns True to continue,
        False to stop. Without it, prompts are logged and the run continues."""
        validate(seq)
        self.seq = seq
        self.sa = analyzer
        self.sg = generator
        self.on_result = on_result
        self.on_trace = on_trace
        self.on_prompt = on_prompt
        self._stop = asyncio.Event()
        self.result = SequenceResult(seq.get("name", "Test sequence"), dut={k: v for k, v in (dut or {}).items() if v})
        self.last_trace = None

    def stop(self) -> None:
        self._stop.set()

    def _need(self, what: str):
        inst = self.sa if what == "analyzer" else self.sg
        if inst is None:
            raise SequenceError(f"this step needs a {what}: connect one and select it")
        return inst

    async def run(self) -> SequenceResult:
        r = self.result
        for label, inst in (("Analyzer", self.sa), ("Generator", self.sg)):
            if inst is not None:
                r.instruments[label] = f"{inst.title} ({inst.address})"
        try:
            for i, step in enumerate(self.seq["steps"], 1):
                if self._stop.is_set():
                    r.stopped = True
                    break
                t0 = time.monotonic()
                res = await self._step(i, step)
                res.elapsed_s = time.monotonic() - t0
                r.results.append(res)
                if self.on_result:
                    self.on_result(res)
        except asyncio.CancelledError:
            r.stopped = True
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("sequence step failed")
            r.error = str(exc) or type(exc).__name__
        finally:
            if self.sg is not None:
                try:
                    await self.sg.set_rf(False)
                except Exception:  # noqa: BLE001
                    log.exception("could not switch RF off after the sequence")
            r.finished_at = time.time()
        return r

    # -- steps -----------------------------------------------------------------------------
    async def _step(self, i: int, step: dict) -> StepResult:
        name = step.get("name", "")
        if "generator" in step:
            return await self._generator(i, name, step["generator"])
        if "rf" in step:
            await self._need("generator").set_rf(bool(step["rf"]))
            return StepResult(i, name or ("RF on" if step["rf"] else "RF off"), "rf")
        if "analyzer" in step:
            return await self._analyzer(i, name, step["analyzer"])
        if "prompt" in step:
            text = str(step["prompt"])
            ok = True
            if self.on_prompt is not None:
                ok = await self.on_prompt(text)
            else:
                log.info("Prompt (no operator, continuing): %s", text)
            if not ok:
                self._stop.set()
                self.result.stopped = True
            return StepResult(i, name or "Operator", "prompt", detail=f"{text} — {'continued' if ok else 'aborted'}")
        if "wait" in step:
            s = _num(step["wait"], "s")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=s)
            except asyncio.TimeoutError:
                pass
            return StepResult(i, name or f"Wait {_fmt(s, 's')}", "wait")
        if "sweep" in step:
            return await self._sweep(i, name, step)
        return await self._measure(i, name, step)

    async def _generator(self, i: int, name: str, g: dict) -> StepResult:
        sg = self._need("generator")
        parts = []
        if "frequency" in g:
            parts.append(format_freq(await sg.set_frequency(_num(g["frequency"], "Hz"))))
        if "level" in g:
            parts.append(f"{await sg.set_level(_num(g['level'], 'dBm')):.2f} dBm")
        if "waveform" in g:
            wf = await sg.play(WaveformSpec.from_dict(g["waveform"]))
            parts.append(wf.name)
        elif g.get("cw"):
            await sg.cw()
            parts.append("CW")
        if "pulse" in g:
            p = g["pulse"]
            if p is False or (isinstance(p, dict) and p.get("enabled") is False):
                await sg.set_pulse(sg.driver.state.pulse_on_s, sg.driver.state.pulse_period_s, False)
                parts.append("pulse off")
            else:
                on, per = _num(p["on"], "s"), _num(p["period"], "s")
                await sg.set_pulse(on, per, True)
                parts.append(f"pulse {_fmt(on, 's')} / {_fmt(per, 's')}")
        if "rf" in g:
            await sg.set_rf(bool(g["rf"]))
            parts.append("RF on" if g["rf"] else "RF off")
        return StepResult(i, name or "Generator", "generator", detail=", ".join(parts))

    async def _analyzer(self, i: int, name: str, a: dict) -> StepResult:
        sa = self._need("analyzer")
        changes: dict[str, Any] = {}
        for key, attr, unit in (("center", "center_hz", "Hz"), ("span", "span_hz", "Hz"), ("rbw", "rbw_hz", "Hz"),
                                ("vbw", "vbw_hz", "Hz"), ("ref", "ref_level_dbm", "dBm")):
            if key in a:
                changes[attr] = _num(a[key], unit)
        if "detector" in a:
            changes["detector"] = Detector(a["detector"])
        s = await sa.update(**changes)
        return StepResult(i, name or "Analyzer", "analyzer",
                          detail=f"{format_freq(s.center_hz)} ± {format_freq(s.span_hz / 2)}, RBW {format_freq(s.rbw_hz)}, "
                                 f"ref {s.ref_level_dbm:.0f} dBm")

    async def _trace(self, m: dict):
        sa = self._need("analyzer")
        changes: dict[str, Any] = {}
        for key, attr, unit in (("center", "center_hz", "Hz"), ("span", "span_hz", "Hz"), ("rbw", "rbw_hz", "Hz"),
                                ("ref", "ref_level_dbm", "dBm")):
            if key in m:
                changes[attr] = _num(m[key], unit)
        if changes:
            await sa.update(**changes)
        trace = None
        for _ in range(int(m.get("sweeps", 1))):
            trace = await sa.sweep()
        self.last_trace = trace
        if self.on_trace:
            self.on_trace(trace)
        return trace

    async def _measure(self, i: int, name: str, m: dict) -> StepResult:
        kind = m["measure"]
        low, high = _opt(m, "min", _unit_for(m)), _opt(m, "max", _unit_for(m))
        res = StepResult(i, name or kind.replace("_", " ").capitalize(), kind, low=low, high=high)
        if kind == "pulse":
            await self._pulse(res, m)
        else:
            trace = await self._trace(m)
            if kind == "peak":
                p = find_peaks(trace, 1)
                res.value, res.unit = (p[0].level_dbm if p else None), "dBm"
                res.detail = f"at {format_freq(p[0].freq_hz)}" if p else "no peak"
            elif kind == "peak_freq":
                p = find_peaks(trace, 1)
                res.value, res.unit = (p[0].freq_hz if p else None), "Hz"
                res.detail = f"{p[0].level_dbm:.2f} dBm" if p else "no peak"
            elif kind == "level_at":
                f = _num(m["frequency"], "Hz")
                res.value, res.unit, res.detail = level_at(trace, f), "dBm", f"at {format_freq(f)}"
            elif kind == "channel_power":
                bw = _num(m.get("bandwidth", "1M"), "Hz")
                c = _opt(m, "channel_center", "Hz", (trace.start_hz + trace.stop_hz) / 2)
                res.value, res.unit = channel_power_dbm(trace, c, bw), "dBm"
                res.detail = f"{format_freq(bw)} at {format_freq(c)}"
            elif kind == "obw":
                pct = float(m.get("percent", 99.0))
                bw, lo, hi = occupied_bandwidth(trace, pct)
                res.value, res.unit, res.detail = bw, "Hz", f"{pct:g} % from {format_freq(lo)} to {format_freq(hi)}"
            elif kind == "noise_floor":
                res.value, res.unit = noise_floor_dbm(trace), "dBm"
            elif kind == "harmonics":
                f0 = _num(m["fundamental"], "Hz")
                hs = harmonics_from_trace(trace, f0, int(m.get("count", 5)))
                worst = max((h.dbc for h in hs[1:]), default=None)
                res.value, res.unit = worst, "dBc"
                res.detail = ", ".join(f"H{h.order} {h.dbc:.1f} dBc" for h in hs[1:]) or "no harmonics in span"
                if high is None and "max_dbc" in m:
                    res.high = float(m["max_dbc"])
            elif kind == "limit_line":
                line = LimitLine(m["points"], upper=m.get("upper", True)) if "points" in m else \
                    LimitLine.flat(_num(m["level"], "dBm"), upper=m.get("upper", True))
                lr = line.check(trace)
                res.value, res.unit = lr.margin_db, "dB"
                res.low = 0.0
                res.detail = "within the line" if lr.passed else f"worst at {format_freq(lr.worst_freq_hz or 0)}"
        res.passed = _check(res.value, res.low, res.high)
        return res

    async def _pulse(self, res: StepResult, m: dict) -> None:
        sa = self._need("analyzer")
        center = _opt(m, "center", "Hz")
        if center is None:
            if self.sg is None:
                raise SequenceError('pulse measurement: give "center" or connect a generator')
            center = self.sg.driver.state.frequency_hz
        rate = _opt(m, "sample_rate", "Hz", 10e6)
        dur = _opt(m, "duration", "s", 5e-3)
        ref = _opt(m, "ref", "dBm", sa.settings.ref_level_dbm)
        cap = await sa.capture_iq(center, rate, int(min(dur * rate, 8_000_000)), ref_level_dbm=ref)
        cfg = pulse_mod.PulseSettings(
            threshold_db=float(m.get("threshold_db", -6.0)),
            threshold_dbm=_opt(m, "threshold_dbm", "dBm"),
            width_pct=float(m.get("width_pct", 50.0)), rise_low_pct=float(m.get("rise_low_pct", 10.0)),
            rise_high_pct=float(m.get("rise_high_pct", 90.0)), ignore_dropout_s=_opt(m, "ignore_dropout", "s", 0.0),
            min_width_s=_opt(m, "min_width", "s", 0.0), max_width_s=_opt(m, "max_width", "s", float("inf")))
        rep = pulse_mod.analyze(cap, settings=cfg)
        st = rep.stats()

        def mean(attr: str) -> float | None:
            return st[attr].mean if attr in st else None

        metric = m.get("metric", "duty_cycle")
        value = {
            "overshoot": mean("overshoot_pct"), "droop": mean("droop_pct"), "ripple": mean("ripple_pct"),
            "freq_offset": mean("freq_offset_hz"), "chirp_bw": mean("chirp_bw_hz"),
            "width_std": st["width_s"].std if "width_s" in st else None,
            "pri_std": st["pri_s"].std if "pri_s" in st else None,
            "duty_cycle": None if rep.duty_cycle is None else rep.duty_cycle * 100, "width": rep.width_s, "period": rep.period_s, "prf": rep.prf_hz,
            "on_power": rep.on_power_dbm, "average_power": rep.average_dbm, "peak_power": rep.peak_dbm,
            "rise": rep.rise_s, "fall": rep.fall_s, "count": float(rep.count),
        }[metric]
        res.value, res.unit = value, PULSE_METRICS[metric]
        res.detail = (f"{rep.count} pulses; width {_fmt(rep.width_s, 's')}, period {_fmt(rep.period_s, 's')}, "
                       f"on {_fmt(rep.on_power_dbm, 'dBm')}, average {_fmt(rep.average_dbm, 'dBm')}"
                       + (f"; {rep.modulation}" if rep.modulation else ""))

    async def _sweep(self, i: int, name: str, step: dict) -> StepResult:
        sa, sg = self._need("analyzer"), self._need("generator")
        sw = step["sweep"]
        start, stop = _num(sw["start"], "Hz"), _num(sw["stop"], "Hz")
        n = int(sw.get("points", 11))
        level = _num(sw.get("level", -20), "dBm")
        dwell = _num(sw.get("dwell", "50ms"), "s")
        freqs = np.linspace(start, stop, n) if n > 1 else np.array([start])
        span, rbw = _num(sw.get("span", "200k"), "Hz"), _num(sw.get("rbw", "3k"), "Hz")
        gain = step.get("measure", "level") == "gain"
        await sg.set_level(level)
        await sg.set_rf(True)
        pts: list[tuple[float, float | None]] = []
        for f in freqs:
            if self._stop.is_set():
                self.result.stopped = True
                break
            await sg.set_frequency(float(f))
            await asyncio.sleep(dwell)
            await sa.update(center_hz=float(f), span_hz=span, rbw_hz=rbw, ref_level_dbm=min(20.0, level + 10),
                            detector=Detector.AVERAGE)
            trace = await sa.sweep()
            if self.on_trace:
                self.on_trace(trace)
            p = find_peaks(trace, 1)
            v = (p[0].level_dbm - (level if gain else 0.0)) if p else None
            pts.append((float(f), v))
        values = np.array([v for _, v in pts if v is not None])
        unit = "dB" if gain else "dBm"
        res = StepResult(i, name or "Sweep", "sweep", unit=unit,
                         data={"points": pts, "ylabel": "Gain (dB)" if gain else "Level (dBm)"})
        if not len(values):
            res.passed, res.detail = False, "no signal found"
            return res
        lo, hi = _opt(step, "min", "dBm"), _opt(step, "max", "dBm")
        flat = _opt(step, "flatness_db", "dBm")
        spread = float(values.max() - values.min())
        res.detail = f"{len(values)} points, min {values.min():.2f}, max {values.max():.2f}, spread {spread:.2f} dB"
        if flat is not None:
            res.value, res.unit, res.low, res.high = spread, "dB", None, flat
            res.passed = spread <= flat and (lo is None or values.min() >= lo) and (hi is None or values.max() <= hi)
        else:
            res.value = float(values.min() if lo is not None else values.mean())
            res.low, res.high = lo, hi
            res.passed = None if lo is None and hi is None else bool(
                (lo is None or values.min() >= lo) and (hi is None or values.max() <= hi))
        res.data.update(low=lo, high=hi)
        return res


def _unit_for(m: dict) -> str:
    kind = m.get("measure")
    if kind in ("peak_freq", "obw"):
        return "Hz"
    if kind == "pulse":
        u = PULSE_METRICS.get(m.get("metric", "duty_cycle"), "")
        return {"": "x", "%": "x", "Hz": "Hz", "s": "s", "dBm": "dBm"}[u]
    return "dBm"


def _check(value: float | None, low: float | None, high: float | None) -> bool | None:
    if low is None and high is None:
        return None
    if value is None or not np.isfinite(value):
        return False
    return (low is None or value >= low) and (high is None or value <= high)


#: A sequence to start from (shown in the editor).
EXAMPLE: dict = {
    "name": "Generator check",
    "steps": [
        {"generator": {"frequency": "1G", "level": -20, "cw": True, "pulse": False, "rf": True},
         "name": "1 GHz, -20 dBm CW"},
        {"wait": "200ms"},
        {"measure": "peak", "name": "Output level", "center": "1G", "span": "1M", "rbw": "10k", "ref": 0,
         "min": -21, "max": -19},
        {"measure": "peak_freq", "name": "Frequency accuracy", "min": "999.99M", "max": "1000.01M"},
        {"measure": "harmonics", "name": "Harmonics", "center": "2.5G", "span": "4G", "rbw": "1M",
         "fundamental": "1G", "count": 3, "max_dbc": -20},
        {"sweep": {"start": "900M", "stop": "1.1G", "points": 11, "level": -20}, "name": "Level flatness",
         "flatness_db": 1.5},
        {"generator": {"frequency": "1G", "pulse": {"on": "10us", "period": "100us"}}, "name": "Pulse 10 %"},
        {"wait": "100ms"},
        {"measure": "pulse", "name": "Duty cycle", "metric": "duty_cycle", "center": "1G", "ref": 0,
         "min": 9.5, "max": 10.5},
        {"measure": "pulse", "name": "Pulse width", "metric": "width", "center": "1G", "ref": 0,
         "min": "9.5us", "max": "10.5us"},
        {"rf": False},
    ],
}
