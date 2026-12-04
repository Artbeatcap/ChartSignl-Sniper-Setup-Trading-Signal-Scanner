import re
import sys
from pathlib import Path

SESSION_RE = re.compile(r"NEW SESSION:\s*(\d{4}-\d{2}-\d{2})")
ENTRY_HEADER_RE = re.compile(r"ENTRY SIGNAL\s*[—\-]\s*([A-Z0-9.]+)\s*\(LONG\)", re.I)
LEVEL_RE = re.compile(r"^(Entry|Stop|Target \(1R\)|ORH|ORL)\s+\$?([\d.]+)", re.I)
TRIGGER_PRICE_RE = re.compile(r"ENTRY SIGNAL\s*[-—]\s*.+at \$([\d.]+)", re.I)

path = Path(sys.argv[1])
lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
current_date = None
hdr = geom_fail = trig_fail = clock_fail = ok = 0
i = 0
while i < len(lines):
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
        hdr += 1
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
            trig_fail += 1
            i += 1
            continue
        if not (stop < entry < target):
            geom_fail += 1
            i += 1
            continue
        ok += 1
        i = j
        continue
    i += 1
print("headers", hdr, "geom_fail", geom_fail, "trig_fail", trig_fail, "levels_ok", ok)
