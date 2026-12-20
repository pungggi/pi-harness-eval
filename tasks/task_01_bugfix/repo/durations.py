"""Human-readable duration parsing and formatting utilities."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

UNIT_MICROSECONDS: dict[str, int] = {
    "us": 1,
    "ms": 1_000,
    "s": 1_000_000,
    "m": 60 * 1_000_000,
    "h": 3_600 * 1_000_000,
    "d": 86_400 * 1_000_000,
    "w": 7 * 86_400 * 1_000_000,
}

_FORMAT_UNITS: tuple[tuple[str, int], ...] = (
    ("d", 86_400 * 1_000_000),
    ("h", 3_600 * 1_000_000),
    ("m", 60 * 1_000_000),
    ("s", 1_000_000),
    ("ms", 1_000),
    ("us", 1),
)

_TOKEN_RE = re.compile(r"\s*([+-]?\d+(?:\.\d+)?)\s*([a-zA-Z]+)\s*")


def _component_microseconds(number_text: str, unit_text: str) -> int:
    """Convert a single numeric value and unit string into integer microseconds."""
    unit_key = unit_text.lower()
    if unit_key not in UNIT_MICROSECONDS:
        raise ValueError(f"Unknown duration unit: {unit_text!r}")

    try:
        amount = Decimal(number_text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid duration number: {number_text!r}") from exc

    scaled = amount * Decimal(UNIT_MICROSECONDS[unit_key])
    return int(scaled.to_integral_value(rounding=ROUND_HALF_UP))


def parse_duration(text: str) -> timedelta:
    """Parse a human-readable duration string into a ``datetime.timedelta``.

    Grammar: ``[sign] component (whitespace? component)*`` where an optional
    leading ``+`` or ``-`` applies to the entire duration and each component
    consists of a non-negative integer or decimal followed by a unit suffix.
    """
    if not isinstance(text, str):
        raise ValueError(f"Duration must be a string, got {type(text).__name__}")

    stripped = text.strip()
    if not stripped:
        raise ValueError("Duration string must not be empty")

    total_us = 0
    pos = 0
    length = len(stripped)

    while pos < length:
        match = _TOKEN_RE.match(stripped, pos)
        if match is None:
            raise ValueError(f"Invalid duration syntax near {stripped[pos:]!r}")
        total_us += _component_microseconds(match.group(1), match.group(2))
        pos = match.end()

    try:
        return timedelta(microseconds=total_us)
    except OverflowError as exc:
        raise ValueError("Duration exceeds datetime.timedelta range") from exc


def format_duration(value: timedelta) -> str:
    """Format a ``datetime.timedelta`` as a compact compound duration string."""
    if not isinstance(value, timedelta):
        raise ValueError(f"Expected timedelta, got {type(value).__name__}")

    total_us = (value.days * 86_400 + value.seconds) * 1_000_000 + value.microseconds
    if total_us == 0:
        return "0s"

    sign = "-" if total_us < 0 else ""
    remaining = -total_us if total_us < 0 else total_us

    parts: list[str] = []
    for unit, unit_us in _FORMAT_UNITS:
        count, remaining = divmod(remaining, unit_us)
        if count:
            parts.append(f"{count}{unit}")

    return sign + "".join(parts)
