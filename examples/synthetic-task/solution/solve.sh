#!/usr/bin/env bash
# Oracle solution: install the fixed module into the app.
set -e
cp "$(dirname "$0")/coupons.py" "${APP_DIR:-/app}/coupons.py"
