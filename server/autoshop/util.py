"""Shared primitives: errors, money, quantities, time and validation.

Money is stored as integer cents. Quantities and labor hours are stored as
integer thousandths ("milli") so that no financial value ever touches a float.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo


class ShopError(Exception):
    """A business-rule or input error that is safe to show to the user."""


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ShopError(f"{field} must be a number")
    try:
        result = Decimal(str(value).strip().replace(",", "").lstrip("$"))
    except InvalidOperation as exc:
        raise ShopError(f"{field} must be a number, got {value!r}") from exc
    if not result.is_finite() or abs(result) > Decimal("1000000000"):
        raise ShopError(f"{field} is out of range")
    return result


def cents(value: Any, field: str = "amount") -> int:
    """Convert a dollar amount to integer cents."""
    return int((_decimal(value, field) * 100).quantize(Decimal(1), ROUND_HALF_UP))


def milli(value: Any, field: str = "quantity") -> int:
    """Convert a quantity or hour figure to integer thousandths."""
    return int((_decimal(value, field) * 1000).quantize(Decimal(1), ROUND_HALF_UP))


def extend(qty_milli: int, unit_cents: int) -> int:
    """Line total in cents, rounded half up."""
    return int((Decimal(qty_milli) * unit_cents / 1000).quantize(Decimal(1), ROUND_HALF_UP))


def percent_of(amount_cents: int, percent: Any) -> int:
    return int((Decimal(amount_cents) * Decimal(str(percent)) / 100).quantize(Decimal(1), ROUND_HALF_UP))


def money(value: int) -> str:
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value) / 100:,.2f}"


def qty(value_milli: int) -> str:
    return f"{value_milli / 1000:g}"


def now(timezone: str) -> datetime:
    """Current shop-local wall-clock time, naive, to the second."""
    return datetime.now(ZoneInfo(timezone)).replace(tzinfo=None, microsecond=0)


def parse_datetime(text: str, field: str = "start") -> datetime:
    try:
        value = datetime.fromisoformat(str(text).strip())
    except ValueError as exc:
        raise ShopError(f"{field} must look like 2027-01-15T09:30") from exc
    if value.tzinfo is not None:
        raise ShopError(f"{field} must be shop-local time without a UTC offset")
    return value.replace(second=0, microsecond=0)


def normalize_phone(text: str) -> str:
    """Normalize to E.164, assuming North America for 10-digit numbers."""
    raw = str(text or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 8 <= len(digits) <= 15:
        return f"+{digits}"
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    raise ShopError(f"not a valid phone number: {raw!r}")


def require_text(value: Any, field: str, limit: int = 500) -> str:
    text = str(value or "").strip()
    if not text:
        raise ShopError(f"{field} is required")
    if len(text) > limit:
        raise ShopError(f"{field} is longer than {limit} characters")
    return text
