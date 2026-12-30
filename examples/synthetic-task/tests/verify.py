"""Hidden verifier for the synthetic example task.

In a real task the agent never sees this file. It imports the submitted
`coupons` module from APP_DIR and checks the advertised rules, including
cases the instruction implies but does not spell out as examples.
Exit code 0 = solved (score 1); anything else = score 0.
"""

import importlib.util
import os
import sys
from pathlib import Path

APP = Path(os.environ.get("APP_DIR", "/app"))
spec = importlib.util.spec_from_file_location("coupons", APP / "coupons.py")
coupons = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coupons)
apply_coupon = coupons.apply_coupon

CASES = [
    # (subtotal_cents, coupon, expected_total_cents)
    (30000, "SAVE10", 28000),   # 10% would be $30; capped at $20
    (10000, "SAVE10", 9000),    # under the cap: plain 10%
    (20000, "SAVE10", 18000),   # exactly at the cap
    (105, "SAVE10", 94),        # $0.105 discount rounds half up to $0.11
    (5000, "WELCOME", 4500),    # $5 off, minimum met
    (3000, "WELCOME", 2500),    # minimum is inclusive
    (2999, "WELCOME", 2999),    # below the $30 minimum: no discount
    (400, "WELCOME", 400),      # below minimum and would go negative
    (10000, "NOPE", 10000),     # unknown coupon is ignored
    (10000, None, 10000),       # no coupon
    (0, "SAVE10", 0),           # empty cart stays at zero
]

failures = []
for subtotal, coupon, expected in CASES:
    got = apply_coupon(subtotal, coupon)
    if got != expected:
        failures.append(f"apply_coupon({subtotal}, {coupon!r}) = {got}, expected {expected}")

if failures:
    print("FAILED:")
    print("\n".join(failures))
    sys.exit(1)
print(f"all {len(CASES)} verifier cases passed")
