"""Run the built app's --self-test with a time limit and report its exact exit status.

The app writes <report>.hang.txt (shutdown watchdog) and <report>.crash.txt (native crash
stack traces); both are shown as errors when present.
"""
import pathlib
import subprocess
import sys

exe, report = sys.argv[1], sys.argv[2]


def show_diagnostics() -> None:
    for suffix in (".hang.txt", ".crash.txt"):
        f = pathlib.Path(report + suffix)
        if f.exists() and f.stat().st_size:
            print(f"::error title=self-test {suffix[1:-4]}::" + f.read_text().replace("\n", "%0A"))


try:
    rc = subprocess.run([exe, "--self-test", report], timeout=180).returncode
except subprocess.TimeoutExpired:
    show_diagnostics()
    print("::error title=self-test::the app did not exit within 3 minutes")
    sys.exit(1)
path = pathlib.Path(report)
print(path.read_text() if path.exists() else "no report written")
show_diagnostics()
code = rc & 0xFFFFFFFF
print(f"self-test exit code: {rc} (0x{code:08X})")
if rc != 0:
    print(f"::error title=self-test::exit code {rc} (0x{code:08X})")
    sys.exit(1)
