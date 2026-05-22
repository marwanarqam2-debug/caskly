"""Parsing and formatting of the scaled-integer values Caskly stores.

Money is integer USD cents. Physical quantities are stored as scaled
integers too (grams, millilitres, Brix x10, pH x100, hectares x1000)
so arithmetic never goes through binary floats. The CLI accepts
human decimals and converts exactly via :class:`decimal.Decimal`.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from caskly.errors import ValidationError

_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string with seconds precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def require_text(value: str | None, field: str, *, max_len: int = 200) -> str:
    if value is None or not value.strip():
        raise ValidationError(f"{field} is required")
    text = value.strip()
    if len(text) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return text


def optional_text(value: str | None, *, max_len: int = 1000) -> str:
    if value is None:
        return ""
    text = value.strip()
    if len(text) > max_len:
        raise ValidationError(f"text must be at most {max_len} characters")
    return text


def require_code(value: str, field: str = "code") -> str:
    code = require_text(value, field, max_len=64)
    if not _CODE_RE.match(code):
        raise ValidationError(
            f"{field} {code!r} may only contain letters, digits, '.', '_' and '-'"
        )
    return code


def require_choice(value: str, field: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ValidationError(f"{field} must be one of: {', '.join(choices)}")
    return value


def parse_date(value: str, field: str = "date") -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD)") from None


def parse_scaled(
    value: str,
    field: str,
    scale: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Parse a decimal string into an integer scaled by ``scale``.

    ``parse_scaled("21.5", "brix", 10)`` returns ``215``. Values with
    more precision than the scale can represent are rejected rather
    than silently rounded.
    """
    try:
        number = Decimal(value.strip())
    except (InvalidOperation, AttributeError):
        raise ValidationError(f"{field} must be a number") from None
    if not number.is_finite():
        raise ValidationError(f"{field} must be a finite number")
    scaled = number * scale
    if scaled != scaled.to_integral_value():
        places = len(str(scale)) - 1
        raise ValidationError(f"{field} allows at most {places} decimal places")
    result = int(scaled)
    if minimum is not None and result < minimum:
        raise ValidationError(
            f"{field} must be at least {format_scaled(minimum, scale)}"
        )
    if maximum is not None and result > maximum:
        raise ValidationError(
            f"{field} must be at most {format_scaled(maximum, scale)}"
        )
    return result


def format_scaled(value: int, scale: int) -> str:
    """Inverse of :func:`parse_scaled`, trimming trailing zeros."""
    if scale == 1:
        return str(value)
    places = len(str(scale)) - 1
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), scale)
    frac_text = f"{frac:0{places}d}".rstrip("0")
    if frac_text:
        return f"{sign}{whole}.{frac_text}"
    return f"{sign}{whole}"


def parse_money(value: str, field: str = "amount") -> int:
    """Parse a USD amount like ``12.50`` into integer cents."""
    return parse_scaled(value, field, 100)


def format_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    dollars, rest = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{rest:02d}"


def require_int(
    value: int,
    field: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}")
    return value


def div_half_up(numerator: int, denominator: int) -> int:
    """Exact integer division rounded half-up (away from zero).

    Money and tariff paths used ``round(a / b)``, which routes
    through binary floats and rounds halves to even -- 2.5 cents
    became 2, contradicting the half-up rule the rest of the
    ledger states. This is the one replacement: integer-only,
    halves away from zero, so a stored cent never depends on
    how a float happened to fall.
    """
    if denominator == 0:
        raise ValidationError("division by zero in scaled arithmetic")
    sign = -1 if (numerator < 0) != (denominator < 0) else 1
    quotient = (2 * abs(numerator) + abs(denominator)) // (2 * abs(denominator))
    return sign * quotient


def percent(part: int, whole: int, *, places: int = 1) -> float:
    """Percentage for display/JSON; 0 when whole is 0.

    Rounded half-up with integer arithmetic only: the scaled
    numerator is divided once, so a value like 2.675% rounds the
    way the ledger reads instead of the way binary floats fall.
    The float is only the JSON carrier for an already-exact
    decimal, never an intermediate.
    """
    if whole == 0:
        return 0.0
    scale: int = 10**places
    sign = -1 if (part < 0) != (whole < 0) else 1
    scaled = (abs(part) * 100 * scale * 2 + abs(whole)) // (2 * abs(whole))
    result: float = sign * scaled / scale
    return result
