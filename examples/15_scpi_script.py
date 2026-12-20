"""Run a text file of SCPI commands against an instrument and log the replies.

One command per line; '#' starts a comment; a line with '?' is a query and its reply is
printed (and saved to the log). "wait 0.5" pauses, "opc" waits for *OPC?, "errors" prints
the error queue. Handy for set-ups that have no RF Bench driver (power supplies, switches,
attenuators, power meters …).

    python examples/15_scpi_script.py --sim
    python examples/15_scpi_script.py 192.168.1.40 setup.scpi
"""

import time

from _common import OUTPUT, parser, setup

from rfbench.instruments.scpi import ScpiSession

DEMO_SCRIPT = """\
# demo: set up a generator and read it back
*IDN?
*CLS
FREQ 915e6
POW -10
OUTP ON
opc
FREQ?
POW?
wait 0.2
OUTP OFF
errors
"""


def run(session: ScpiSession, script: str, log) -> int:
    errors = 0
    for n, raw in enumerate(script.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        word = line.split()[0].lower()
        if word == "wait":
            time.sleep(float(line.split()[1]))
            continue
        if word == "opc":
            session.wait()
            continue
        if word == "errors":
            errs = session.errors()
            errors += len(errs)
            out = "; ".join(errs) or "no errors"
        elif "?" in line:
            out = session.query(line)
        else:
            session.write(line)
            out = ""
        text = f"{n:3}  {line:<28} {out}"
        print(text)
        log.write(text + "\n")
    return errors


def main(args) -> None:
    demo = None
    target = args.address
    if args.sim or not target:
        from _scpi_demo import demo_generator
        demo = demo_generator()
        target = demo.address
    script = open(args.script).read() if args.script else DEMO_SCRIPT
    s = ScpiSession.open(target)
    try:
        with open(OUTPUT / "scpi_log.txt", "w") as log:
            errors = run(s, script, log)
        print(f"done, {errors} instrument error(s); log in {OUTPUT / 'scpi_log.txt'}")
    finally:
        s.close()
        if demo:
            demo.close()


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("address", nargs="?", help="host[:port] or a VISA resource")
    p.add_argument("script", nargs="?", help="file with SCPI commands")
    args = p.parse_args()
    setup(args)
    main(args)
