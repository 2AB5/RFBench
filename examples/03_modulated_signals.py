"""Play a series of modulated signals (FSK, GFSK, QPSK, 16/64QAM, multitone, chirp, AM, FM).

The level is set as *average* power, so every waveform has the same mean power
regardless of its peak-to-average ratio.

    python examples/03_modulated_signals.py --freq 2.45G --level -25
"""

import asyncio

from _common import generator_address, parser, setup

from rfbench.core import GeneratorController, WaveformSpec

PLAYLIST = [
    WaveformSpec("fsk", 2e6, {"order": 2, "symbol_rate": 100e3, "deviation_hz": 50e3, "bt": 0}),
    WaveformSpec("fsk", 2e6, {"order": 2, "symbol_rate": 250e3, "deviation_hz": 125e3, "bt": 0.5}),
    WaveformSpec("psk", 10e6, {"order": 4, "symbol_rate": 2e6, "rolloff": 0.35}),
    WaveformSpec("qam", 10e6, {"order": 16, "symbol_rate": 2e6, "rolloff": 0.25}),
    WaveformSpec("qam", 20e6, {"order": 64, "symbol_rate": 5e6, "rolloff": 0.2, "symbols": 4096}),
    WaveformSpec("multitone", 20e6, {"tones": 8, "spacing_hz": 1e6}),
    WaveformSpec("chirp", 20e6, {"start_hz": -5e6, "stop_hz": 5e6, "period_s": 1e-3}),
    WaveformSpec("am", 1e6, {"mod_freq_hz": 1e3, "depth": 0.8}),
    WaveformSpec("fm", 1e6, {"mod_freq_hz": 1e3, "deviation_hz": 25e3}),
]


async def main(args) -> None:
    async with GeneratorController.from_address(generator_address(args)) as sg:
        await sg.set_frequency(args.freq)
        await sg.set_level(args.level, reference="average")
        await sg.set_rf(True)
        try:
            for spec in PLAYLIST:
                wf = await sg.play(spec)
                print(f"{wf.name:45s} {len(wf):>8,} samples  PAPR {wf.papr_db:5.2f} dB  "
                      f"instrument level {sg.driver.state.level_dbm:6.2f} dBm")
                await asyncio.sleep(args.dwell)
        finally:
            await sg.set_rf(False)
            print("RF off")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("--generator", help="vsg60 or vsg60:SERIAL")
    p.add_argument("--freq", type=parse_value, default=2.45e9)
    p.add_argument("--level", type=float, default=-25.0, help="average power, dBm")
    p.add_argument("--dwell", type=float, default=3.0)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
