import importlib
import pytest

import billing
from billing import (
    Invoice,
    LineItem,
    Subscription,
    calculate_invoice_total,
    calculate_renewal_charge,
)


def _import_pricing():
    try:
        mod = importlib.import_module("billing.pricing")
    except ModuleNotFoundError as exc:
        pytest.fail(f"billing.pricing module is missing: {exc}")
    return mod


def _import_reporting():
    try:
        mod = importlib.import_module("billing.reporting")
    except ModuleNotFoundError as exc:
        pytest.fail(f"billing.reporting module is missing: {exc}")
    return mod


def test_top_level_exports_match_submodules() -> None:
    pricing = _import_pricing()
    reporting = _import_reporting()
    for name in (
        "InvalidCouponError",
        "compute_discount",
        "compute_tax",
        "price_invoice",
        "price_subscription",
        "build_billing_report",
    ):
        assert hasattr(billing, name), f"billing missing export {name}"

    assert billing.InvalidCouponError is pricing.InvalidCouponError
    assert billing.compute_discount is pricing.compute_discount
    assert billing.compute_tax is pricing.compute_tax
    assert billing.build_billing_report is reporting.build_billing_report
    assert issubclass(pricing.InvalidCouponError, ValueError)


def test_empty_and_unknown_coupon_raise_invalid_coupon_error() -> None:
    pricing = _import_pricing()
    InvalidCouponError = pricing.InvalidCouponError
    compute_discount = pricing.compute_discount

    for empty in ("", "   ", "\t"):
        with pytest.raises(InvalidCouponError, match="Coupon code must not be empty"):
            compute_discount(1000, empty)

    with pytest.raises(InvalidCouponError, match="Unknown coupon code: 'NOPE'"):
        compute_discount(1000, "NOPE")

    with pytest.raises(InvalidCouponError):
        calculate_invoice_total([LineItem("x", 1000, 1)], coupon_code="NOPE")

    with pytest.raises(InvalidCouponError):
        calculate_renewal_charge(1000, 1, coupon_code="  ")


def test_compute_discount_existing_and_negative() -> None:
    compute_discount = _import_pricing().compute_discount
    assert compute_discount(0, None) == 0
    assert compute_discount(255, "SAVE10") == 26
    assert compute_discount(250, "SAVE20") == 50
    assert compute_discount(350, "FLAT500") == 350
    assert compute_discount(900, "FLAT500") == 500
    with pytest.raises(ValueError):
        compute_discount(-1, None)


def test_compute_discount_tiered_boundaries_and_half_up() -> None:
    compute_discount = _import_pricing().compute_discount
    # Under 5000: 5%
    assert compute_discount(4999, "TIERED") == 250  # 249.95 -> 250
    assert compute_discount(10, "TIERED") == 1      # 0.5 -> 1 (half-up)
    # 5000..19999: 10%
    assert compute_discount(5000, "TIERED") == 500
    assert compute_discount(19999, "TIERED") == 2000  # 1999.9 -> 2000
    # >= 20000: 20%
    assert compute_discount(20000, "TIERED") == 4000
    assert compute_discount(25005, "TIERED") == 5001


def test_compute_tax_regions_and_validation() -> None:
    compute_tax = _import_pricing().compute_tax
    assert compute_tax(1000, "US") == 80
    assert compute_tax(1000, "EU") == 200
    assert compute_tax(1000, "UK") == 200
    assert compute_tax(1000, "CA") == 130
    assert compute_tax(1000, "FREE") == 0
    assert compute_tax(625, "US") == 50
    assert compute_tax(63, "US") == 5
    assert compute_tax(69, "US") == 6
    with pytest.raises(ValueError):
        compute_tax(-1, "US")
    with pytest.raises(ValueError):
        compute_tax(1000, "AU")


def test_tiered_coupon_works_in_invoice_and_subscription() -> None:
    items = [LineItem(sku="pro", unit_price_cents=10000, quantity=2)]
    inv = calculate_invoice_total(items, region="CA", coupon_code="TIERED")
    assert inv == {
        "subtotal_cents": 20000,
        "discount_cents": 4000,
        "tax_cents": 2080,
        "total_cents": 18080,
    }

    sub = calculate_renewal_charge(2500, 2, region="CA", coupon_code="TIERED")
    assert sub == {
        "subtotal_cents": 5000,
        "discount_cents": 500,
        "tax_cents": 585,
        "total_cents": 5085,
    }


def test_regression_mixed_taxable_invoice_with_discount() -> None:
    items = [
        LineItem(sku="hw", unit_price_cents=3000, quantity=1, taxable=True),
        LineItem(sku="ebook", unit_price_cents=1000, quantity=1, taxable=False),
    ]
    res = calculate_invoice_total(items, region="UK", coupon_code="SAVE20")
    assert res == {
        "subtotal_cents": 4000,
        "discount_cents": 800,
        "tax_cents": 480,
        "total_cents": 3680,
    }


def test_regression_empty_invoice_items() -> None:
    res = calculate_invoice_total([], region="US", coupon_code="FLAT500")
    assert res == {
        "subtotal_cents": 0,
        "discount_cents": 0,
        "tax_cents": 0,
        "total_cents": 0,
    }


def test_tax_exempt_flag_and_region_validation() -> None:
    items = [LineItem(sku="svc", unit_price_cents=10000, quantity=1, taxable=True)]
    res = calculate_invoice_total(items, region="EU", coupon_code="SAVE10", tax_exempt=True)
    assert res == {
        "subtotal_cents": 10000,
        "discount_cents": 1000,
        "tax_cents": 0,
        "total_cents": 9000,
    }

    sub_res = calculate_renewal_charge(2000, 3, region="CA", tax_exempt=True)
    assert sub_res == {
        "subtotal_cents": 6000,
        "discount_cents": 0,
        "tax_cents": 0,
        "total_cents": 6000,
    }

    with pytest.raises(ValueError):
        calculate_invoice_total(items, region="INVALID", tax_exempt=True)
    with pytest.raises(ValueError):
        calculate_renewal_charge(2000, 1, region="INVALID", tax_exempt=True)


def test_models_default_and_positional_compatibility() -> None:
    inv_default = Invoice("c1", (LineItem("a", 100, 1),), "US", None)
    assert inv_default.tax_exempt is False

    sub_default = Subscription("c1", 1000, 2, "EU", "SAVE10")
    assert sub_default.tax_exempt is False


def test_price_invoice_and_price_subscription() -> None:
    invoicing = importlib.import_module("billing.invoicing")
    subscriptions = importlib.import_module("billing.subscriptions")
    assert hasattr(invoicing, "price_invoice"), "billing.invoicing missing price_invoice"
    assert hasattr(subscriptions, "price_subscription"), (
        "billing.subscriptions missing price_subscription"
    )

    inv = Invoice(
        customer_id="c1",
        items=(LineItem("plan", 5000, 1),),
        region="EU",
        coupon_code="TIERED",
        tax_exempt=True,
    )
    assert invoicing.price_invoice(inv) == {
        "subtotal_cents": 5000,
        "discount_cents": 500,
        "tax_cents": 0,
        "total_cents": 4500,
    }

    sub = Subscription(
        customer_id="c2",
        plan_price_cents=1000,
        seats=4,
        region="US",
        coupon_code="TIERED",
        tax_exempt=False,
    )
    assert subscriptions.price_subscription(sub) == {
        "subtotal_cents": 4000,
        "discount_cents": 200,
        "tax_cents": 304,
        "total_cents": 4104,
    }


def test_build_billing_report_empty() -> None:
    build_billing_report = _import_reporting().build_billing_report
    assert build_billing_report([]) == {
        "invoice_count": 0,
        "subscription_count": 0,
        "subtotal_cents": 0,
        "discount_cents": 0,
        "tax_cents": 0,
        "total_cents": 0,
        "by_region": {},
    }


def test_build_billing_report_combined() -> None:
    build_billing_report = _import_reporting().build_billing_report
    invoices = [
        Invoice(
            customer_id="c1",
            items=(LineItem("a", 10000, 2),),
            region="US",
            coupon_code="TIERED",
        ),
        Invoice(
            customer_id="c2",
            items=(LineItem("b", 5000, 1),),
            region="EU",
            tax_exempt=True,
        ),
    ]
    subscriptions = [
        Subscription(
            customer_id="c3",
            plan_price_cents=2500,
            seats=2,
            region="US",
            coupon_code="FLAT500",
        ),
    ]
    report = build_billing_report(invoices, subscriptions)
    assert report == {
        "invoice_count": 2,
        "subscription_count": 1,
        "subtotal_cents": 30000,
        "discount_cents": 4500,
        "tax_cents": 1640,
        "total_cents": 27140,
        "by_region": {
            "US": {"count": 2, "total_cents": 22140},
            "EU": {"count": 1, "total_cents": 5000},
        },
    }


def _patch_pricing_helper(
    monkeypatch: pytest.MonkeyPatch,
    pricing: object,
    consumer: object,
    helper_name: str,
    replacement: object,
) -> None:
    original = getattr(pricing, helper_name)
    monkeypatch.setattr(pricing, helper_name, replacement)
    for attr_name, attr_value in list(vars(consumer).items()):
        if attr_value is original:
            monkeypatch.setattr(consumer, attr_name, replacement)


def test_invoicing_delegates_to_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    pricing = _import_pricing()
    invoicing = importlib.import_module("billing.invoicing")
    discount_calls: list[tuple[int, str | None]] = []
    tax_calls: list[tuple[int, str]] = []

    def fake_discount(subtotal_cents: int, coupon_code: str | None) -> int:
        discount_calls.append((subtotal_cents, coupon_code))
        return 111

    def fake_tax(taxable_cents: int, region: str) -> int:
        tax_calls.append((taxable_cents, region))
        return 222

    _patch_pricing_helper(monkeypatch, pricing, invoicing, "compute_discount", fake_discount)
    _patch_pricing_helper(monkeypatch, pricing, invoicing, "compute_tax", fake_tax)

    res = calculate_invoice_total(
        [LineItem(sku="item", unit_price_cents=1000, quantity=1)],
        region="US",
        coupon_code="SAVE10",
    )
    assert discount_calls == [(1000, "SAVE10")]
    assert tax_calls and tax_calls[-1] == (889, "US")
    assert res == {
        "subtotal_cents": 1000,
        "discount_cents": 111,
        "tax_cents": 222,
        "total_cents": 1111,
    }


def test_subscriptions_delegates_to_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    pricing = _import_pricing()
    subscriptions = importlib.import_module("billing.subscriptions")
    discount_calls: list[tuple[int, str | None]] = []
    tax_calls: list[tuple[int, str]] = []

    def fake_discount(subtotal_cents: int, coupon_code: str | None) -> int:
        discount_calls.append((subtotal_cents, coupon_code))
        return 137

    def fake_tax(taxable_cents: int, region: str) -> int:
        tax_calls.append((taxable_cents, region))
        return 249

    _patch_pricing_helper(monkeypatch, pricing, subscriptions, "compute_discount", fake_discount)
    _patch_pricing_helper(monkeypatch, pricing, subscriptions, "compute_tax", fake_tax)

    res = calculate_renewal_charge(1000, 2, region="EU", coupon_code="SAVE20")
    assert discount_calls == [(2000, "SAVE20")]
    assert tax_calls and tax_calls[-1] == (1863, "EU")
    assert res == {
        "subtotal_cents": 2000,
        "discount_cents": 137,
        "tax_cents": 249,
        "total_cents": 2112,
    }
