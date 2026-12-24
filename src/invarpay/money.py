"""Money as whole numbers of the smallest unit (paise). No floating point anywhere."""

from __future__ import annotations

import re

# Digits after the point. Everything else has two.
_DIGITS = {"JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "KWD": 3, "OMR": 3}
_SIGNS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}
_AMOUNT = re.compile(r"^(-?)[₹$€£]?(\d+)(?:\.(\d+))?$")


def digits(currency: str) -> int:
    return _DIGITS.get(currency.upper(), 2)


def parse(text: str, currency: str = "INR") -> int:
    """Read "1,499.00" as 149900. More digits than the currency has are an error, not a rounding."""
    match = _AMOUNT.match(text.replace(",", "").replace(" ", ""))
    if not match:
        raise ValueError(f"Not an amount: {text!r}")
    sign, whole, fraction = match.group(1), match.group(2), match.group(3) or ""
    places = digits(currency)
    if len(fraction) > places and fraction[places:].strip("0"):
        raise ValueError(f"{text!r} has more digits after the point than {currency} allows")
    value = int(whole) * 10**places + int((fraction[:places] or "0").ljust(places, "0") or 0)
    return int(-value if sign else value)


def show(amount: int, currency: str = "INR") -> str:
    """149900 becomes ₹1,499.00. Rupees are grouped the Indian way: ₹1,23,456.00."""
    currency = currency.upper()
    places = digits(currency)
    whole, part = divmod(abs(amount), 10**places)
    text = str(whole)
    if currency == "INR" and len(text) > 3:
        head, tail = text[:-3], text[-3:]
        head = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head)
        text = f"{head},{tail}"
    else:
        text = f"{whole:,}"
    fraction = f".{part:0{places}d}" if places else ""
    sign = _SIGNS.get(currency, f"{currency} ")
    return f"{'-' if amount < 0 else ''}{sign}{text}{fraction}"


def share(amount: int, basis_points: int) -> int:
    """A percentage of an amount, in hundredths of a percent, rounded half up."""
    return (abs(amount) * basis_points + 5000) // 10_000 * (1 if amount >= 0 else -1)
