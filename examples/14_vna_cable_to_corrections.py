"""Measure a cable's S21 with the VNA and use it as a loss table on the spectrum analyzer,
so the analyzer reads the level at the far end of the cable.

    python examples/14_vna_cable_to_corrections.py --sim
    python examples/14_vna_cable_to_corrections.py --vna vna@192.168.1.30 --analyzer bb60
"""

import asyncio

from _common import OUTPUT, analyzer_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController, find_peaks
from rfbench.core.controllers import VnaController
from rfbench.core.corrections import CorrectionTable, Corrections
from rfbench.instruments import AnalyzerSettings, Detector
from rfbench.instruments.vna import VnaSettings


async def main(args) -> None:
    vna_addr = "sim-vna" if args.sim else args.vna
    async with VnaController.from_address(vna_addr) as vna:
        await vna.configure(VnaSettings(args.start, args.stop, 201, 1e3, -10, ("S21",)))
        sp = await vna.measure()
    path = sp.save_touchstone(OUTPUT / "cable.s2p")       # unmeasured terms are written as 0
    table = CorrectionTable.load(path)                     # loss = -|S21| in dB
    print(f"cable table from {path.name}: {table.summary}")

    sim_source = None
    if args.sim:  # something for the analyzer to measure (the simulated VNA's "cable" is a filter)
        sim_source = GeneratorController.from_address("sim-generator")
        await sim_source.connect()
        await sim_source.set_frequency(args.freq)
        await sim_source.set_level(-20)
        await sim_source.set_rf(True)
    try:
        async with AnalyzerController.from_address(analyzer_address(args)) as sa:
            await sa.configure(AnalyzerSettings(center_hz=args.freq, span_hz=2e6, rbw_hz=10e3,
                                                ref_level_dbm=0, detector=Detector.AVERAGE))
            before = find_peaks(await sa.sweep(), 1)[0]
            sa.corrections = Corrections(tables=[table])
            after = find_peaks(await sa.sweep(), 1)[0]
    finally:
        if sim_source is not None:
            await sim_source.set_rf(False)
            await sim_source.disconnect()
            sim_source.worker.shutdown()
    print(f"at {args.freq / 1e6:.1f} MHz: {before.level_dbm:.2f} dBm at the analyzer -> "
          f"{after.level_dbm:.2f} dBm at the cable's far end (loss {table.loss_db(args.freq):.2f} dB)")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--vna", default="vna@192.168.1.30")
    p.add_argument("--analyzer", help="bb60, sm, …")
    p.add_argument("--start", type=parse_value, default=980e6)
    p.add_argument("--stop", type=parse_value, default=1.02e9)
    p.add_argument("--freq", type=parse_value, default=1e9, help="where to compare the analyzer readings")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
