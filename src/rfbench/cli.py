"""Command-line tool: ``rfbench-cli list | sweep | cw | waveform | gen-sweep``.

Examples::

    rfbench-cli list
    rfbench-cli sweep --device bb60 --center 2.4G --span 100M --rbw 30k --out scan.csv --out scan.png
    rfbench-cli cw --device vsg60 --freq 915M --level -20 --seconds 10
    rfbench-cli waveform --device vsg60 --freq 2.45G --level -20 --kind qam --param order=64 --seconds 30
    rfbench-cli gen-sweep --device vsg60 --start 900M --stop 930M --points 7 --dwell 500ms --level -20 --repeat 3
    rfbench-cli gen-sweep --device vsg60 --list 915M,920M,925M --dwell 1s --repeat 0      # until Ctrl+C
    rfbench-cli gen-sweep --list-file hops.csv --analyzer bb60 --out response.csv          # measure each step
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from . import APP_NAME, __version__
from .core import AnalyzerController, GeneratorController, WaveformSpec, find_peaks
from .core.export import save_json, save_trace_csv, save_trace_image
from .core.waveforms import KINDS
from .instruments import AnalyzerSettings, Detector, discover


def _value(text: str) -> float:
    from .units import parse_value
    return parse_value(text, "Hz")


async def _sweep(args: argparse.Namespace) -> int:
    settings = AnalyzerSettings(center_hz=args.center, span_hz=args.span, rbw_hz=args.rbw,
                                ref_level_dbm=args.ref, detector=Detector(args.detector))
    async with AnalyzerController.from_address(args.device) as sa:
        print(f"Connected {sa.title} (API {sa.info.api_version})")
        await sa.configure(settings)
        traces = await sa.sweeps(args.count)
        trace = traces[-1]
        if args.count > 1:  # max hold over the requested sweeps
            import numpy as np
            trace = trace.copy_with(max_dbm=np.max([t.max_dbm for t in traces], axis=0))
        for p in find_peaks(trace, args.peaks):
            print(f"  peak {p.freq_hz / 1e6:12.6f} MHz  {p.level_dbm:7.2f} dBm")
        if trace.overload:
            print("  WARNING: ADC overload; raise the reference level")
        for out in args.out:
            path = Path(out)
            if path.suffix.lower() == ".csv":
                save_trace_csv(trace, path, {"settings": sa.settings.to_dict()})
            elif path.suffix.lower() == ".json":
                save_json({"state": sa.state(), "freqs_hz": trace.freqs_hz, "max_dbm": trace.max_dbm}, path)
            else:
                save_trace_image(trace, path, ref_level_dbm=args.ref)
            print(f"  saved {path}")
    return 0


async def _generate(args: argparse.Namespace, spec: WaveformSpec | None) -> int:
    async with GeneratorController.from_address(args.device) as sg:
        print(f"Connected {sg.title} (API {sg.info.api_version})")
        await sg.set_frequency(args.freq)
        if spec is not None:
            wf = await sg.play(spec)
            print(f"  waveform: {wf.name}, {len(wf)} samples, PAPR {wf.papr_db:.2f} dB")
        else:
            await sg.cw()
        level = await sg.set_level(args.level, "average" if args.average else "peak")
        await sg.set_rf(True)
        print(f"  RF ON at {args.freq / 1e6:.6f} MHz, {level:.2f} dBm"
              f"{' average' if args.average and spec else ''}. Ctrl+C to stop early.")
        try:
            await asyncio.sleep(args.seconds)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            await sg.set_rf(False)
            print("  RF OFF")
    return 0


async def _gen_sweep(args: argparse.Namespace) -> int:
    from .core.sweep import SweepPlan, SweepRunner, analyzer_peak_measure, load_list_csv, parse_list_text

    common = dict(repeat=args.repeat, direction=args.direction, rf_off_at_end=True)
    if args.list_file:
        plan = SweepPlan.from_list(load_list_csv(args.list_file), level_dbm=args.level, dwell_s=args.dwell, **common)
    elif args.list:
        plan = SweepPlan.from_list(parse_list_text(args.list.replace(",", "\n")), level_dbm=args.level,
                                   dwell_s=args.dwell, **common)
    elif args.level_start is not None:
        if args.freq is None or args.level_stop is None:
            raise ValueError("a level sweep needs --freq, --level-start, --level-stop and --level-step")
        plan = SweepPlan.level(args.freq, args.level_start, args.level_stop, args.level_step, dwell_s=args.dwell,
                               **common)
    else:
        if args.start is None or args.stop is None:
            raise ValueError("give --start/--stop (with --points or --step), --list, --list-file or a level sweep")
        plan = SweepPlan.frequency(args.start, args.stop, points=None if args.step else args.points,
                                   step_hz=args.step, level_dbm=args.level, dwell_s=args.dwell,
                                   spacing="log" if args.log else "linear", **common)
    total = plan.total_duration_s
    print(f"{len(plan.steps)} steps, {plan.pass_duration_s:.3g} s per pass, "
          + ("until Ctrl+C" if total is None else f"{total:.3g} s total"))

    def on_step(rec, count, n):
        m = "" if rec.measured_dbm is None else f"  measured {rec.measured_dbm:7.2f} dBm"
        print(f"  [{count}{'' if n is None else '/' + str(n)}] {rec.frequency_hz / 1e6:12.6f} MHz "
              f"{rec.level_dbm:7.2f} dBm  t={rec.actual_s:7.3f} s{m}")

    async with GeneratorController.from_address(args.device) as sg:
        print(f"Connected {sg.title} (API {sg.info.api_version})")
        caps = sg.capabilities
        problems = plan.check_limits(caps.min_freq_hz, caps.max_freq_hz, caps.min_level_dbm, caps.max_level_dbm)
        if problems:
            raise ValueError("; ".join(problems))
        sa = AnalyzerController.from_address(args.analyzer) if args.analyzer else None
        try:
            measure = None
            if sa is not None:
                await sa.connect()
                print(f"Measuring with {sa.title}")
                measure = analyzer_peak_measure(sa)
            await sg.cw()
            runner = SweepRunner(sg, plan, measure=measure, on_step=on_step)
            await sg.set_rf(True)
            try:
                result = await runner.run()
            except (KeyboardInterrupt, asyncio.CancelledError):
                runner.stop()
                result = runner.result
            finally:
                await sg.set_rf(False)
                print("  RF OFF")
        finally:
            if sa is not None:
                await asyncio.to_thread(sa.shutdown)
    print(f"{len(result.records)} steps, worst timing {result.max_late_ms:.1f} ms late")
    if args.out:
        print(f"  saved {result.save_csv(args.out)}")
    return 0


def _seconds(text: str) -> float:
    from .core.sweep import _parse_seconds
    return _parse_seconds(text)


def _parse_params(items: list[str]) -> dict:
    params = {}
    for item in items:
        key, _, raw = item.partition("=")
        try:
            params[key] = json.loads(raw)
        except json.JSONDecodeError:
            params[key] = _value(raw)
    return params


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rfbench-cli", description=f"{APP_NAME} {__version__} command line")
    p.add_argument("--debug", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="list connected instruments and SDK problems")

    s = sub.add_parser("sweep", help="take a spectrum sweep")
    s.add_argument("--device", default="bb60", help="bb60, sm, sm:SERIAL, sm@IP, sim-analyzer …")
    s.add_argument("--center", type=_value, default=1e9)
    s.add_argument("--span", type=_value, default=20e6)
    s.add_argument("--rbw", type=_value, default=30e3)
    s.add_argument("--ref", type=float, default=-10.0, help="reference level, dBm")
    s.add_argument("--detector", choices=[d.value for d in Detector], default="min_max")
    s.add_argument("--count", type=int, default=1, help="number of sweeps (max hold)")
    s.add_argument("--peaks", type=int, default=3)
    s.add_argument("--out", action="append", default=[], help=".csv, .png, .jpg or .json (repeatable)")

    g = sub.add_parser("gen-sweep", help="step a generator through frequencies or levels")
    g.add_argument("--device", default="vsg60")
    g.add_argument("--start", type=_value, help="frequency sweep start")
    g.add_argument("--stop", type=_value, help="frequency sweep stop")
    g.add_argument("--points", type=int, default=11)
    g.add_argument("--step", type=_value, help="frequency step (instead of --points)")
    g.add_argument("--log", action="store_true", help="logarithmic frequency spacing")
    g.add_argument("--list", help="comma-separated frequencies, e.g. 915M,920M,925M")
    g.add_argument("--list-file", help="CSV/text: freq[, level dBm[, dwell]] per line")
    g.add_argument("--freq", type=_value, help="fixed frequency for a level sweep")
    g.add_argument("--level-start", type=float)
    g.add_argument("--level-stop", type=float)
    g.add_argument("--level-step", type=float, default=1.0)
    g.add_argument("--level", type=float, default=-30.0, help="level for frequency/list sweeps, dBm")
    g.add_argument("--dwell", type=_seconds, default=0.5, help="time per step, e.g. 500ms, 2s (default 0.5 s)")
    g.add_argument("--repeat", type=int, default=1, help="passes; 0 = until Ctrl+C")
    g.add_argument("--direction", choices=["up", "down", "up_down"], default="up")
    g.add_argument("--analyzer", help="measure each step with this analyzer, e.g. bb60 or sm")
    g.add_argument("--out", help="save step results to CSV")

    for name, help_ in (("cw", "output a carrier"), ("waveform", "output a modulated waveform")):
        g = sub.add_parser(name, help=help_)
        g.add_argument("--device", default="vsg60")
        g.add_argument("--freq", type=_value, required=True)
        g.add_argument("--level", type=float, default=-30.0)
        g.add_argument("--seconds", type=float, default=10.0)
        if name == "waveform":
            g.add_argument("--kind", choices=list(KINDS), required=True)
            g.add_argument("--rate", type=_value, default=10e6, help="sample rate")
            g.add_argument("--param", action="append", default=[], help="name=value, e.g. order=64")
            g.add_argument("--average", action="store_true", help="--level is average power")
    return p


def main(argv: list[str] | None = None) -> int:
    from .units import safe_console
    safe_console()
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "list":
        result = discover(include_sim=False)
        if not result.devices:
            print("No instruments found.")
        for d in result.devices:
            print(f"{d.kind.value:9}  {d.model:10}  {d.address}")
        for name, problem in result.problems.items():
            print(f"[{name}] {problem}", file=sys.stderr)
        return 0
    try:
        if args.cmd == "sweep":
            return asyncio.run(_sweep(args))
        if args.cmd == "gen-sweep":
            return asyncio.run(_gen_sweep(args))
        if args.cmd == "cw":
            args.average = False
            return asyncio.run(_generate(args, None))
        spec = WaveformSpec(args.kind, args.rate, _parse_params(args.param))
        return asyncio.run(_generate(args, spec))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
