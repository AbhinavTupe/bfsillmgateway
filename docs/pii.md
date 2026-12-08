# PII detection and redaction

The standalone library in `app/core/pii/` detects PAN, Aadhaar, payment cards, bank account
numbers, IFSC codes, Indian mobile numbers, and email addresses. It uses precompiled regular
expressions plus PAN entity validation, Verhoeff checksums for Aadhaar, and Luhn checksums for
cards. PAN and IFSC patterns are uppercase-only: lowercase variants are not detected. Account
numbers are detected only when introduced by account-context words.

PAN and IFSC matching is case-insensitive; PAN format and entity-code validation still applies.
Text is normalized with Unicode NFKC and zero-width format characters are removed before
scanning. Finding offsets refer to this normalized text. Overlapping matches resolve by priority:
CARD, AADHAAR, PAN, IFSC, EMAIL, PHONE, ACCOUNT; within a priority, longer matches win. Redaction
returns a copy and uses typed placeholders, reusing a placeholder for repeated values within one
call through a request-local keyed digest; raw matches are not retained in the lookup. Findings
contain offsets and placeholders only.

Known limitations include spelled-out digits, digits split across lines, non-ASCII digits, and PII
inside base64. Regex and checksum checks are intentionally predictable, not a guarantee of
complete detection. Sensitivity routing is the second line of defense: if PII is detected, routing
must restrict the request to local or approved providers because detection and redaction can miss
unusual representations.
