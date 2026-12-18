"""Sweep the BB60D and the SM435B at the same time and overlay the results.

Each instrument has its own worker thread, so ``asyncio.gather`` runs both
sweeps in parallel.

    python examples/05_two_analyzers.py --center 2.44G --span 100M
    python examples/05_two_analyzers.py --sim
"""

import asyncio

from _common import OUTPUT, parser, setup

from rfbench.core import AnalyzerController, find_peaks
from rfbench.core.export import save_trace_csv, save_trace_image
from rfbench.instruments import AnalyzerSettings, Detector
from rfbench.instruments.base import DeviceAddress


async def main(args) -> None:
    if args.sim:
        addresses = [DeviceAddress("sim-analyzer", label="SA1"), DeviceAddress("sim-analyzer", label="SA2")]
    else:
        addresses = [args.first, args.second]
    controllers = [AnalyzerController.from_address(a) for a in addresses]
    settings = AnalyzerSettings(center_hz=args.center, span_hz=args.span, rbw_hz=args.rbw, ref_level_dbm=-20,
                                detector=Detector.AVERAGE)
    try:
        await asyncio.gather(*(c.connect() for c in controllers))
        await asyncio.gather(*(c.configure(settings) for c in controllers))
        traces = await asyncio.gather(*(c.sweep() for c in controllers))
        for c, t in zip(controllers, traces):
            peak = find_peaks(t, 1)[0]
            print(f"{c.title:24s} {len(t):6d} pts  peak {peak.freq_hz / 1e6:.4f} MHz {peak.level_dbm:.2f} dBm")
            save_trace_csv(t, OUTPUT / f"compare_{c.title.replace(' ', '_').replace('#', '')}.csv")
        save_trace_image(traces, OUTPUT / "compare.png", labels=[c.title for c in controllers],
                         title="Analyzer comparison")
        print("saved output/compare.png")
    finally:
        for c in controllers:
            await asyncio.to_thread(c.shutdown)


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--first", default="bb60")
    p.add_argument("--second", default="sm")
    p.add_argument("--center", type=parse_value, default=2.44e9)
    p.add_argument("--span", type=parse_value, default=100e6)
    p.add_argument("--rbw", type=parse_value, default=30e3)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
