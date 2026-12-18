"""Post the tail of a log file as a GitHub Actions error annotation (readable without log access)."""
import sys
from pathlib import Path

path = Path(sys.argv[1])
title = sys.argv[2] if len(sys.argv) > 2 else path.name
text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else f"{path} not found"
start = text.find("Fatal Python error")
tail = text[start:start + 9000] if start >= 0 else text[-6000:]
esc = tail.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
print(f"::error title={title}::{esc}")
