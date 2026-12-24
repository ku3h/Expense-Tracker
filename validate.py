"""Checks what clients send. Each function returns the cleaned value, or raises Invalid with a message for the client."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation

TITLE_LONGEST = 100  # the same limits as the columns in database.py
CATEGORY_LONGEST = 50
AMOUNT_MOST = Decimal("99999999.99")  # the largest amount a DECIMAL(10, 2) column holds
CENT = Decimal("0.01")
FIELDS = ("title", "amount", "category", "date")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ISO_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})")
SEARCH_LONGEST = 100


class Invalid(Exception):
    """The client sent something the app can't use. The message goes back to them with status 400."""


def is_control(ch):
    """Characters that act instead of showing: control codes, C1 ones included (U+009B starts an escape sequence,
    as ESC [ does), and the marks that reverse the direction of text, which can make "Lunch<U+202E>gnp.exe"
    show as "Lunchexe.png"."""
    code = ord(ch)
    return code < 32 or 127 <= code <= 159 or 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069


def text(value, name, longest):
    if not isinstance(value, str):
        raise Invalid(f"{name} must be text")
    value = " ".join(value.split())  # trims it, and turns tabs, line breaks and runs of spaces into one space
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # a lone half of an emoji, which JSON allows but the database doesn't
        raise Invalid(f"{name} has characters that aren't valid text") from None
    if any(is_control(ch) for ch in value):
        raise Invalid(f"{name} can't contain control characters")
    if len(value) > longest:
        raise Invalid(f"{name} can be at most {longest} characters")
    return value


def title(value):
    value = "" if value is None else text(value, "title", TITLE_LONGEST)
    if not value:
        raise Invalid("title is required")
    return value


def category(value):
    """Categories are kept in lowercase, so "Food" and "food" count as one. Empty means none."""
    if value is None:
        return None
    return text(value, "category", CATEGORY_LONGEST).lower() or None


def amount(value, name="amount"):
    """A positive amount of money with at most 2 decimal places, as a Decimal so the cents stay exact."""
    if value is None:
        raise Invalid(f"{name} is required")
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, str)):
        raise Invalid(f"{name} must be a number, like 12.50")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise Invalid(f"{name} must be a number, like 12.50") from None
    if not number.is_finite():  # NaN or Infinity
        raise Invalid(f"{name} must be a number, like 12.50")
    if number <= 0:
        raise Invalid(f"{name} must be more than 0")
    if number > AMOUNT_MOST:
        raise Invalid(f"{name} can be at most 99999999.99")
    if number != number.quantize(CENT):
        raise Invalid(f"{name} can have at most 2 decimal places")
    return number.quantize(CENT)


def day(value, name="date"):
    """A date written like 2026-12-23."""
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value.strip()):
        raise Invalid(f"{name} must be a date like 2026-12-23")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise Invalid(f"{name} isn't a real date: {value.strip()}") from None


def month(value):
    """A month written like 2026-12, as the date of its first day."""
    found = ISO_MONTH.fullmatch(value.strip()) if isinstance(value, str) else None
    if not found or not 1 <= int(found[2]) <= 12 or int(found[1]) < 1:
        raise Invalid("month must look like 2026-12")
    return date(int(found[1]), int(found[2]), 1)


def whole(value, name, low, high):
    """A whole number from low to high, written as text (as in a query string)."""
    if not re.fullmatch(r"[0-9]{1,10}", value.strip()) or not low <= int(value) <= high:
        raise Invalid(f"{name} must be a whole number from {low} to {high}")
    return int(value)


def search(value):
    """Words to look for in titles."""
    value = text(value, "q", SEARCH_LONGEST)
    if not value:
        raise Invalid("q can't be empty")
    return value

def budget(data):
    """The monthly limit from a JSON body like {"monthly_limit": 300}."""
    if not isinstance(data, dict):
        raise Invalid('Send the budget as a JSON object, like {"monthly_limit": 300}')
    for name in data:
        if name not in ("monthly_limit", "category"):  # a category sent back with a budget is ignored
            raise Invalid(f"Unknown field: {name[:50]}. A budget has a monthly_limit.")
    return amount(data.get("monthly_limit"), "monthly_limit")


def expense(data, partial=False):
    """The fields of an expense from a JSON body. With partial=True (for edits), only the fields that were sent."""
    if not isinstance(data, dict):
        raise Invalid('Send the expense as a JSON object, like {"title": "Lunch", "amount": 12.50}')
    for name in data:
        if name not in FIELDS and name != "id":  # an id sent back with an expense is ignored
            raise Invalid(f"Unknown field: {name[:50]}. An expense has a title, amount, category and date.")
    fields = {}
    if not partial or "title" in data:
        fields["title"] = title(data.get("title"))
    if not partial or "amount" in data:
        fields["amount"] = amount(data.get("amount"))
    if "category" in data:
        fields["category"] = category(data["category"])
    if data.get("date") is not None:
        fields["date"] = day(data["date"])
    elif partial and "date" in data:
        raise Invalid("date can't be empty")
    return fields
