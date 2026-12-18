"""The command-line tool must work on a Windows (cp1252) console."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("kind", ["qam", "chirp", "pulse", "fsk"])
def test_cli_waveform_on_cp1252_console(kind):
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    proc = subprocess.run([sys.executable, "-m", "rfbench.cli", "waveform", "--device", "sim-generator",
                           "--freq", "1G", "--kind", kind, "--seconds", "0.05"],
                          env=env, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("cp1252", "replace")
    assert b"RF OFF" in proc.stdout


def test_cli_sweep_writes_files(tmp_path):
    out = [tmp_path / "s.csv", tmp_path / "s.png", tmp_path / "s.json"]
    args = [sys.executable, "-m", "rfbench.cli", "sweep", "--device", "sim-analyzer", "--center", "1G",
            "--span", "5M", "--rbw", "10k"]
    for p in out:
        args += ["--out", str(p)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert all(p.stat().st_size > 100 for p in out)


def test_cli_gen_sweep(tmp_path):
    out = tmp_path / "gs.csv"
    proc = subprocess.run([sys.executable, "-m", "rfbench.cli", "gen-sweep", "--device", "sim-generator",
                           "--start", "900M", "--stop", "930M", "--points", "4", "--dwell", "20ms",
                           "--analyzer", "sim-analyzer", "--out", str(out)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "RF OFF" in proc.stdout and "4 steps" in proc.stdout
    rows = [line for line in out.read_text().splitlines() if line and not line.startswith("#")]
    assert len(rows) == 1 + 4


def test_cli_gen_sweep_rejects_out_of_range():
    proc = subprocess.run([sys.executable, "-m", "rfbench.cli", "gen-sweep", "--device", "sim-generator",
                           "--start", "1M", "--stop", "10M", "--points", "3", "--dwell", "20ms"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and "frequencies must be within" in proc.stderr
