"""Tests cannot reach Slack, Discord, or any other network."""

from __future__ import annotations

import pytest
import requests

TOUCHED: list[str] = []

# Empty string, not delenv: load_dotenv() will not override a variable that is already set.
_BLANK = (
    "SLACK_WEBHOOK_URL",
    "SLACK_OPS_WEBHOOK_URL",
    "SLACK_WATCH_WEBHOOK_URL",
    "SLACK_BOT_TOKEN",
    "SLACK_USER_TOKEN",
    "DISCORD_WEBHOOK_URL",
    "DISCORD_WATCH_WEBHOOK_URL",
    "ALERT_EMAIL_PASSWORD",
    "NEWS_MOMO_CHANNEL",
    "ANTHROPIC_API_KEY",
    "APCA_API_KEY_ID",
    "APCA_API_SECRET_KEY",
    "ALPACA_API_KEY",
    "ALPACA_SECRET_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "INTERNAL_API_KEY",
    "FMP_API_KEY",
)


def _refuse(url: object = "unknown", *args, **kwargs):
    target = str(url)
    TOUCHED.append(target)
    raise AssertionError(f"test tried to reach {target}")


def _session_request(self, method, url, *args, **kwargs):
    return _refuse(url)


@pytest.fixture(autouse=True)
def _no_outbound(monkeypatch):
    for name in _BLANK:
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(requests, "post", _refuse)
    monkeypatch.setattr(requests, "get", _refuse)
    monkeypatch.setattr(requests.Session, "request", _session_request)


def pytest_sessionfinish(session, exitstatus):
    bad = [url for url in TOUCHED if "hooks.slack.com" in url or "discord.com" in url]
    if bad:
        session.exitstatus = 1
        print("tests touched a chat webhook:", ", ".join(bad))
