"""Generator sweeps: step frequency and/or level through a list on a timed schedule.

A :class:`SweepPlan` describes the steps (frequency, level, dwell). It can be a
linear or logarithmic frequency sweep, a level sweep or a user list.
:class:`SweepRunner` plays the plan on a :class:`GeneratorController`, optionally
measuring with an analyzer at every step::

    plan = SweepPlan.frequency(900e6, 930e6, points=7, level_dbm=-20, dwell_s=0.5, repeat=3)
    runner = SweepRunner(generator, plan)
    result = await runner.run()

Timing is software-scheduled against the sweep's start time, so per-step delays do
not accumulate. The VSG60A retunes in ~0.2 ms; with USB and Python overhead, dwell
times of 10 ms and longer are accurate to a few milliseconds.
"""

from __future__ import annotations

import asyncio
import csv
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

log = logging.getLogger(__name__)

MIN_DWELL_S = 0.005
MAX_STEPS = 100_000


@dataclass(frozen=True)
class SweepStep:
    frequency_hz: float
    level_dbm: float
    dwell_s: float


@dataclass
class SweepPlan:
    """Steps to play. ``repeat`` = 0 means run until stopped."""

    steps: list[SweepStep] = field(default_factory=list)
    repeat: int = 1
    #: "up", "down" or "up_down" (bounce, without repeating the end points).
    direction: str = "up"
    #: Switch RF off when the sweep finishes or is stopped.
    rf_off_at_end: bool = False
    #: Description of how the plan was built (shown in the GUI and saved in sessions).
    source: dict[str, Any] = field(default_factory=dict)

    # -- builders --------------------------------------------------------------------------
    @classmethod
    def frequency(cls, start_hz: float, stop_hz: float, *, points: int | None = None,
                  step_hz: float | None = None, level_dbm: float = -30.0, dwell_s: float = 0.1,
                  spacing: str = "linear", repeat: int = 1, direction: str = "up",
                  rf_off_at_end: bool = False) -> "SweepPlan":
        """Frequency sweep with ``points`` (or ``step_hz``) between start and stop, inclusive."""
        if spacing not in ("linear", "log"):
            raise ValueError("spacing must be 'linear' or 'log'")
        if points is None:
            if not step_hz or step_hz <= 0:
                raise ValueError("give points or a positive step")
            if spacing == "log":
                raise ValueError("log spacing needs a number of points")
            points = int(np.floor(abs(stop_hz - start_hz) / step_hz + 1e-9)) + 1
        if points < 1:
            raise ValueError("need at least one point")
        if spacing == "log":
            if start_hz <= 0 or stop_hz <= 0:
                raise ValueError("log spacing needs positive frequencies")
            freqs = np.geomspace(start_hz, stop_hz, points)
        elif step_hz:
            sign = 1 if stop_hz >= start_hz else -1
            freqs = start_hz + sign * step_hz * np.arange(points)
        else:
            freqs = np.linspace(start_hz, stop_hz, points)
        plan = cls([SweepStep(float(f), level_dbm, dwell_s) for f in freqs], repeat, direction, rf_off_at_end,
                   {"kind": "frequency", "start_hz": start_hz, "stop_hz": stop_hz, "points": points,
                    "step_hz": step_hz, "level_dbm": level_dbm, "dwell_s": dwell_s, "spacing": spacing})
        plan.validate()
        return plan

    @classmethod
    def level(cls, frequency_hz: float, start_dbm: float, stop_dbm: float, step_db: float, *,
              dwell_s: float = 0.1, repeat: int = 1, direction: str = "up",
              rf_off_at_end: bool = False) -> "SweepPlan":
        """Level sweep at a fixed frequency, from start to stop in ``step_db`` steps."""
        if step_db <= 0:
            raise ValueError("level step must be positive")
        n = int(np.floor(abs(stop_dbm - start_dbm) / step_db + 1e-9)) + 1
        sign = 1 if stop_dbm >= start_dbm else -1
        levels = start_dbm + sign * step_db * np.arange(n)
        plan = cls([SweepStep(frequency_hz, float(lv), dwell_s) for lv in levels], repeat, direction,
                   rf_off_at_end, {"kind": "level", "frequency_hz": frequency_hz, "start_dbm": start_dbm,
                                   "stop_dbm": stop_dbm, "step_db": step_db, "dwell_s": dwell_s})
        plan.validate()
        return plan

    @classmethod
    def from_list(cls, steps: list[tuple[float, float | None, float | None]] | str, *,
                  level_dbm: float = -30.0, dwell_s: float = 0.1, repeat: int = 1,
                  direction: str = "up", rf_off_at_end: bool = False) -> "SweepPlan":
        """User list. ``steps`` is ``[(freq, level|None, dwell|None), ...]`` or text
        (one step per line: ``freq[, level_dbm[, dwell_s]]``; units like ``915M`` allowed)."""
        text = steps if isinstance(steps, str) else None
        rows = parse_list_text(steps) if isinstance(steps, str) else steps
        out = [SweepStep(float(f), level_dbm if lv is None else float(lv), dwell_s if dw is None else float(dw))
               for f, lv, dw in rows]
        plan = cls(out, repeat, direction, rf_off_at_end,
                   {"kind": "list", "level_dbm": level_dbm, "dwell_s": dwell_s,
                    "text": text if text is not None else format_list_text(out)})
        plan.validate()
        return plan

    # -- properties ------------------------------------------------------------------------
    def validate(self) -> None:
        if not self.steps:
            raise ValueError("the sweep has no steps")
        if len(self.steps) > MAX_STEPS:
            raise ValueError(f"too many steps ({len(self.steps)} > {MAX_STEPS})")
        if self.direction not in ("up", "down", "up_down"):
            raise ValueError("direction must be up, down or up_down")
        if self.repeat < 0:
            raise ValueError("repeat must be >= 0 (0 = until stopped)")
        bad = [s for s in self.steps if s.dwell_s < MIN_DWELL_S]
        if bad:
            raise ValueError(f"dwell must be at least {MIN_DWELL_S * 1e3:g} ms")

    def pass_order(self) -> list[int]:
        """Step indices for one pass in the chosen direction."""
        n = len(self.steps)
        if self.direction == "down":
            return list(range(n - 1, -1, -1))
        if self.direction == "up_down" and n > 2:
            return list(range(n)) + list(range(n - 2, 0, -1))
        return list(range(n))

    @property
    def pass_duration_s(self) -> float:
        return float(sum(self.steps[i].dwell_s for i in self.pass_order()))

    @property
    def total_duration_s(self) -> float | None:
        """None when running until stopped."""
        return None if self.repeat == 0 else self.pass_duration_s * self.repeat

    def check_limits(self, min_freq: float, max_freq: float, min_level: float, max_level: float) -> list[str]:
        """Problems with this plan for a given instrument (empty = fine)."""
        problems = []
        f = [s.frequency_hz for s in self.steps]
        lv = [s.level_dbm for s in self.steps]
        if min(f) < min_freq or max(f) > max_freq:
            problems.append(f"frequencies must be within {min_freq / 1e6:g}–{max_freq / 1e6:g} MHz")
        if min(lv) < min_level or max(lv) > max_level:
            problems.append(f"levels must be within {min_level:g}–{max_level:g} dBm")
        return problems

    def to_dict(self) -> dict[str, Any]:
        return {"steps": [asdict(s) for s in self.steps], "repeat": self.repeat, "direction": self.direction,
                "rf_off_at_end": self.rf_off_at_end, "source": self.source}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SweepPlan":
        plan = cls([SweepStep(**s) for s in d.get("steps", [])], int(d.get("repeat", 1)),
                   d.get("direction", "up"), bool(d.get("rf_off_at_end", False)), dict(d.get("source", {})))
        plan.validate()
        return plan


def parse_list_text(text: str) -> list[tuple[float, float | None, float | None]]:
    """Parse ``freq[, level[, dwell]]`` lines. Blank lines and ``#`` comments are ignored.
    A first line with letters only (a CSV header) is skipped."""
    from ..units import parse_value

    rows: list[tuple[float, float | None, float | None]] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [p.strip() for p in line.replace(";", ",").replace("\t", ",").split(",")]
        if n == 1 and not any(ch.isdigit() for ch in line):
            continue  # header
        try:
            freq = parse_value(parts[0], "Hz")
            level = float(parts[1].lower().replace("dbm", "")) if len(parts) > 1 and parts[1] else None
            dwell = _parse_seconds(parts[2]) if len(parts) > 2 and parts[2] else None
        except ValueError as exc:
            raise ValueError(f"line {n}: {exc}") from None
        rows.append((freq, level, dwell))
    if not rows:
        raise ValueError("the list is empty")
    return rows


def _parse_seconds(text: str) -> float:
    t = text.strip().lower()
    for suffix, scale in (("ms", 1e-3), ("us", 1e-6), ("s", 1.0)):
        if t.endswith(suffix):
            return float(t[: -len(suffix)]) * scale
    return float(t)


def format_list_text(steps: list[SweepStep]) -> str:
    return "\n".join(f"{s.frequency_hz:.0f}, {s.level_dbm:g}, {s.dwell_s:g}" for s in steps)


def load_list_csv(path: str | Path) -> list[tuple[float, float | None, float | None]]:
    return parse_list_text(Path(path).read_text(encoding="utf-8-sig"))


# -- running ---------------------------------------------------------------------------------

@dataclass
class StepRecord:
    pass_index: int
    step_index: int
    frequency_hz: float
    level_dbm: float
    #: Seconds since the sweep started: when the step was due and when it was applied.
    planned_s: float
    actual_s: float
    measured_freq_hz: float | None = None
    measured_dbm: float | None = None

    @property
    def late_ms(self) -> float:
        return (self.actual_s - self.planned_s) * 1e3


@dataclass
class SweepResult:
    plan: SweepPlan
    records: list[StepRecord] = field(default_factory=list)
    completed: bool = False
    stopped: bool = False
    error: str | None = None
    started_at: float = field(default_factory=time.time)

    @property
    def max_late_ms(self) -> float:
        return max((r.late_ms for r in self.records), default=0.0)

    def save_csv(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as fh:
            fh.write(f"# sweep started {time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(self.started_at))}\n")
            fh.write(f"# completed: {self.completed}, stopped: {self.stopped}, max late: {self.max_late_ms:.1f} ms\n")
            w = csv.writer(fh)
            w.writerow(["pass", "step", "frequency_hz", "level_dbm", "planned_s", "actual_s",
                        "measured_freq_hz", "measured_dbm", "gain_db"])
            for r in self.records:
                gain = "" if r.measured_dbm is None else f"{r.measured_dbm - r.level_dbm:.3f}"
                w.writerow([r.pass_index, r.step_index, f"{r.frequency_hz:.3f}", f"{r.level_dbm:.3f}",
                            f"{r.planned_s:.4f}", f"{r.actual_s:.4f}",
                            "" if r.measured_freq_hz is None else f"{r.measured_freq_hz:.3f}",
                            "" if r.measured_dbm is None else f"{r.measured_dbm:.3f}", gain])
        return path


class SweepRunner:
    """Plays a :class:`SweepPlan` on a generator controller.

    ``measure`` (optional) is an async callable ``measure(step) -> (freq_hz, level_dbm)``,
    e.g. :func:`analyzer_peak_measure`. With a measurement, a step lasts at least as long
    as the measurement takes, and timing is relative to when each measurement ends.
    """

    def __init__(self, generator, plan: SweepPlan, *,
                 measure: Callable[[SweepStep], Any] | None = None,
                 on_step: Callable[[StepRecord, int, int | None], None] | None = None,
                 settle_s: float = 0.0):
        plan.validate()
        self.gen = generator
        self.plan = plan
        self.measure = measure
        self.on_step = on_step
        self.settle_s = settle_s
        self._stop = asyncio.Event()
        self._resume = asyncio.Event()
        self._resume.set()
        self._changed = asyncio.Event()  # set on pause/resume/stop to wake the scheduler
        self.result = SweepResult(plan)
        self.running = False

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    def stop(self) -> None:
        self._stop.set()
        self._resume.set()
        self._changed.set()

    def pause(self) -> None:
        self._resume.clear()
        self._changed.set()

    def resume(self) -> None:
        self._resume.set()
        self._changed.set()

    async def _wait_until(self, loop: asyncio.AbstractEventLoop, due: float) -> float:
        """Wait for ``due`` (loop time), honouring pause/stop. Returns ``due`` shifted by
        any time spent paused, so a pause does not eat into the dwell."""
        while True:
            if self._stop.is_set():
                raise asyncio.CancelledError
            if not self._resume.is_set():
                paused_at = loop.time()
                await self._resume.wait()
                due += loop.time() - paused_at
                continue
            remaining = due - loop.time()
            if remaining <= 0:
                return due
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> SweepResult:
        """Run the plan to the end (or until :meth:`stop`). Does not switch RF on by itself."""
        loop = asyncio.get_running_loop()
        plan = self.plan
        order = plan.pass_order()
        steps_per_pass = len(order)
        total = None if plan.repeat == 0 else steps_per_pass * plan.repeat
        self.running = True
        self.result = SweepResult(plan)
        t0 = loop.time()
        due = t0
        count = 0
        last: SweepStep | None = None
        pass_index = 0
        try:
            while plan.repeat == 0 or pass_index < plan.repeat:
                for idx in order:
                    step = plan.steps[idx]
                    shifted = await self._wait_until(loop, due)
                    t0 += shifted - due  # report times relative to running time, excluding pauses
                    due = shifted
                    if last is None or step.frequency_hz != last.frequency_hz:
                        await self.gen.set_frequency(step.frequency_hz)
                    if last is None or step.level_dbm != last.level_dbm:
                        await self.gen.set_level(step.level_dbm)
                    applied = loop.time()
                    rec = StepRecord(pass_index, idx, step.frequency_hz, step.level_dbm, due - t0, applied - t0)
                    if self.measure is not None:
                        if self.settle_s:
                            await asyncio.sleep(self.settle_s)
                        mf, ml = await self.measure(step)
                        rec.measured_freq_hz, rec.measured_dbm = mf, ml
                        due = max(due + step.dwell_s, loop.time())
                    else:
                        due += step.dwell_s
                    last = step
                    self.result.records.append(rec)
                    count += 1
                    if self.on_step:
                        try:
                            self.on_step(rec, count, total)
                        except Exception:  # noqa: BLE001 - a display problem must not stop the sweep
                            log.exception("sweep progress callback failed")
                pass_index += 1
            await self._wait_until(loop, due)  # let the last step dwell fully
            self.result.completed = True
        except asyncio.CancelledError:
            self.result.stopped = True
        except Exception as exc:
            self.result.error = str(exc)
            raise
        finally:
            self.running = False
            if plan.rf_off_at_end:
                try:
                    await self.gen.set_rf(False)
                except Exception:  # noqa: BLE001
                    log.exception("could not switch RF off after sweep")
        return self.result


def analyzer_peak_measure(analyzer, *, span_hz: float = 200e3, rbw_hz: float = 3e3,
                          ref_margin_db: float = 10.0,
                          on_trace: Callable[[Any], None] | None = None) -> Callable[[SweepStep], Any]:
    """Measurement for :class:`SweepRunner`: retune the analyzer to each step and read the peak."""
    from ..instruments.base import Detector
    from .measurements import find_peaks

    async def measure(step: SweepStep):
        await analyzer.update(center_hz=step.frequency_hz, span_hz=span_hz, rbw_hz=rbw_hz,
                              ref_level_dbm=min(20.0, step.level_dbm + ref_margin_db), detector=Detector.AVERAGE)
        trace = await analyzer.sweep()
        if on_trace is not None:
            on_trace(trace)
        peaks = find_peaks(trace, 1)
        if not peaks:
            return None, None
        return peaks[0].freq_hz, peaks[0].level_dbm

    return measure
