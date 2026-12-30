# Coupon discounts don't match the advertised rules

Customers are reporting that coupon discounts at checkout don't match what
we advertise:

- `SAVE10` is advertised as "10% off, up to $20", but on a $300 order it
  took $30 off.
- `WELCOME` is advertised as "$5 off orders of $30 or more", but it also
  applies to smaller orders.
- A coupon can push the total below zero; a total should never go under $0.
- Discounts are rounded to whole cents, half up (a 10.5-cent discount
  becomes 11 cents).

Please make the checkout coupon logic match the advertised rules. Unknown
coupon codes should keep being ignored.
