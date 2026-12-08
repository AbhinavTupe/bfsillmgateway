"""Unit tests for PII validation, detection, and redaction."""

import logging

import pytest

from app.core.pii.detectors import Candidate, find_matches
from app.core.pii.redactor import PIIError, redact
from app.core.pii.validators import (
    luhn_valid,
    pan_entity_valid,
    verhoeff_check_digit,
    verhoeff_valid,
)
from tests.fixtures.pii_corpus.corpus import PII_TYPES, SAMPLE_COUNT, build_corpus

_AADHAAR_PREFIX = "23456789012"
VALID_AADHAAR = _AADHAAR_PREFIX + verhoeff_check_digit(_AADHAAR_PREFIX)
CORPUS = build_corpus()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("4111111111111111", True),
        ("4111 1111 1111 1111", True),
        ("4111111111111112", False),
        ("1234567890123456", False),
        ("4111-1111-1111-111x", False),
    ],
)
def test_luhn_valid(value: str, expected: bool) -> None:
    assert luhn_valid(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("79927398713", True),
        ("79927398710", False),
        ("4111111111111111", True),
    ],
)
def test_luhn_published_known_answers(value: str, expected: bool) -> None:
    # Independent vectors: https://github.com/TheAlgorithms/Python/blob/master/hashes/luhn.py
    # Visa test number: https://docs.visaacceptance.com/experience/merchant/checkout/unified-checkout/testing/test-cards/test-cards/
    assert luhn_valid(value) is expected


def test_verhoeff_valid_and_check_digit() -> None:
    prefix = "23456789012"
    value = prefix + verhoeff_check_digit(prefix)
    assert value == VALID_AADHAAR
    assert verhoeff_valid(value)
    assert verhoeff_valid("2363")
    assert not verhoeff_valid("234567890120")
    assert not verhoeff_valid("２３４５６７８９０１２")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2363", True),
        ("2360", False),
        ("9427", True),
        ("123451", True),
        ("123459", False),
        ("1234567890120", True),
        ("1234567890129", False),
    ],
)
def test_verhoeff_published_known_answers(value: str, expected: bool) -> None:
    # Worked example: https://en.wikipedia.org/wiki/Verhoeff_algorithm
    # More published vectors: https://rosettacode.org/wiki/Verhoeff_algorithm
    assert verhoeff_valid(value) is expected


@pytest.mark.parametrize(
    "entity",
    ["P", "C", "H", "F", "A", "T", "B", "L", "J", "G"],
)
def test_pan_entity_valid_accepts_allowed_entity_codes(entity: str) -> None:
    assert pan_entity_valid(f"ABC{entity}H1234D")


@pytest.mark.parametrize("value", ["ABCXH1234D", "ABCPH123D"])
def test_pan_entity_valid_rejects_invalid_values(value: str) -> None:
    assert not pan_entity_valid(value)


def test_pan_entity_valid_accepts_lowercase_without_changing_entity_rules() -> None:
    assert pan_entity_valid("abcph1234d")


@pytest.mark.parametrize(
    ("text", "expected_type"),
    [
        ("ABCPH1234D", "PAN"),
        ("abcph1234d", "PAN"),
        (VALID_AADHAAR, "AADHAAR"),
        ("4111 1111 1111 1111", "CARD"),
        ("account no. 123456789012", "ACCOUNT"),
        ("ABCD0123456", "IFSC"),
        ("abcd0123456", "IFSC"),
        ("+919876543210", "PHONE"),
        ("synthetic.user@example.test", "EMAIL"),
    ],
)
def test_each_detector_matches_well_formed_sample(text: str, expected_type: str) -> None:
    assert [candidate.type for candidate in find_matches(text)] == [expected_type]


@pytest.mark.parametrize(
    "text",
    [
        "234567890120",
        "4111 1111 1111 1112",
        "ORDER-202612080001",
        "2026-12-08",
        "1234567890",
        "123456789012",
        "abcd1123456",
    ],
)
def test_detector_leaves_near_misses_untouched(text: str) -> None:
    assert find_matches(text) == []


@pytest.mark.parametrize(
    ("value", "placeholder"),
    [
        ("abcph1234d", "[PAN_1]"),
        ("abcd0123456", "[IFSC_1]"),
    ],
)
def test_lowercase_pan_and_ifsc_use_existing_placeholders(
    value: str, placeholder: str
) -> None:
    result = redact([{"role": "user", "content": value}])

    assert result.messages[0]["content"] == placeholder


def test_labeled_corpus_recall_and_per_type_metrics() -> None:
    rows = ["type      n+  n-  precision  recall"]
    for pii_type in PII_TYPES:
        positives = CORPUS[pii_type]["positive"]
        negatives = CORPUS[pii_type]["negative"]
        assert len(positives) >= SAMPLE_COUNT
        assert len(negatives) >= SAMPLE_COUNT

        true_positives = 0
        false_negatives = 0
        false_positives = 0

        for text in positives:
            result = redact([{"role": "user", "content": text}])
            if any(finding.type == pii_type for finding in result.findings):
                true_positives += 1
                assert f"[{pii_type}_" in result.messages[0]["content"]
            else:
                false_negatives += 1

        for text in negatives:
            result = redact([{"role": "user", "content": text}])
            assert result.messages[0]["content"] == text
            false_positives += sum(finding.type == pii_type for finding in result.findings)

        precision = (
            true_positives / (true_positives + false_positives)
            if true_positives + false_positives
            else 1.0
        )
        recall = (
            true_positives / (true_positives + false_negatives)
            if true_positives + false_negatives
            else 1.0
        )
        assert recall == 1.0
        rows.append(
            f"{pii_type:<9} {len(positives):>2}  {len(negatives):>2}"
            f"  {precision:>9.0%}  {recall:>6.0%}"
        )
    print("\n".join(rows))


def test_redacts_multiple_values_in_system_and_assistant_messages() -> None:
    messages = [
        {
            "role": "system",
            "content": "Review ABCPH1234D, 4111111111111111, and ABCD0123456.",
        },
        {
            "role": "assistant",
            "content": (
                "For follow-up use account: 123456789, +919876543210, "
                "synthetic.user@example.test, and " + VALID_AADHAAR + "."
            ),
        },
    ]

    result = redact(messages)

    assert result.count == 7
    assert {finding.type for finding in result.findings} == set(PII_TYPES)
    assert all(
        raw not in str(result.messages)
        for raw in (
            "ABCPH1234D",
            "4111111111111111",
            "ABCD0123456",
            "123456789",
            "+919876543210",
            "synthetic.user@example.test",
            VALID_AADHAAR,
        )
    )


def test_findings_and_logs_never_contain_raw_matched_value(caplog) -> None:
    secret = "ABCPH1234D"
    with caplog.at_level(logging.DEBUG):
        result = redact([{"role": "user", "content": f"PAN {secret}"}])

    assert secret not in repr(result.findings)
    assert secret not in caplog.text
    assert result.findings[0].placeholder.startswith("[PAN_")


def test_redaction_handles_all_roles_and_text_parts_without_mutating_input() -> None:
    source = [
        {"role": "system", "content": "ABCPH1234D"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "ABCPH1234D"},
                {"type": "image", "data": "unchanged"},
            ],
        },
    ]
    original = [
        {"role": "system", "content": "ABCPH1234D"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "ABCPH1234D"},
                {"type": "image", "data": "unchanged"},
            ],
        },
    ]

    result = redact(source)

    assert source == original
    assert result.messages is not source
    assert result.messages[0]["content"] == "[PAN_1]"
    assert result.messages[1]["content"][0]["text"] == "[PAN_1]"
    assert result.messages[1]["content"][1] == {"type": "image", "data": "unchanged"}


def test_redaction_normalizes_before_matching_and_offsets_are_normalized() -> None:
    result = redact([{"role": "user", "content": "ＡBCPH1234D\u200b"}])

    assert result.messages[0]["content"] == "[PAN_1]"
    assert (result.findings[0].start, result.findings[0].end) == (0, 10)


def test_redaction_is_idempotent() -> None:
    source = [{"role": "user", "content": "PAN ABCPH1234D"}]
    once = redact(source)
    twice = redact(once.messages)

    assert twice.messages == once.messages
    assert twice.findings == []
    assert twice.count == 0


def test_overlap_prefers_priority_then_longer_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.core.pii.redactor.find_matches",
        lambda _text: [
            Candidate("ACCOUNT", 0, 15),
            Candidate("CARD", 0, 8),
            Candidate("CARD", 2, 12),
        ],
    )

    result = redact([{"role": "user", "content": "x" * 20}])

    assert [(finding.type, finding.start, finding.end) for finding in result.findings] == [
        ("CARD", 2, 12)
    ]


def test_internal_failure_raises_generic_pii_error(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "ABCPH1234D"

    def fail(_text: str):
        raise RuntimeError(secret)

    monkeypatch.setattr("app.core.pii.redactor.find_matches", fail)

    with pytest.raises(PIIError) as error:
        redact([{"role": "user", "content": secret}])
    assert secret not in str(error.value)


@pytest.mark.xfail(reason="Spelled-out digits are not recognized by the regex detector")
def test_known_limitation_spelled_out_digits() -> None:
    assert find_matches("four one one one one one one one one one one one one one one one")


@pytest.mark.xfail(reason="Digits split across lines are not joined during normalization")
def test_known_limitation_digits_split_across_lines() -> None:
    assert find_matches("41111111\n11111111")


@pytest.mark.xfail(reason="Non-ASCII numerals are not normalized to ASCII digits")
def test_known_limitation_non_ascii_digits() -> None:
    assert find_matches("٤١١١١١١١١١١١١١١١")


@pytest.mark.xfail(reason="Encoded PII in base64 is not decoded or scanned")
def test_known_limitation_base64_pii() -> None:
    assert find_matches("NDExMTExMTExMTExMTExMQ==")
