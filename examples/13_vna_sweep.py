"""Measure a two-port with a VNA over SCPI: insertion loss, return loss, -3 dB bandwidth,
and save a Touchstone file. Uses the VNA's own calibration (calibrate on the instrument).

    python examples/13_vna_sweep.py --sim                         # simulated band-pass filter
    python examples/13_vna_sweep.py vna@192.168.1.30              # ENA/PNA/ZNx detected from *IDN?
    python examples/13_vna_sweep.py vna@127.0.0.1:5025/harogic    # HAROGIC VNStudio
    python examples/13_vna_sweep.py vna@127.0.0.1:19542/librevna  # LibreVNA GUI
"""

import asyncio

import numpy as np

from _common import OUTPUT, parser, setup

from rfbench.core.controllers import VnaController
from rfbench.instruments.vna import VnaSettings


def bandwidth_3db(f: np.ndarray, s21_db: np.ndarray) -> tuple[float, float, float]:
    i = int(np.argmax(s21_db))
    above = s21_db >= s21_db[i] - 3.0
    lo, hi = i, i
    while lo > 0 and above[lo - 1]:
        lo -= 1
    while hi < len(f) - 1 and above[hi + 1]:
        hi += 1
    return f[lo], f[hi], s21_db[i]


async def main(args) -> None:
    demo = None
    address = args.address or "sim-vna"
    if args.sim:
        address = "sim-vna"
    elif args.demo_scpi:  # the same, but through the SCPI driver and a demo ENA-style instrument
        from _scpi_demo import demo_vna
        demo = demo_vna()
        address = f"vna@{demo.address}"
    try:
        async with VnaController.from_address(address) as vna:
            dialect = vna.info.extra.get("dialect", "sim")
            print(f"{vna.title} ({dialect})")
            await vna.configure(VnaSettings(args.start, args.stop, args.points, args.ifbw, args.power,
                                            ("S11", "S21", "S12", "S22")))
            sp = await vna.measure()
    finally:
        if demo:
            demo.close()
    f, s21, s11 = sp.freqs_hz, sp.db("S21"), sp.db("S11")
    lo, hi, peak = bandwidth_3db(f, s21)
    i = int(np.argmax(s21))
    print(f"insertion loss {-peak:.2f} dB at {f[i] / 1e6:.2f} MHz")
    print(f"-3 dB bandwidth {(hi - lo) / 1e6:.2f} MHz ({lo / 1e6:.2f} – {hi / 1e6:.2f} MHz)")
    print(f"return loss at the centre {-s11[i]:.2f} dB (VSWR {sp.vswr('S11')[i]:.2f}), "
          f"group delay {sp.group_delay_s('S21')[i] * 1e9:.2f} ns")
    path = sp.save_touchstone(OUTPUT / "dut.s2p")
    print(f"saved {path}")


if __name__ == "__main__":
    from rfbench.units import parse_value

    p = parser(__doc__)
    p.add_argument("address", nargs="?", help="vna@HOST[:PORT][/ena|pna|znx|librevna|harogic] or vna:VISA")
    p.add_argument("--demo-scpi", action="store_true", help="use a demo SCPI VNA instead of the simulator")
    p.add_argument("--start", type=parse_value, default=700e6)
    p.add_argument("--stop", type=parse_value, default=1.3e9)
    p.add_argument("--points", type=int, default=401)
    p.add_argument("--ifbw", type=parse_value, default=1e3)
    p.add_argument("--power", type=float, default=-10.0)
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
