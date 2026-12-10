import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup8_long_intraday_prime import parse_intraday_log

p = Path(sys.argv[1] if len(sys.argv) > 1 else "intraday.log")
parsed = parse_intraday_log(p)
print("parsed", len(parsed))
if parsed:
    print("sample", parsed[0])
