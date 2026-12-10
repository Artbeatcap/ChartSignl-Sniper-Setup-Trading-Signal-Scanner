"""Slack and Discord delivery. Dry-run prints the payload and does not post."""

from __future__ import annotations

import json
import logging
import os

import requests

logger = logging.getLogger(__name__)

_failures: list[str] = []


def dry_run() -> bool:
    return os.getenv("SNIPER_DRY_RUN", "").strip().lower() in ("1", "true", "yes")


def set_dry_run(enabled: bool) -> None:
    os.environ["SNIPER_DRY_RUN"] = "1" if enabled else ""


def reset_delivery_state() -> None:
    _failures.clear()


def delivery_failed() -> bool:
    return bool(_failures)


def post_webhook(url: str | None, payload: dict, label: str) -> bool:
    """POST one channel. A non-2xx or exception is logged and recorded; the URL is not."""
    if not url:
        return True
    if dry_run():
        print(json.dumps({"channel": label, "payload": payload}, default=str))
        return True
    try:
        resp = requests.post(url, json=payload, timeout=15)
    except Exception as exc:
        logger.error("%s delivery failed: %s", label, exc)
        _failures.append(label)
        return False
    if resp.status_code < 200 or resp.status_code >= 300:
        logger.error("%s delivery HTTP %s", label, resp.status_code)
        _failures.append(label)
        return False
    return True
