import sys
from pathlib import Path

needle = sys.argv[1] if len(sys.argv) > 1 else "QQQ"
lines = Path("/root/setup-sniper/intraday.log").read_text(errors="replace").splitlines()
for i, line in enumerate(lines):
    if needle in line and "ENTRY SIGNAL" in line and "LONG" in line:
        print("---", i)
        for L in lines[max(0, i - 2) : i + 18]:
            print(L)
