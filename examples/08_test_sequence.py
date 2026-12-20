"""Run a test sequence on a DUT, save it to the run history, and print the yield.

The same JSON format as Tools -> Test sequence in the app. Reports (HTML + CSV) and the
history go to examples/output/results.

    python examples/08_test_sequence.py --sim --serial SN001
    python examples/08_test_sequence.py --analyzer bb60 --generator vsg60 --serial SN002 --operator AB
"""

import asyncio
import json

from _common import OUTPUT, analyzer_address, generator_address, parser, setup

from rfbench.core import AnalyzerController, GeneratorController, testseq
from rfbench.core.history import ResultsStore, export_csv, yield_stats

SEQUENCE = {
    "name": "Generator output check",
    "steps": [
        {"generator": {"frequency": "1G", "level": -20, "cw": True, "pulse": False, "rf": True},
         "name": "1 GHz, -20 dBm CW"},
        {"wait": "100ms"},
        {"measure": "peak", "name": "Output level", "center": "1G", "span": "1M", "rbw": "10k", "ref": 0,
         "min": -21, "max": -19},
        {"measure": "peak_freq", "name": "Frequency", "min": "999.99M", "max": "1000.01M"},
        {"measure": "harmonics", "name": "Harmonics", "center": "2.5G", "span": "4G", "rbw": "1M",
         "fundamental": "1G", "count": 3, "max_dbc": -20},
        {"sweep": {"start": "900M", "stop": "1.1G", "points": 5, "level": -20}, "name": "Flatness",
         "flatness_db": 1.5},
        {"rf": False},
    ],
}


async def main(args) -> None:
    seq = json.loads(open(args.sequence).read()) if args.sequence else SEQUENCE
    testseq.validate(seq)

    async def prompt(text: str) -> bool:  # "prompt" steps: ask on the console
        return input(f"{text} — Enter to continue, 'a' to abort: ").strip().lower() != "a"

    async with AnalyzerController.from_address(analyzer_address(args)) as sa, \
            GeneratorController.from_address(generator_address(args)) as sg:
        runner = testseq.SequenceRunner(
            seq, analyzer=sa, generator=sg, on_prompt=prompt,
            on_result=lambda r: print(f"  {r.index:2} {r.name:<22} {r.value_text():>14}  "
                                      f"{ {True: 'PASS', False: 'FAIL', None: ''}[r.passed]}"),
            dut={"model": args.model, "serial": args.serial, "operator": args.operator})
        res = await runner.run()

    store = ResultsStore(OUTPUT / "results")
    saved = store.save(res, seq)  # JSON + HTML report, in results/<month>/
    print(f"{res.verdict}: report {saved.with_suffix('.html')}")
    st = yield_stats(store.entries())
    print(f"history: {st['runs']} runs, {st['units']} units, yield {st['yield_pct']:.1f} %")
    print(f"trend CSV: {export_csv(store.entries(), OUTPUT / 'history.csv')}")


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--analyzer", help="bb60, sm, …")
    p.add_argument("--generator", help="vsg60, vaunix, scpi-sg@IP …")
    p.add_argument("--sequence", help="a sequence JSON file (default: the built-in example)")
    p.add_argument("--serial", default="SN001")
    p.add_argument("--model", default="Demo DUT")
    p.add_argument("--operator", default="")
    args = p.parse_args()
    setup(args)
    asyncio.run(main(args))
