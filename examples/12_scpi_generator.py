"""A SCPI signal generator (Keysight, R&S, Rigol, Siglent …) through RF Bench's driver:
the same API as the VSG60A or BLX, so it works in sequences, sweeps and the mixer.

    python examples/12_scpi_generator.py --sim
    python examples/12_scpi_generator.py scpi-sg@192.168.1.20
    python examples/12_scpi_generator.py scpi-sg@192.168.1.20/rs        # force the R&S command set
"""

import asyncio

from _common import parser, setup

from rfbench.core import GeneratorController


async def main(args) -> None:
    demo = None
    address = args.address
    if args.sim or not address:
        from _scpi_demo import demo_generator
        demo = demo_generator()
        address = f"scpi-sg@{demo.address}"
    try:
        async with GeneratorController.from_address(address) as sg:
            c = sg.capabilities
            print(f"{sg.title} ({sg.info.extra['dialect']} commands): {c.min_freq_hz / 1e6:g} MHz – "
                  f"{c.max_freq_hz / 1e9:g} GHz, {c.min_level_dbm:g} to {c.max_level_dbm:g} dBm, "
                  f"pulse {'yes' if c.has_hw_pulse else 'no'}")
            await sg.set_level(args.level)
            await sg.set_rf(True)
            try:
                for f in args.freqs:
                    got = await sg.set_frequency(f)
                    print(f"  {got / 1e6:.3f} MHz at {sg.driver.state.level_dbm:.2f} dBm")
                    await asyncio.sleep(args.dwell)
                if c.has_hw_pulse:
                    await sg.set_pulse(10e-6, 100e-6, True)
                    st = sg.driver.state
                    print(f"  pulsed: {st.pulse_on_s * 1e6:g} us every {st.pulse_period_s * 1e6:g} us")
                    await asyncio.sleep(args.dwell)
                    await sg.set_pulse(10e-6, 100e-6, False)
            finally:
                await sg.set_rf(False)
                print("RF off")
    finally:
        if demo:
            demo.close()


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("address", nargs="?", help="scpi-sg@HOST[:PORT][/keysight|rs|generic] or scpi-sg:VISA")
    p.add_argument("--freqs", type=lambda s: [parse_value(x) for x in s.split(",")], default=[1e9, 2.4e9, 5.8e9])
    p.add_argument("--level", type=float, default=-20.0)
    p.add_argument("--dwell", type=float, default=0.5)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
