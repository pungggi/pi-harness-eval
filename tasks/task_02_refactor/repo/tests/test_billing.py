import unittest

from billing import (
    Invoice,
    LineItem,
    Subscription,
    calculate_invoice_total,
    calculate_renewal_charge,
)


class TestBillingVisible(unittest.TestCase):
    def test_invoice_basic(self) -> None:
        items = [
            LineItem(sku="widget", unit_price_cents=1000, quantity=2),
            LineItem(sku="book", unit_price_cents=500, quantity=1, taxable=False),
        ]
        result = calculate_invoice_total(items, region="US", coupon_code="SAVE10")
        self.assertEqual(result["subtotal_cents"], 2500)
        self.assertEqual(result["discount_cents"], 250)
        self.assertEqual(result["tax_cents"], 144)
        self.assertEqual(result["total_cents"], 2394)

    def test_renewal_basic(self) -> None:
        result = calculate_renewal_charge(1500, 4, region="EU", coupon_code="FLAT500")
        self.assertEqual(
            result,
            {
                "subtotal_cents": 6000,
                "discount_cents": 500,
                "tax_cents": 1100,
                "total_cents": 6600,
            },
        )

    def test_models_construct(self) -> None:
        inv = Invoice(
            customer_id="cust-1",
            items=(LineItem(sku="a", unit_price_cents=100, quantity=1),),
        )
        sub = Subscription(customer_id="cust-1", plan_price_cents=1000, seats=3)
        self.assertEqual(inv.region, "US")
        self.assertEqual(sub.seats, 3)

    def test_invalid_region_and_coupon(self) -> None:
        with self.assertRaises(ValueError):
            calculate_renewal_charge(1000, 1, region="JP")
        with self.assertRaises(ValueError):
            calculate_renewal_charge(1000, 1, coupon_code="BOGUS")


if __name__ == "__main__":
    unittest.main()
