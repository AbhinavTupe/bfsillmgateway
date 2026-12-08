"""Precompiled PII patterns with format and checksum validation."""

import re
from dataclasses import dataclass

from app.core.pii.validators import luhn_valid, pan_entity_valid, verhoeff_valid

_PAN_PATTERN = re.compile(
    r"(?<![A-Z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Z0-9])",
    re.IGNORECASE | re.ASCII,
)
_AADHAAR_PATTERN = re.compile(r"(?<![0-9])[2-9][0-9]{3}(?:[ -]?[0-9]{4}){2}(?![0-9])")
_CARD_PATTERN = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")
_ACCOUNT_PATTERN = re.compile(
    r"(?i)(?:\baccount\b|\ba/c\b|\bacct\b|\bacc\s+no\.?)"
    r"\s*(?:number\b|no\.?(?=\s|[:#-]|[0-9]|$))?\s*[:#-]?\s*([0-9]{9,18})(?![0-9])"
)
_IFSC_PATTERN = re.compile(
    r"(?<![A-Z0-9])[A-Z]{4}0[A-Z0-9]{6}(?![A-Z0-9])",
    re.IGNORECASE | re.ASCII,
)
_PHONE_PATTERN = re.compile(r"(?<![0-9])(?:\+91[ -]?|0)?[6-9][0-9]{9}(?![0-9])")
_EMAIL_PATTERN = re.compile(
    r"(?<![A-Z0-9._%+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+"
    r"(?![A-Z0-9_-])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Candidate:
    """A span only; candidate values are intentionally not retained."""

    type: str
    start: int
    end: int


def find_matches(text: str) -> list[Candidate]:
    """Return validated PII spans without retaining matched values."""
    candidates: list[Candidate] = []

    for match in _PAN_PATTERN.finditer(text):
        if pan_entity_valid(match.group()):
            candidates.append(Candidate("PAN", match.start(), match.end()))

    for match in _AADHAAR_PATTERN.finditer(text):
        if verhoeff_valid(match.group()):
            candidates.append(Candidate("AADHAAR", match.start(), match.end()))

    for match in _CARD_PATTERN.finditer(text):
        if luhn_valid(match.group()):
            candidates.append(Candidate("CARD", match.start(), match.end()))

    for match in _ACCOUNT_PATTERN.finditer(text):
        candidates.append(Candidate("ACCOUNT", match.start(1), match.end(1)))

    for match in _IFSC_PATTERN.finditer(text):
        candidates.append(Candidate("IFSC", match.start(), match.end()))

    for match in _PHONE_PATTERN.finditer(text):
        candidates.append(Candidate("PHONE", match.start(), match.end()))

    for match in _EMAIL_PATTERN.finditer(text):
        candidates.append(Candidate("EMAIL", match.start(), match.end()))

    return candidates
