#!/bin/bash
# γ investigation: per-date counts on alerts.log vs intraday.log
DATES="2026-04-27 2026-05-01 2026-05-08 2026-05-14 2026-05-15 2026-05-19 2026-05-22"

echo "=== alerts.log: Setup 7 (EXHAUSTION) per audit date ==="
for d in $DATES; do
  s7=$(grep "$d" /app/logs/alerts.log | grep -c "EXHAUSTION" || true)
  s12=$(grep "$d" /app/logs/alerts.log | grep -c "Daily 9" || true)
  orh=$(grep "$d" /app/logs/alerts.log | grep -ci "ORH" || true)
  total=$(grep "$d" /app/logs/alerts.log | wc -l)
  echo "  $d  total=$total  Setup7=$s7  Setup12=$s12  ORH_in_log=$orh"
done

echo ""
echo "=== intraday.log: ENTRY SIGNAL lines per audit date ==="
for d in $DATES; do
  c=$(grep "$d" /app/logs/intraday.log | grep -c "ENTRY SIGNAL" || true)
  orh=$(grep "$d" /app/logs/intraday.log | grep -c "ORH + VWAP" || true)
  echo "  $d  ENTRY_SIGNAL=$c  ORH_VWAP_mentions=$orh"
done

echo ""
echo "=== Trading days in alerts.log ==="
grep -oE '^[^"]*"timestamp": "[0-9]{4}-[0-9]{2}-[0-9]{2}' /app/logs/alerts.log | sed 's/.*"//;s/T.*//' | sort -u | wc -l
