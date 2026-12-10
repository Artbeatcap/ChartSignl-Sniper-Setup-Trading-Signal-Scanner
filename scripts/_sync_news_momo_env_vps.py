#!/usr/bin/env python3
"""Sync SLACK_BOT_TOKEN + NEWS_MOMO_CHANNEL from local .env to VPS and restart."""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

REMOTE = os.getenv("SNIPER_HOST", "167.88.43.61")
REMOTE_USER = os.getenv("SNIPER_SSH_USER", "root")
REMOTE_ENV = "/root/setup-sniper/.env"


def main() -> int:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    tok = os.getenv("SLACK_BOT_TOKEN", "")
    chan = os.getenv("NEWS_MOMO_CHANNEL", "")
    if not tok.startswith("xoxb-") or "..." in tok:
        print("ERROR: set a real SLACK_BOT_TOKEN in .env", file=sys.stderr)
        return 1
    if not chan:
        print("ERROR: set NEWS_MOMO_CHANNEL in .env", file=sys.stderr)
        return 1

    remote_script = f"""from pathlib import Path
p = Path({REMOTE_ENV!r})
lines = p.read_text().splitlines() if p.exists() else []
updates = {{'SLACK_BOT_TOKEN': {tok!r}, 'NEWS_MOMO_CHANNEL': {chan!r}}}
for key, val in updates.items():
    prefix = key + '='
    out, found = [], False
    for line in lines:
        if line.startswith(prefix):
            out.append(prefix + val)
            found = True
        else:
            out.append(line)
    if not found:
        out.append(prefix + val)
    lines = out
p.write_text('\\n'.join(lines) + '\\n')
p.chmod(0o600)
print('env updated')
"""
    payload = base64.b64encode(remote_script.encode()).decode()
    host = f"{REMOTE_USER}@{REMOTE}"

    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, f"echo {payload} | base64 -d | python3"],
        capture_output=True,
        text=True,
    )
    print(r.stdout.strip())
    if r.stderr.strip():
        print(r.stderr.strip(), file=sys.stderr)
    if r.returncode != 0:
        return r.returncode

    restart = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            host,
            "cd /root/setup-sniper && docker compose up -d && "
            "docker exec setup-sniper python news_momentum_alerts.py --mode intraday",
        ],
        capture_output=True,
        text=True,
    )
    print(restart.stdout.strip())
    if restart.stderr.strip():
        print(restart.stderr.strip(), file=sys.stderr)
    return restart.returncode


if __name__ == "__main__":
    raise SystemExit(main())
