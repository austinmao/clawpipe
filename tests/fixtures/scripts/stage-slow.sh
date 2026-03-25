#!/bin/bash
# Test fixture: sleeps for N seconds (default 5), then exits 0
SLEEP_SECS="${1:-5}"
echo "stage-slow: sleeping ${SLEEP_SECS}s..."
sleep "$SLEEP_SECS"
echo "stage-slow: done"
exit 0
