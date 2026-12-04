"""One-shot schema inspector for alerts.log."""
import json
import sys
from collections import Counter

path = sys.argv[1] if len(sys.argv) > 1 else "/root/setup-sniper/alerts.log"

setups = Counter()
new_schema = 0
old_schema = 0
sample_keys = None
sample_new = None
date_min = None
date_max = None

with open(path) as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        s = o.get("setup", "?")
        setups[s] += 1
        ts = o.get("timestamp", "")[:10]
        if ts:
            if date_min is None or ts < date_min:
                date_min = ts
            if date_max is None or ts > date_max:
                date_max = ts
        is_new = "entry_price" in o or "setup_id" in o
        if is_new:
            new_schema += 1
            if sample_new is None:
                sample_new = list(o.keys())
        else:
            old_schema += 1
        if sample_keys is None:
            sample_keys = list(o.keys())

print(f"Date range: {date_min} -> {date_max}")
print(f"Total lines parsed: {sum(setups.values())}")
print(f"  old-schema (no entry_price/setup_id): {old_schema}")
print(f"  new-schema (has entry_price/setup_id): {new_schema}")
print()
print("Setups (count):")
for s, c in sorted(setups.items(), key=lambda x: -x[1]):
    print(f"  {c:4d}  {s}")
print()
print(f"First-line keys: {sample_keys}")
if sample_new:
    print(f"New-schema keys: {sample_new}")
