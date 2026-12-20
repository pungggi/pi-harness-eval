"""Data models for invoices and subscriptions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LineItem:
    """Single billable line item priced in integer cents."""

    sku: str
    unit_price_cents: int
    quantity: int
    taxable: bool = True

    def __post_init__(self) -> None:
        if not self.sku or not self.sku.strip():
            raise ValueError("LineItem sku must not be empty")
        if self.unit_price_cents < 0:
            raise ValueError("unit_price_cents must be non-negative")
        if self.quantity < 1:
            raise ValueError("quantity must be at least 1")


@dataclass(frozen=True)
class Invoice:
    """Customer invoice containing one or more line items."""

    customer_id: str
    items: tuple[LineItem, ...]
    region: str = "US"
    coupon_code: str | None = None

    def __post_init__(self) -> None:
        if not self.customer_id or not self.customer_id.strip():
            raise ValueError("customer_id must not be empty")


@dataclass(frozen=True)
class Subscription:
    """Seat-based recurring subscription."""

    customer_id: str
    plan_price_cents: int
    seats: int
    region: str = "US"
    coupon_code: str | None = None

    def __post_init__(self) -> None:
        if not self.customer_id or not self.customer_id.strip():
            raise ValueError("customer_id must not be empty")
        if self.plan_price_cents < 0:
            raise ValueError("plan_price_cents must be non-negative")
        if self.seats < 1:
            raise ValueError("seats must be at least 1")
