"""Invoice pricing calculations."""

from __future__ import annotations

from collections.abc import Sequence

from billing.models import LineItem

_TAX_RATES_BPS: dict[str, int] = {
    "US": 800,
    "EU": 2000,
    "UK": 2000,
    "CA": 1300,
    "FREE": 0,
}


def calculate_invoice_total(
    items: Sequence[LineItem],
    region: str = "US",
    coupon_code: str | None = None,
) -> dict[str, int]:
    """Calculate subtotal, discount, tax, and total cents for line items."""
    if region not in _TAX_RATES_BPS:
        raise ValueError(f"Unknown region: {region!r}")

    subtotal_cents = sum(item.unit_price_cents * item.quantity for item in items)
    taxable_subtotal = sum(
        item.unit_price_cents * item.quantity for item in items if item.taxable
    )

    if coupon_code is None:
        discount_cents = 0
    elif coupon_code == "SAVE10":
        discount_cents = (subtotal_cents * 1000 + 5000) // 10000
    elif coupon_code == "SAVE20":
        discount_cents = (subtotal_cents * 2000 + 5000) // 10000
    elif coupon_code == "FLAT500":
        discount_cents = min(500, subtotal_cents)
    else:
        raise ValueError(f"Unknown coupon code: {coupon_code!r}")

    if subtotal_cents == 0:
        taxable_after_discount = 0
    else:
        taxable_discount = (
            discount_cents * taxable_subtotal + subtotal_cents // 2
        ) // subtotal_cents
        taxable_after_discount = taxable_subtotal - taxable_discount

    rate_bps = _TAX_RATES_BPS[region]
    tax_cents = (taxable_after_discount * rate_bps + 5000) // 10000
    total_cents = subtotal_cents - discount_cents + tax_cents
    return {
        "subtotal_cents": subtotal_cents,
        "discount_cents": discount_cents,
        "tax_cents": tax_cents,
        "total_cents": total_cents,
    }
