"""VSG60A -> analyzer loopback: measure level error (or a DUT's gain) across frequency.

Connect the VSG60A output to the analyzer input through a known attenuator
(or your device under test). Results go to output/frequency_response.csv/.png.

    python examples/04_frequency_response.py --start 100M --stop 6G --points 60 --analyzer sm
"""

import asyncio
import csv

import numpy as np
from _common import OUTPUT, analyzer_address, generator_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController
from rfbench.core.measurements import find_peaks
from rfbench.instruments import AnalyzerSettings, Detector


async def main(args) -> None:
    async with AnalyzerController.from_address(analyzer_address(args)) as sa, \
            GeneratorController.from_address(generator_address(args)) as sg:
        print(f"analyzer {sa.title}, generator {sg.title}")
        await sg.set_level(args.level)
        await sg.cw()
        await sg.set_rf(True)
        freqs = np.linspace(args.start, args.stop, args.points)
        rows = []
        try:
            for f in freqs:
                # Retune both instruments at the same time: each has its own worker thread.
                await asyncio.gather(
                    sg.set_frequency(f),
                    sa.configure(AnalyzerSettings(center_hz=f, span_hz=200e3, rbw_hz=3e3,
                                                  ref_level_dbm=args.level + 5, detector=Detector.AVERAGE)),
                )
                trace = await sa.sweep()
                peak = find_peaks(trace, 1)[0]
                gain = peak.level_dbm - args.level
                rows.append((f, peak.freq_hz, peak.level_dbm, gain))
                print(f"{f / 1e6:10.3f} MHz  measured {peak.level_dbm:7.2f} dBm  gain {gain:+6.2f} dB")
        finally:
            await sg.set_rf(False)

    path = OUTPUT / "frequency_response.csv"
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["set_freq_hz", "peak_freq_hz", "level_dbm", "gain_db"])
        w.writerows(rows)

    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure
    fig = Figure(figsize=(10, 5), dpi=140)
    ax = fig.add_subplot(111)
    data = np.array(rows)
    ax.plot(data[:, 0] / 1e6, data[:, 3], marker="o", ms=3)
    ax.set_xlabel("Frequency (MHz)")
    ax.set_ylabel("Gain / level error (dB)")
    ax.set_title(f"Loopback response at {args.level} dBm")
    ax.grid(True, alpha=0.4)
    fig.tight_layout()
    fig.savefig(OUTPUT / "frequency_response.png")
    print(f"saved {path} and frequency_response.png")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--analyzer", help="bb60, sm, sm:SERIAL, sm@IP")
    p.add_argument("--generator", help="vsg60 or vsg60:SERIAL")
    p.add_argument("--start", type=parse_value, default=100e6)
    p.add_argument("--stop", type=parse_value, default=6e9)
    p.add_argument("--points", type=int, default=30)
    p.add_argument("--level", type=float, default=-20.0)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
