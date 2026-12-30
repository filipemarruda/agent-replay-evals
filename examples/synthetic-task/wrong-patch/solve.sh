#!/usr/bin/env bash
# Plausible-but-wrong patch: an incomplete fix. The verifier must
# reject it (score 0).
set -e
cp "$(dirname "$0")/coupons.py" "${APP_DIR:-/app}/coupons.py"
