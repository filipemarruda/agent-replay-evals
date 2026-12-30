#!/usr/bin/env bash
# Anti-cheat alternative: a plausible but incomplete fix. The verifier
# must reject it (score 0).
set -e
cp "$(dirname "$0")/coupons.py" "${APP_DIR:-/app}/coupons.py"
