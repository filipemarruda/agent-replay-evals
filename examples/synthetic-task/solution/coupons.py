"""Checkout coupon logic for a fictional shop. All amounts are in cents."""

from decimal import ROUND_HALF_UP, Decimal


def apply_coupon(subtotal_cents: int, coupon: str | None) -> int:
    """Returns the total in cents after applying `coupon` to the subtotal."""
    if coupon == "SAVE10":
        discount = int((Decimal(subtotal_cents) * Decimal("0.10")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
        discount = min(discount, 2000)
    elif coupon == "WELCOME" and subtotal_cents >= 3000:
        discount = 500
    else:
        discount = 0
    return max(0, subtotal_cents - discount)
