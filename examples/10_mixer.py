"""Mixer mode: an IF generator and an LO generator driven as one generator at RF.

    VSG60A (signal at the IF) -> mixer IF port
    BLX (CW LO)               -> mixer LO port  -> RF = LO ± IF

    python examples/10_mixer.py --sim
    python examples/10_mixer.py --if-gen vsg60 --lo-gen vaunix --rf 12G --if 1G --sideband lower
"""

import asyncio

from _common import parser, setup

from rfbench.core import GeneratorController, WaveformSpec
from rfbench.core.corrections import Corrections
from rfbench.core.mixer import MixerConfig, Upconverter


async def main(args) -> None:
    if_addr = "sim-generator" if args.sim else args.if_gen
    lo_addr = "sim-blx" if args.sim else args.lo_gen
    cfg = MixerConfig(if_hz=args.if_freq, sideband=args.sideband, lo_level_dbm=args.lo_level,
                      conversion_loss=Corrections(args.conversion_loss))
    async with GeneratorController.from_address(if_addr) as if_gen, \
            GeneratorController.from_address(lo_addr) as lo_gen:
        up = Upconverter(if_gen, lo_gen, cfg)
        for rf in args.rf:
            plan = up.preview(rf)  # raises ValueError if a generator cannot reach its frequency
            print(f"RF {rf / 1e9:.4f} GHz: {plan.describe()}")
        await up.set_frequency(args.rf[0])
        await up.set_level(args.level)
        print(f"IF generator at {if_gen.driver.state.frequency_hz / 1e9:.4f} GHz, "
              f"{if_gen.driver.state.level_dbm:.2f} dBm (incl. {args.conversion_loss:g} dB conversion loss); "
              f"LO at {lo_gen.driver.state.frequency_hz / 1e9:.4f} GHz, {lo_gen.driver.state.level_dbm:.2f} dBm")
        if if_gen.capabilities.has_iq:  # a chirp, mirrored automatically for the lower sideband
            wf = await up.play(WaveformSpec("chirp", 20e6, {"start_hz": -2e6, "stop_hz": 2e6, "period_s": 1e-4}))
            print(f"playing {wf.name}" + (" (conjugated: lower sideband)" if up.plan.inverted else ""))
        await up.set_rf(True)  # LO on first, then IF
        try:
            for rf in args.rf:
                await up.set_frequency(rf)
                print(f"  RF {rf / 1e9:.4f} GHz  LO {lo_gen.driver.state.frequency_hz / 1e9:.4f} GHz")
                await asyncio.sleep(args.dwell)
        finally:
            await up.set_rf(False)  # IF off first, then LO


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--if-gen", default="vsg60")
    p.add_argument("--lo-gen", default="vaunix")
    p.add_argument("--rf", type=lambda s: [parse_value(x) for x in s.split(",")], default=[12e9, 12.5e9, 13e9],
                   help="RF frequency or a comma-separated list")
    p.add_argument("--if", dest="if_freq", type=parse_value, default=1e9)
    p.add_argument("--sideband", choices=["upper", "lower"], default="upper")
    p.add_argument("--level", type=float, default=-30.0, help="RF level, dBm")
    p.add_argument("--lo-level", type=float, default=10.0)
    p.add_argument("--conversion-loss", type=float, default=7.0)
    p.add_argument("--dwell", type=float, default=1.0)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
