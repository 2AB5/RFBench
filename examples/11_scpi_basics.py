"""Plain SCPI with any instrument: identify it, set and query values, read the error queue,
and read a binary block. No driver needed — this is what the SCPI console does.

    python examples/11_scpi_basics.py --sim
    python examples/11_scpi_basics.py 192.168.1.20            # raw socket, port 5025
    python examples/11_scpi_basics.py 192.168.1.20:5025
    python examples/11_scpi_basics.py "USB0::0x0957::0x1F01::MY123::INSTR"   # needs pyvisa
"""

from _common import parser, setup

from rfbench.instruments.base import InstrumentError
from rfbench.instruments.scpi import ScpiSession


def main(args) -> None:
    demo = None
    target = args.address
    if args.sim or not target:
        from _scpi_demo import demo_generator
        demo = demo_generator()
        target = demo.address
        print(f"using the demo instrument at {target}")
    s = ScpiSession.open(target, timeout_s=5)
    s.trace = lambda direction, text: print(f"    {direction} {text}") if args.verbose else None
    try:
        idn = s.idn()
        print(f"{idn['vendor']} {idn['model']}, serial {idn['serial']}, firmware {idn['firmware']}")
        s.write("*CLS")                      # clear the error queue and status
        s.write("FREQ 2.45e9")               # a setting: write, no reply
        s.write("POW -12.5")
        print(f"frequency {s.query_float('FREQ?') / 1e9:.6f} GHz, level {s.query_float('POW?'):.2f} dBm")
        s.wait()                             # *OPC?: block until the instrument has finished
        s.query("NOT:A:COMMAND?") if demo else None   # provoke an error (demo only)
        for err in s.errors():               # SYST:ERR? until the queue is empty
            print(f"instrument error: {err}")
        s.check("after setup")               # raises InstrumentError if anything is queued
        if demo:                             # binary transfer (#<n><len><data>), e.g. trace data
            print(f"binary block: {s.query_values('DEMO:BLOCK?', binary='<f4')}")
        # A query that may get no reply (an option that is not installed): None after the timeout.
        print(f"*OPT? -> {s.try_query('*OPT?', timeout_s=2.0)}")
    except InstrumentError as exc:
        print(f"SCPI error: {exc}")
    finally:
        s.close()
        if demo:
            demo.close()


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("address", nargs="?", help="host[:port] or a VISA resource")
    p.add_argument("-v", "--verbose", action="store_true", help="print every command and reply")
    args = p.parse_args()
    setup(args)
    main(args)
