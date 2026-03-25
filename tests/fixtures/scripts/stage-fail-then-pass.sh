#!/bin/bash
# Test fixture: fails on attempt 1 and 2, passes on attempt 3+
# Uses a counter file in the same directory as the script
COUNTER_FILE="${CLAWPIPE_ATTEMPT_COUNTER:-/tmp/clawpipe-test-attempt-counter}"
COUNT=0
if [[ -f "$COUNTER_FILE" ]]; then
  COUNT=$(cat "$COUNTER_FILE")
fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "$COUNTER_FILE"

if [[ "$COUNT" -lt 3 ]]; then
  echo "stage-fail-then-pass: attempt $COUNT — connection refused (transient)" >&2
  exit 1
else
  rm -f "$COUNTER_FILE"
  echo "stage-fail-then-pass: attempt $COUNT — OK"
  exit 0
fi
