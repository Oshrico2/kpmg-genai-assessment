"""Israeli ID (Teudat Zehut) check-digit validation. Format/checksum only — never identity proof."""

from __future__ import annotations


def is_valid_israeli_id(value: str) -> bool:
    """True for a 9-digit string whose Luhn-style check digit is valid. Leading zeros are significant."""
    if not isinstance(value, str) or len(value) != 9 or not value.isascii() or not value.isdigit():
        return False
    total = 0
    for i, ch in enumerate(value):
        n = int(ch) * (1 if i % 2 == 0 else 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def make_valid_israeli_id(prefix8: str) -> str:
    """Append the check digit to an 8-digit prefix (used to create synthetic test identities)."""
    if len(prefix8) != 8 or not prefix8.isdigit():
        raise ValueError("prefix must be 8 digits")
    for d in "0123456789":
        if is_valid_israeli_id(prefix8 + d):
            return prefix8 + d
    raise AssertionError("unreachable")
