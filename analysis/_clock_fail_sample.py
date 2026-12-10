import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup8_long_intraday_prime import (
    ENTRY_HEADER_RE,
    LEVEL_RE,
    SESSION_RE,
    TRIGGER_PRICE_RE,
    _fire_clock_for_block,
)

path = Path(sys.argv[1])
lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
current_date = None
shown = 0
i = 0
while i < len(lines) and shown < 3:
    line = lines[i]
    m_sess = SESSION_RE.search(line)
    if m_sess:
        current_date = m_sess.group(1)
    m_hdr = ENTRY_HEADER_RE.search(line)
    if m_hdr and current_date:
        window = "\n".join(lines[i : i + 8])
        if "ORH + VWAP + 9EMA" not in window:
            i += 1
            continue
        ticker = m_hdr.group(1).upper()
        levels = {}
        j = i + 1
        while j < min(i + 35, len(lines)):
            lm = LEVEL_RE.match(lines[j].strip())
            if lm:
                key = lm.group(1).lower().replace(" (1r)", "")
                levels[key] = float(lm.group(2))
            elif ENTRY_HEADER_RE.search(lines[j]) and j > i + 3:
                break
            j += 1
        entry, stop, target = levels.get("entry"), levels.get("stop"), levels.get("target")
        if entry is None or stop is None or target is None:
            i += 1
            continue
        block_text = "\n".join(lines[i:j])
        tm = TRIGGER_PRICE_RE.search(block_text)
        if tm and abs(float(tm.group(1)) - entry) > 0.02:
            i += 1
            continue
        if not (stop < entry < target):
            i += 1
            continue
        clock = _fire_clock_for_block(lines, i, ticker, entry)
        if clock is None:
            print("=== FAIL", ticker, entry, "date", current_date, "line", i)
            print("\n".join(lines[max(0, i - 5) : j + 3]))
            shown += 1
        i = j
        continue
    i += 1
