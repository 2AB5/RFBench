"""Pulse the generator, capture IQ on the analyzer, measure the pulses (IEEE 181) and save a
SigMF recording with one annotation per pulse (opens in Tools -> IQ recordings, inspectrum,
IQEngine, GNU Radio).

    python examples/09_pulse_to_sigmf.py --sim
    python examples/09_pulse_to_sigmf.py --analyzer sm --generator vaunix --width 10us --period 100us
"""

import asyncio

from _common import OUTPUT, analyzer_address, generator_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController, iqfile, iqview, pulse


async def main(args) -> None:
    async with AnalyzerController.from_address(analyzer_address(args)) as sa, \
            GeneratorController.from_address(generator_address(args)) as sg:
        await sg.set_frequency(args.freq)
        await sg.set_level(-20)
        await sg.cw()
        await sg.set_pulse(args.width, args.period, True)
        await sg.set_rf(True)
        try:
            cap = await sa.capture_iq(args.freq, 10e6, int(10e6 * args.length), ref_level_dbm=0)
        finally:
            await sg.set_rf(False)
            await sg.set_pulse(args.width, args.period, False)

    rep = pulse.analyze(cap)
    print(f"{rep.count} pulses: width {rep.width_s * 1e6:.3f} us, PRI {rep.period_s * 1e6:.3f} us, "
          f"duty {rep.duty_cycle * 100:.2f} %, on power {rep.on_power_dbm:.2f} dBm, "
          f"rise {rep.rise_s * 1e9:.1f} ns")
    for name, st in rep.stats().items():
        if name in ("width_s", "pri_s", "peak_dbm"):
            print(f"  {name:10} mean {st.mean:.6g}  std {st.std:.3g}  min {st.minimum:.6g}  max {st.maximum:.6g}")

    anns = iqfile.pulse_annotations(rep, cap)
    meta = iqfile.save_sigmf(cap, OUTPUT / "pulses", "pulse train", annotations=anns)
    archive = iqfile.save_sigmf(cap, OUTPUT / "pulses.sigmf", "pulse train", annotations=anns)
    back = iqfile.load(archive)
    sg_img = iqview.spectrogram(back.iq, back.sample_rate_hz, 512, 300)
    print(f"saved {meta} and {archive}: {len(back.iq):,} samples, {len(back.annotations)} annotations, "
          f"spectrogram {sg_img.db.shape[0]} x {sg_img.db.shape[1]}")


if __name__ == "__main__":
    from rfbench.units import parse_value
    from rfbench.core.testseq import _num

    p = parser(__doc__)
    p.add_argument("--analyzer", help="bb60, sm, …")
    p.add_argument("--generator", help="vaunix, vsg60, scpi-sg@IP …")
    p.add_argument("--freq", type=parse_value, default=1e9)
    p.add_argument("--width", type=lambda s: _num(s, "s"), default=10e-6, help="e.g. 10us")
    p.add_argument("--period", type=lambda s: _num(s, "s"), default=100e-6, help="e.g. 100us")
    p.add_argument("--length", type=lambda s: _num(s, "s"), default=2e-3, help="capture length, e.g. 2ms")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
