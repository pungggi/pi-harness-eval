"""Subscription renewal pricing calculations."""

from __future__ import annotations

_TAX_RATES_BPS: dict[str, int] = {
    "US": 800,
    "EU": 2000,
    "UK": 2000,
    "CA": 1300,
    "FREE": 0,
}


def calculate_renewal_charge(
    plan_price_cents: int,
    seats: int,
    region: str = "US",
    coupon_code: str | None = None,
) -> dict[str, int]:
    """Calculate subtotal, discount, tax, and total cents for a renewal."""
    if plan_price_cents < 0:
        raise ValueError("plan_price_cents must be non-negative")
    if seats < 1:
        raise ValueError("seats must be at least 1")
    if region not in _TAX_RATES_BPS:
        raise ValueError(f"Unknown region: {region!r}")

    subtotal_cents = plan_price_cents * seats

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

    taxable_cents = subtotal_cents - discount_cents
    rate_bps = _TAX_RATES_BPS[region]
    tax_cents = (taxable_cents * rate_bps + 5000) // 10000
    total_cents = taxable_cents + tax_cents
    return {
        "subtotal_cents": subtotal_cents,
        "discount_cents": discount_cents,
        "tax_cents": tax_cents,
        "total_cents": total_cents,
    }
