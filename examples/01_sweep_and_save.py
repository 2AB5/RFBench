"""List instruments, take a sweep, find peaks, save CSV / PNG / JPG / JSON.

    python examples/01_sweep_and_save.py                  # first BB60
    python examples/01_sweep_and_save.py --analyzer sm    # first SM435B
    python examples/01_sweep_and_save.py --sim            # no hardware
"""

import asyncio

from _common import OUTPUT, analyzer_address, parser, setup

from rfbench.core import AnalyzerController, find_peaks
from rfbench.core.export import save_json, save_trace_csv, save_trace_image
from rfbench.instruments import AnalyzerSettings, Detector, discover


async def main(args) -> None:
    found = discover(include_sim=args.sim)
    for d in found.devices:
        print(f"found {d.kind.value:9} {d.model:12} {d.address}")
    for driver, problem in found.problems.items():
        print(f"[{driver}] {problem}")

    async with AnalyzerController.from_address(analyzer_address(args)) as sa:
        print(f"connected {sa.title}, API {sa.info.api_version}")
        await sa.configure(AnalyzerSettings(
            center_hz=args.center, span_hz=args.span, rbw_hz=args.rbw, ref_level_dbm=-20,
            detector=Detector.AVERAGE,
        ))
        trace = await sa.sweep()
        print(f"{len(trace)} points, {trace.start_hz / 1e6:.3f}–{trace.stop_hz / 1e6:.3f} MHz, "
              f"RBW {trace.rbw_hz:g} Hz")
        peaks = find_peaks(trace, 5)
        for p in peaks:
            print(f"  {p.freq_hz / 1e6:12.6f} MHz  {p.level_dbm:7.2f} dBm")

        stem = OUTPUT / "sweep"
        save_trace_csv(trace, stem.with_suffix(".csv"), {"settings": sa.settings.to_dict()})
        markers = [(p.freq_hz, p.level_dbm) for p in peaks[:3]]
        save_trace_image(trace, stem.with_suffix(".png"), markers=markers)
        save_trace_image(trace, stem.with_suffix(".jpg"), markers=markers)
        save_json({"state": sa.state(), "peaks": [vars(p) for p in peaks]}, stem.with_suffix(".json"))
        print(f"saved {stem}.csv/.png/.jpg/.json")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--analyzer", help="bb60, sm, sm:SERIAL, sm@IP")
    p.add_argument("--center", type=parse_value, default=2.44e9)
    p.add_argument("--span", type=parse_value, default=100e6)
    p.add_argument("--rbw", type=parse_value, default=30e3)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
