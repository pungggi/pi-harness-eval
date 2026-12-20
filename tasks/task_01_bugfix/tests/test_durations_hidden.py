from datetime import timedelta
import pytest

from durations import format_duration, parse_duration


def test_negative_compound_hours_minutes() -> None:
    result = parse_duration("-1h30m")
    assert result == timedelta(hours=-1, minutes=-30), f"got {result!r}"


def test_negative_compound_multi_unit_with_spaces() -> None:
    result = parse_duration("-2d 4h 30m 15s")
    assert result == timedelta(days=-2, hours=-4, minutes=-30, seconds=-15), f"got {result!r}"


def test_negative_zero_leading_component() -> None:
    result = parse_duration("-0h30m")
    assert result == timedelta(minutes=-30), f"got {result!r} instead of -30m"


def test_negative_zero_decimal_leading_component() -> None:
    result = parse_duration("-0.0d 15m")
    assert result == timedelta(minutes=-15), f"got {result!r} instead of -15m"


def test_negative_zero_durations() -> None:
    for text in ("-0s", "-0h0m", "+0s"):
        assert parse_duration(text) == timedelta(0), f"expected zero timedelta for {text!r}"


def test_positive_leading_sign_compound() -> None:
    assert parse_duration("+1h30m") == timedelta(hours=1, minutes=30)
    assert parse_duration("  +2m 30s  ") == timedelta(minutes=2, seconds=30)


def test_negative_compound_outer_whitespace() -> None:
    assert parse_duration("  -1h30m  ") == timedelta(seconds=-5400)


@pytest.mark.parametrize("bad", ["- 1h30m", "+ 1h30m", "-\t30s"])
def test_whitespace_after_sign_raises(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(bad)


@pytest.mark.parametrize("bad", ["1h-30m", "-1h-30m", "1h+30m", "-1h+30m", "1h -30m"])
def test_embedded_component_signs_raise(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(bad)


@pytest.mark.parametrize("bad", ["--5s", "+-5s", "-+5s", "++5s", "-", "+"])
def test_repeated_or_bare_signs_raise(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(bad)


def test_negative_compound_round_trip() -> None:
    td = timedelta(days=-2, hours=-3, minutes=-4, seconds=-5, milliseconds=-6)
    formatted = format_duration(td)
    assert formatted == "-2d3h4m5s6ms"
    assert parse_duration(formatted) == td


def test_additive_inverse_compound() -> None:
    pos = parse_duration("1h30m15s")
    neg = parse_duration("-1h30m15s")
    assert pos + neg == timedelta(0)


def test_negative_decimal_compound() -> None:
    assert parse_duration("-1.5h 30m") == timedelta(hours=-2)
    assert parse_duration("-0.25m 15s") == timedelta(seconds=-30)


def test_negative_compound_case_insensitive_units() -> None:
    assert parse_duration("-1H30M500MS") == timedelta(hours=-1, minutes=-30, milliseconds=-500)


@pytest.mark.parametrize("huge", ["999999999999d", "-999999999999d"])
def test_overflow_raises_value_error(huge: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(huge)


def test_non_string_raises_value_error() -> None:
    with pytest.raises(ValueError):
        parse_duration(None)  # type: ignore[arg-type]
