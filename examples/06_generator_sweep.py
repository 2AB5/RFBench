"""Step the VSG60A through frequencies on a timed schedule; optionally measure each step.

    python examples/06_generator_sweep.py --start 900M --stop 930M --points 7 --dwell 0.5
    python examples/06_generator_sweep.py --hops 915M,920M,925M --dwell 1 --repeat 0     # until Ctrl+C
    python examples/06_generator_sweep.py --measure bb60 --start 100M --stop 6G --points 60
    python examples/06_generator_sweep.py --sim --measure sim-analyzer
"""

import asyncio

from _common import OUTPUT, generator_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController
from rfbench.core.sweep import SweepPlan, SweepRunner, analyzer_peak_measure, parse_list_text


async def main(args) -> None:
    if args.hops:
        plan = SweepPlan.from_list(parse_list_text(args.hops.replace(",", "\n")), level_dbm=args.level,
                                   dwell_s=args.dwell, repeat=args.repeat, rf_off_at_end=True)
    else:
        plan = SweepPlan.frequency(args.start, args.stop, points=args.points, level_dbm=args.level,
                                   dwell_s=args.dwell, repeat=args.repeat, direction=args.direction,
                                   rf_off_at_end=True)
    print(f"{len(plan.steps)} steps, {plan.pass_duration_s:.3g} s per pass")

    def show(rec, count, total):
        measured = "" if rec.measured_dbm is None else f"  measured {rec.measured_dbm:7.2f} dBm"
        print(f"  {count:4d}  {rec.frequency_hz / 1e6:11.4f} MHz  {rec.level_dbm:6.1f} dBm  "
              f"t={rec.actual_s:7.3f} s{measured}")

    async with GeneratorController.from_address(generator_address(args)) as sg:
        sa = None
        if args.measure:
            sa = AnalyzerController.from_address("sim-analyzer" if args.sim else args.measure)
            await sa.connect()
        try:
            await sg.cw()
            await sg.set_rf(True)
            runner = SweepRunner(sg, plan, on_step=show,
                                 measure=analyzer_peak_measure(sa) if sa else None)
            try:
                result = await runner.run()
            finally:
                await sg.set_rf(False)
        finally:
            if sa is not None:
                await asyncio.to_thread(sa.shutdown)
    path = result.save_csv(OUTPUT / "generator_sweep.csv")
    print(f"done: {len(result.records)} steps, worst timing {result.max_late_ms:.1f} ms late; saved {path}")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--generator", help="vsg60 or vsg60:SERIAL")
    p.add_argument("--start", type=parse_value, default=900e6)
    p.add_argument("--stop", type=parse_value, default=930e6)
    p.add_argument("--points", type=int, default=7)
    p.add_argument("--hops", help="comma-separated list, e.g. 915M,920M,925M")
    p.add_argument("--level", type=float, default=-20.0)
    p.add_argument("--dwell", type=float, default=0.5, help="seconds per step")
    p.add_argument("--repeat", type=int, default=1, help="0 = until Ctrl+C")
    p.add_argument("--direction", choices=["up", "down", "up_down"], default="up")
    p.add_argument("--measure", help="analyzer to measure each step with (bb60, sm, …)")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
