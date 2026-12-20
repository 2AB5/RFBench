"""Refer readings and output levels to the DUT with loss tables (cable, attenuator, amplifier).

A loss table is "frequency, loss dB" (positive = loss, negative = gain). Several tables
and a flat offset add up. Touchstone .s2p files work too (the loss is -S21).

    python examples/07_loss_corrections.py --sim
    python examples/07_loss_corrections.py --cable my_cable.csv
"""

import asyncio

from _common import OUTPUT, analyzer_address, generator_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController, find_peaks
from rfbench.core.corrections import CorrectionTable, Corrections
from rfbench.instruments import AnalyzerSettings, Detector

CABLE = """frequency, loss
100M, 0.4
1G, 1.3
3G, 2.4
6G, 3.5
"""


async def main(args) -> None:
    cable = CorrectionTable.load(args.cable) if args.cable else CorrectionTable.parse(CABLE, "cable")
    pad = CorrectionTable.parse("10M, 10\n6G, 10.4", "10 dB pad")
    print(f"cable: {cable.summary}\npad:   {pad.summary}")

    async with AnalyzerController.from_address(analyzer_address(args)) as sa, \
            GeneratorController.from_address(generator_address(args)) as sg:
        # Generator -> cable -> DUT input. The level we set is the level at the DUT.
        sg.corrections = Corrections(tables=[cable])
        await sg.set_frequency(args.freq)
        await sg.set_level(-20)
        await sg.cw()
        await sg.set_rf(True)
        print(f"generator: DUT level -20.00 dBm, instrument set to {sg.driver.state.level_dbm:.2f} dBm "
              f"(cable loss {cable.loss_db(args.freq):.2f} dB)")
        try:
            await sa.configure(AnalyzerSettings(center_hz=args.freq, span_hz=1e6, rbw_hz=10e3,
                                                ref_level_dbm=0, detector=Detector.AVERAGE))
            raw = find_peaks(await sa.sweep(), 1)[0].level_dbm
            # DUT output -> pad -> cable -> analyzer: readings are referred back to the DUT.
            sa.corrections = Corrections(tables=[pad, cable])
            dut = find_peaks(await sa.sweep(), 1)[0].level_dbm
            print(f"analyzer:  reads {raw:.2f} dBm at its input, {dut:.2f} dBm at the DUT "
                  f"(pad + cable {sa.corrections.at(args.freq):.2f} dB)")
        finally:
            await sg.set_rf(False)
    if args.sim:
        print("(simulated: there is no physical cable or pad, so this only shows the arithmetic)")
    out = OUTPUT / "cable_loss.csv"
    out.write_text("frequency, loss\n" + cable.to_text() + "\n")
    print(f"saved {out} (load it in the app: Corrections -> Load)")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--analyzer", help="bb60, sm, …")
    p.add_argument("--generator", help="vsg60, vaunix, scpi-sg@IP …")
    p.add_argument("--freq", type=parse_value, default=1e9)
    p.add_argument("--cable", help="loss table: CSV/text (frequency, loss) or Touchstone .s2p")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
