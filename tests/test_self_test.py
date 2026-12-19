"""The release self-test (``rfbench --self-test``) must pass from source too."""

import json
import os
import subprocess
import sys

import pytest

pytest.importorskip("PySide6")


@pytest.mark.parametrize("run", range(5))  # exit crashes were intermittent: repeat
def test_self_test_passes(tmp_path, run):
    report = tmp_path / "report.json"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-m", "rfbench", "--self-test", str(report)], env=env,
                          capture_output=True, text=True, timeout=120)
    assert report.exists(), proc.stderr[-2000:]
    data = json.loads(report.read_text())
    failed = [c for c in data["checks"] if not c["ok"]]
    assert proc.returncode == 0 and data["passed"], failed or proc.stderr[-2000:]
    assert {c["name"] for c in data["checks"]} == {
        "connect", "loopback", "pulse", "modulation", "export", "corrections", "sequence", "sigmf", "mixer", "vna",
        "scpi", "session", "rf_off"}
