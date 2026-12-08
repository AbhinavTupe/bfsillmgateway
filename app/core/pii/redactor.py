"""Copy-safe PII redaction for message payloads."""

import hashlib
import hmac
import secrets
import unicodedata
from copy import deepcopy
from dataclasses import dataclass

from app.core.pii.detectors import Candidate, find_matches

_OVERLAP_PRIORITY = ("CARD", "AADHAAR", "PAN", "IFSC", "EMAIL", "PHONE", "ACCOUNT")
_PRIORITY_INDEX = {pii_type: index for index, pii_type in enumerate(_OVERLAP_PRIORITY)}
_ZERO_WIDTH_CATEGORY = "Cf"


class PIIError(Exception):
    """Raised when PII scanning or redaction cannot safely complete."""


@dataclass(frozen=True)
class Finding:
    type: str
    start: int
    end: int
    placeholder: str


@dataclass
class RedactionResult:
    messages: list[dict]
    findings: list[Finding]
    types: list[str]
    count: int


def _normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    # Format characters include zero-width spaces/joiners that can hide otherwise detectable text.
    return "".join(
        character
        for character in normalized
        if unicodedata.category(character) != _ZERO_WIDTH_CATEGORY
    )


def _select_non_overlapping(candidates: list[Candidate]) -> list[Candidate]:
    # Resolve overlaps by the documented type priority, then prefer longer spans of that type.
    ordered = sorted(
        candidates,
        key=lambda item: (
            _PRIORITY_INDEX[item.type],
            -(item.end - item.start),
            item.start,
        ),
    )
    selected: list[Candidate] = []
    for candidate in ordered:
        if all(candidate.end <= item.start or candidate.start >= item.end for item in selected):
            selected.append(candidate)
    return sorted(selected, key=lambda item: item.start)


def _redact_text(
    text: str,
    placeholders: dict[bytes, str],
    placeholder_key: bytes,
    type_counts: dict[str, int],
) -> tuple[str, list[Finding]]:
    normalized = _normalize_text(text)
    candidates = _select_non_overlapping(find_matches(normalized))
    replacements: list[str] = []
    findings: list[Finding] = []
    cursor = 0

    for candidate in candidates:
        value = normalized[candidate.start : candidate.end]
        value_key = hmac.new(
            placeholder_key, value.encode("utf-8"), hashlib.sha256
        ).digest()
        placeholder = placeholders.get(value_key)
        if placeholder is None:
            type_counts[candidate.type] = type_counts.get(candidate.type, 0) + 1
            placeholder = f"[{candidate.type}_{type_counts[candidate.type]}]"
            placeholders[value_key] = placeholder
        replacements.extend((normalized[cursor : candidate.start], placeholder))
        findings.append(
            Finding(
                type=candidate.type,
                start=candidate.start,
                end=candidate.end,
                placeholder=placeholder,
            )
        )
        cursor = candidate.end
    replacements.append(normalized[cursor:])
    return "".join(replacements), findings


def redact(messages: list[dict]) -> RedactionResult:
    """Return a redacted copy; finding offsets refer to normalized content text."""
    try:
        copied_messages = deepcopy(messages)
        placeholders: dict[bytes, str] = {}
        # A request-local keyed digest allows reuse without retaining raw matched values.
        placeholder_key = secrets.token_bytes(32)
        type_counts: dict[str, int] = {}
        findings: list[Finding] = []

        for message in copied_messages:
            content = message.get("content")
            if isinstance(content, str):
                message["content"], text_findings = _redact_text(
                    content, placeholders, placeholder_key, type_counts
                )
                findings.extend(text_findings)
            elif isinstance(content, list):
                for part in content:
                    if (
                        isinstance(part, dict)
                        and part.get("type") == "text"
                        and isinstance(part.get("text"), str)
                    ):
                        part["text"], text_findings = _redact_text(
                            part["text"], placeholders, placeholder_key, type_counts
                        )
                        findings.extend(text_findings)

        types = list(dict.fromkeys(finding.type for finding in findings))
        return RedactionResult(
            messages=copied_messages,
            findings=findings,
            types=types,
            count=len(findings),
        )
    except Exception:
        # Exception messages can accidentally include user input; never propagate their details.
        raise PIIError("PII redaction failed") from None
