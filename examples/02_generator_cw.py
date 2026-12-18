"""Output a CW carrier on the VSG60A, stepping the level, then switch RF off.

    python examples/02_generator_cw.py --freq 915M --level -30
"""

import asyncio

from _common import generator_address, parser, setup

from rfbench.core import GeneratorController


async def main(args) -> None:
    async with GeneratorController.from_address(generator_address(args)) as sg:
        print(f"connected {sg.title} — RF is off after connecting")
        await sg.set_frequency(args.freq)
        await sg.cw()
        await sg.set_level(args.level)
        await sg.set_rf(True)
        try:
            for step in range(args.steps):
                level = await sg.set_level(args.level - step * 5)
                print(f"  {args.freq / 1e6:.3f} MHz at {level:.1f} dBm")
                await asyncio.sleep(args.dwell)
        finally:
            await sg.set_rf(False)  # always leave the generator safe
            print("RF off")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--generator", help="vsg60 or vsg60:SERIAL")
    p.add_argument("--freq", type=parse_value, default=1e9)
    p.add_argument("--level", type=float, default=-20.0)
    p.add_argument("--steps", type=int, default=4)
    p.add_argument("--dwell", type=float, default=2.0, help="seconds per level")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
