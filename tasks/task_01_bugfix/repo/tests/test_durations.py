from datetime import timedelta
import unittest

from durations import format_duration, parse_duration


class TestDurationsVisible(unittest.TestCase):
    def test_single_units(self) -> None:
        self.assertEqual(parse_duration("30s"), timedelta(seconds=30))
        self.assertEqual(parse_duration("500ms"), timedelta(milliseconds=500))
        self.assertEqual(parse_duration("2w"), timedelta(weeks=2))

    def test_compound_positive(self) -> None:
        self.assertEqual(
            parse_duration("1h30m"),
            timedelta(hours=1, minutes=30),
        )
        self.assertEqual(
            parse_duration("2d 4h 15m"),
            timedelta(days=2, hours=4, minutes=15),
        )

    def test_decimal_and_zero(self) -> None:
        self.assertEqual(parse_duration("1.5h"), timedelta(hours=1, minutes=30))
        self.assertEqual(parse_duration("0s"), timedelta(0))

    def test_single_negative(self) -> None:
        self.assertEqual(parse_duration("-15s"), timedelta(seconds=-15))

    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(timedelta(0)), "0s")
        self.assertEqual(format_duration(timedelta(hours=1, minutes=30)), "1h30m")
        self.assertEqual(format_duration(timedelta(seconds=-45)), "-45s")

    def test_invalid_inputs(self) -> None:
        for bad in ("", "   ", "10", "10x", "1h foo"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_duration(bad)


if __name__ == "__main__":
    unittest.main()
