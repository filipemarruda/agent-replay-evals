"""Checkout coupon logic for a fictional shop. All amounts are in cents."""


def apply_coupon(subtotal_cents: int, coupon: str | None) -> int:
    """Returns the total in cents after applying `coupon` to the subtotal."""
    if coupon == "SAVE10":
        discount = round(subtotal_cents * 0.10)
    elif coupon == "WELCOME":
        discount = 500
    else:
        discount = 0
    return subtotal_cents - discount
