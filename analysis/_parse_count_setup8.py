"""Quick parse count — no scoring."""
import re
import sys
from pathlib import Path

SESSION_RE = re.compile(r"NEW SESSION:\s*(\d{4}-\d{2}-\d{2})")
ENTRY_HEADER_RE = re.compile(
    r"ENTRY SIGNAL\s*[—\-]\s*([A-Z0-9.]+)\s*\(LONG\)", re.I
)
LEVEL_RE = re.compile(r"^(Entry|Stop|Target \(1R\)|ORH|ORL)\s+\$?([\d.]+)", re.I)

path = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/logs/intraday.log")
lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
current_date = None
n = 0
i = 0
while i < len(lines):
    line = lines[i]
    m = SESSION_RE.search(line)
    if m:
        current_date = m.group(1)
    m_hdr = ENTRY_HEADER_RE.search(line)
    if m_hdr and current_date:
        window = "\n".join(lines[i : i + 20])
        if "ORH + VWAP + 9EMA" not in window:
            i += 1
            continue
        levels = {}
        j = i + 1
        while j < min(i + 25, len(lines)):
            lm = LEVEL_RE.match(lines[j].strip())
            if lm:
                key = lm.group(1).lower().replace(" (1r)", "")
                levels[key] = float(lm.group(2))
            elif ENTRY_HEADER_RE.search(lines[j]):
                break
            j += 1
        if all(k in levels for k in ("entry", "stop", "target")):
            n += 1
        i = j
        continue
    i += 1
print("parsed_blocks", n)
