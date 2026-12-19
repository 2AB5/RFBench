"""Test run history: every run saved as JSON + HTML report in a results folder.

Layout::

    <root>/<YYYY-MM>/<serial>_<YYYYmmdd-HHMMSS>_<VERDICT>.json   (SequenceResult + sequence)
    <root>/<YYYY-MM>/<serial>_<YYYYmmdd-HHMMSS>_<VERDICT>.html   (report)

The folder can be shared (a network drive) by several benches: runs are only ever added.
"""

from __future__ import annotations

import csv
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .testseq import SequenceResult

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(text: str, fallback: str = "unit") -> str:
    t = _UNSAFE.sub("-", text.strip()).strip("-.")
    return t[:60] or fallback


@dataclass
class RunEntry:
    path: Path
    started_at: float
    sequence: str
    verdict: str
    model: str
    serial: str
    operator: str
    checks: int
    failed: list[str]

    @property
    def report(self) -> Path:
        return self.path.with_suffix(".html")

    def load(self) -> SequenceResult:
        return SequenceResult.from_dict(json.loads(self.path.read_text(encoding="utf-8"))["result"])


class ResultsStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def save(self, result: SequenceResult, sequence: dict[str, Any] | None = None, *,
             html: bool = True) -> Path:
        """Write the run; returns the JSON path (the HTML report sits next to it)."""
        stamp = time.localtime(result.started_at)
        folder = self.root / time.strftime("%Y-%m", stamp)
        folder.mkdir(parents=True, exist_ok=True)
        base = f"{safe_name(result.dut.get('serial', ''), 'no-serial')}_{time.strftime('%Y%m%d-%H%M%S', stamp)}" \
               f"_{result.verdict}"
        path = folder / f"{base}.json"
        n = 2
        while path.exists():  # two runs in the same second
            path = folder / f"{base}-{n}.json"
            n += 1
        doc = {"format": "rfbench-run", "version": 1, "result": result.to_dict(), "sequence": sequence}
        path.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        if html:
            result.save_html(path.with_suffix(".html"))
        return path

    def entries(self) -> list[RunEntry]:
        """All runs, newest first. Unreadable files are skipped."""
        out: list[RunEntry] = []
        if not self.root.exists():
            return out
        for p in self.root.glob("*/*.json"):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                if doc.get("format") != "rfbench-run":
                    continue
                r = doc["result"]
                dut = r.get("dut") or {}
                checks = [x for x in r.get("results", []) if x.get("passed") is not None]
                out.append(RunEntry(p, float(r.get("started_at", 0)), r.get("name", ""), r.get("verdict", ""),
                                    dut.get("model", ""), dut.get("serial", ""), dut.get("operator", ""),
                                    len(checks), [x.get("name", "") for x in checks if x.get("passed") is False]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        out.sort(key=lambda e: e.started_at, reverse=True)
        return out


def yield_stats(entries: Iterable[RunEntry]) -> dict[str, Any]:
    """Pass / fail counts; for serials tested more than once only the latest run counts.
    Stopped runs (operator abort) say nothing about the unit and are left out."""
    latest: dict[str, RunEntry] = {}
    every = list(entries)
    runs = [e for e in every if e.verdict != "STOPPED"]
    for e in sorted(runs, key=lambda e: e.started_at):
        latest[e.serial or str(e.path)] = e
    units = list(latest.values())
    passed = sum(1 for e in units if e.verdict == "PASS")
    return {"runs": len(every), "stopped": len(every) - len(runs), "units": len(units), "passed": passed,
            "failed": len(units) - passed,
            "yield_pct": (100.0 * passed / len(units)) if units else None,
            "first_pass_pct": _first_pass(runs)}


def _first_pass(runs: list[RunEntry]) -> float | None:
    first: dict[str, RunEntry] = {}
    for e in sorted(runs, key=lambda e: e.started_at):
        first.setdefault(e.serial or str(e.path), e)
    if not first:
        return None
    return 100.0 * sum(1 for e in first.values() if e.verdict == "PASS") / len(first)


def export_csv(entries: Iterable[RunEntry], path: str | Path) -> Path:
    """One row per run and one column per measured value (by step name), for trend analysis."""
    entries = list(entries)
    rows = []
    columns: list[str] = []
    for e in entries:
        res = e.load()
        values = {}
        for r in res.results:
            if r.value is None:
                continue
            col = f"{r.name} ({r.unit})" if r.unit else r.name
            values[col] = r.value
            if col not in columns:
                columns.append(col)
        rows.append((e, values))
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "sequence", "model", "serial", "operator", "verdict", "failed"] + columns)
        for e, values in rows:
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.started_at)), e.sequence, e.model,
                        e.serial, e.operator, e.verdict, "; ".join(e.failed)]
                       + [f"{values[c]:.9g}" if c in values else "" for c in columns])
    return path
