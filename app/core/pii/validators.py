"""Checksum and format validators used by the PII detectors."""

import re

_SEPARATORS = re.compile(r"[ -]")
_ASCII_DIGITS = re.compile(r"[0-9]+")
_PAN_ENTITIES = frozenset("PCHFATBLJG")

_VERHOEFF_MULTIPLICATION = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_PERMUTATION = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_VERHOEFF_INVERSE = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def _digits_without_separators(value: str) -> str:
    return _SEPARATORS.sub("", value)


def luhn_valid(value: str) -> bool:
    """Return whether an ASCII digit string has a valid Luhn checksum."""
    digits = _digits_without_separators(value)
    if not _ASCII_DIGITS.fullmatch(digits):
        return False

    checksum = 0
    for index, character in enumerate(reversed(digits)):
        digit = int(character)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def verhoeff_valid(value: str) -> bool:
    """Return whether an ASCII digit string has a valid Verhoeff checksum."""
    digits = _digits_without_separators(value)
    if not _ASCII_DIGITS.fullmatch(digits):
        return False

    checksum = 0
    for index, character in enumerate(reversed(digits)):
        digit = int(character)
        checksum = _VERHOEFF_MULTIPLICATION[checksum][
            _VERHOEFF_PERMUTATION[index % 8][digit]
        ]
    return checksum == 0


def verhoeff_check_digit(value: str) -> str:
    """Return the Verhoeff check digit to append to an ASCII digit string."""
    digits = _digits_without_separators(value)
    if not _ASCII_DIGITS.fullmatch(digits):
        raise ValueError("Verhoeff input must contain only ASCII digits")

    checksum = 0
    for index, character in enumerate(reversed(digits)):
        digit = int(character)
        checksum = _VERHOEFF_MULTIPLICATION[checksum][
            _VERHOEFF_PERMUTATION[(index + 1) % 8][digit]
        ]
    return str(_VERHOEFF_INVERSE[checksum])


def pan_entity_valid(value: str) -> bool:
    """Return whether a PAN has the specified format and entity character."""
    normalized = value.upper()
    return (
        len(value) == 10
        and value.isascii()
        and normalized[3] in _PAN_ENTITIES
        and normalized[:5].isalpha()
        and all("0" <= digit <= "9" for digit in normalized[5:9])
        and normalized[9].isalpha()
    )
