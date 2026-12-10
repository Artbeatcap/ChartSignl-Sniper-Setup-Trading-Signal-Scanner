#!/usr/bin/env python3
import os
from pathlib import Path

for line in Path(".env").read_text().splitlines():
    if line.startswith("SLACK_BOT_TOKEN="):
        os.environ["SLACK_BOT_TOKEN"] = line.split("=", 1)[1].strip()

t = os.environ.get("SLACK_BOT_TOKEN", "")
print("prefix", t[:4] if len(t) >= 4 else "(short)")
from slack_sdk import WebClient

c = WebClient(token=t)
a = c.auth_test()
print("user", a.get("user"))
print("is_bot", a.get("is_bot"))
print("team", a.get("team"))
