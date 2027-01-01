import os
import tempfile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Test runs must not write into the user's Documents/RF Bench/results.
os.environ.setdefault("RFBENCH_RESULTS_DIR", tempfile.mkdtemp(prefix="rfbench-results-"))
# Simulated HAROGIC instruments: a private virtual RF bus, not the one a running app uses.
os.environ.setdefault("HAROGIC_SIM_BUS", os.path.join(tempfile.mkdtemp(prefix="rfbench-bus-"), "bus"))


@pytest.fixture(autouse=True)
def _clean_sim_bench():
    from rfbench.instruments.sim import BENCH
    BENCH.clear()
    yield
    BENCH.clear()


def _gh_escape(text: str) -> str:
    # ASCII only: the Windows console (cp1252) cannot print every character a test may report.
    text = text.encode("ascii", "backslashreplace").decode("ascii")
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def pytest_runtest_logreport(report):
    """On GitHub Actions, turn each test failure into an annotation (visible without logs)."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or not report.failed:
        return
    path, line, _ = report.location
    detail = str(report.longrepr)[-1500:]
    print(f"\n::error file={path},line={(line or 0) + 1},title={_gh_escape(report.nodeid)}::{_gh_escape(detail)}")
