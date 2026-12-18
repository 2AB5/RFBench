"""Shared helpers for the example scripts."""

import argparse
import logging
from pathlib import Path

OUTPUT = Path(__file__).resolve().parent / "output"


def parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--sim", action="store_true", help="use simulated instruments (no hardware)")
    p.add_argument("--debug", action="store_true")
    return p


def setup(args: argparse.Namespace) -> None:
    from rfbench.units import safe_console
    safe_console()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    OUTPUT.mkdir(exist_ok=True)


def analyzer_address(args, default: str = "bb60") -> str:
    return "sim-analyzer" if args.sim else getattr(args, "analyzer", None) or default


def generator_address(args, default: str = "vsg60") -> str:
    return "sim-generator" if args.sim else getattr(args, "generator", None) or default
