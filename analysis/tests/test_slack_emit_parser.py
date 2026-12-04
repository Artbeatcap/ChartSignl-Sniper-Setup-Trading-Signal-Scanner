"""Smoke tests for slack_emit_parser."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slack_emit_parser import parse_message, to_jsonl_record  # noqa: E402


def test_setup8_long_blocks():
    msg = {
        "ts": "1714500000.0",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "ENTRY SIGNAL - QQQ"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*ORH + VWAP + 9EMA*\nVWAP hold at $659.17",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "```\nEntry          $659.17\nStop           $655.87\nTarget (1R)    $662.47\n```",
                },
            },
        ],
    }
    alerts, rejects = parse_message(msg)
    assert len(alerts) == 1
    assert alerts[0].setup_id == "ORH_VWAP_9EMA_LONG"
    assert alerts[0].entry_price == 659.17
    rec = to_jsonl_record(alerts[0])
    assert rec["ticker"] == "QQQ"


def test_setup7_header():
    msg = {
        "ts": "1714500000.0",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "EXHAUSTION GAP SHORT - WING"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        "```\nPM Low (entry)  $10.00\nPM High         $12.00\n"
                        "PM Price        $11.00\nStop            $12.00\n"
                        "Target          $7.00\nGap             +15.0%\n"
                        "Daily ATR       $4.00\n```"
                    ),
                },
            },
        ],
    }
    alerts, _ = parse_message(msg)
    assert len(alerts) == 1
    assert alerts[0].setup_id == "EXHAUSTION_GAP_SHORT"
