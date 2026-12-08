"""Seeded synthetic samples for measuring each PII detector."""

import random

from app.core.pii.validators import luhn_valid, verhoeff_check_digit

SAMPLE_COUNT = 25
PII_TYPES = ("PAN", "AADHAAR", "CARD", "ACCOUNT", "IFSC", "PHONE", "EMAIL")


def _digits(rng: random.Random, count: int) -> str:
    return "".join(rng.choice("0123456789") for _ in range(count))


def _invalid_aadhaar(rng: random.Random) -> str:
    prefix = rng.choice("23456789") + _digits(rng, 10)
    check_digit = int(verhoeff_check_digit(prefix))
    return prefix + str((check_digit + 1) % 10)


def _valid_card(rng: random.Random) -> str:
    prefix = rng.choice("456") + _digits(rng, 14)
    return prefix + next(str(digit) for digit in range(10) if luhn_valid(prefix + str(digit)))


def _invalid_card(rng: random.Random) -> str:
    valid_card = _valid_card(rng)
    return valid_card[:-1] + str((int(valid_card[-1]) + 1) % 10)


def _pan(rng: random.Random) -> str:
    letters = [rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(5)]
    letters[3] = rng.choice("PCHFATBLJG")
    return "".join(letters) + _digits(rng, 4) + rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _ifsc(rng: random.Random) -> str:
    letters = "".join(rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(4))
    suffix = "".join(rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(6))
    return letters + "0" + suffix


def _grouped(value: str, separator: str) -> str:
    return separator.join(value[index : index + 4] for index in range(0, len(value), 4))


def _build_positives(rng: random.Random) -> dict[str, list[str]]:
    aadhaar_samples = []
    card_samples = ["4111111111111111"]
    phone_samples = []
    account_contexts = ("account ", "account number:", "a/c:", "acct ", "acc no. ")

    for index in range(SAMPLE_COUNT):
        aadhaar_prefix = rng.choice("23456789") + _digits(rng, 10)
        aadhaar = aadhaar_prefix + verhoeff_check_digit(aadhaar_prefix)
        aadhaar_separator = ("", " ", "-")[index % 3]
        aadhaar_samples.append(
            f"Record {index} shows { _grouped(aadhaar, aadhaar_separator) } for review."
        )

        if index:
            card_samples.append(_valid_card(rng))

        phone = rng.choice("6789") + _digits(rng, 9)
        if index % 3 == 0:
            phone = "+91 " + phone
        elif index % 3 == 1:
            phone = "0" + phone
        phone_samples.append(f"Contact details in this sentence: {phone}, please confirm.")

    return {
        "PAN": [
            f"PAN in the middle of this sentence: {_pan(rng)}; continue processing."
            for _ in range(SAMPLE_COUNT)
        ],
        "AADHAAR": aadhaar_samples,
        "CARD": [
            f"Payment reference is {_grouped(card, ('', ' ', '-')[index % 3])} in this sentence."
            for index, card in enumerate(card_samples)
        ],
        "ACCOUNT": [
            f"Please reconcile {account_contexts[index % len(account_contexts)]}"
            f"{rng.choice('012345')}{_digits(rng, 8)} before closing."
            for index in range(SAMPLE_COUNT)
        ],
        "IFSC": [
            f"Use the branch code {_ifsc(rng)} when processing this record."
            for _ in range(SAMPLE_COUNT)
        ],
        "PHONE": phone_samples,
        "EMAIL": [
            f"Contact this test mailbox in the sentence: synthetic{index:02d}@example.test."
            for index in range(SAMPLE_COUNT)
        ],
    }


def _build_negatives(rng: random.Random) -> dict[str, list[str]]:
    invalid_aadhaar = [_invalid_aadhaar(rng) for _ in range(SAMPLE_COUNT)]
    invalid_cards = [_invalid_card(rng) for _ in range(SAMPLE_COUNT)]
    order_ids = [f"Order ID ORD-{_invalid_card(rng)}" for _ in range(SAMPLE_COUNT)]
    no_context_accounts = [_digits(rng, 9) for _ in range(SAMPLE_COUNT)]
    bad_mobile_numbers = [
        rng.choice("012345") + _digits(rng, 9) for _ in range(SAMPLE_COUNT)
    ]
    lowercase_pans = [
        (pan[:3] + "X" + pan[4:]).lower() for pan in (_pan(rng) for _ in range(SAMPLE_COUNT))
    ]
    lowercase_ifs_codes = [
        (ifsc[:4] + "1" + ifsc[5:]).lower()
        for ifsc in (_ifsc(rng) for _ in range(SAMPLE_COUNT))
    ]

    shared_examples = [
        "Date of record: 2026-12-08",
        "Timestamp: 2026-12-08T14:34:31Z",
        "Software version: v12.34.56",
        "Email missing domain: synthetic.user@",
        "Email with no domain suffix: synthetic.user@example",
    ]

    negatives = {
        "PAN": (
            lowercase_pans[:10]
            + [f"Malformed PAN: ABCXH1234D{index}" for index in range(5)]
            + invalid_aadhaar[:5]
            + invalid_cards[:5]
        ),
        "AADHAAR": (
            invalid_aadhaar[:15]
            + [
                f"Invalid first digit: 1{_digits(rng, 11)}"
                for _ in range(5)
            ]
            + invalid_cards[:5]
        ),
        "CARD": (
            invalid_cards[:15]
            + invalid_aadhaar[:5]
            + [f"Too short to be a card: {_digits(rng, 12)}" for _ in range(5)]
        ),
        "ACCOUNT": (
            no_context_accounts[:15]
            + [f"acct {_digits(rng, 8)}" for _ in range(5)]
            + order_ids[:5]
        ),
        "IFSC": (
            lowercase_ifs_codes[:15]
            + [f"Wrong IFSC format: ABCD1{_digits(rng, 6)}" for _ in range(5)]
            + [f"Short IFSC: ABCD0{_digits(rng, 5)}" for _ in range(5)]
        ),
        "PHONE": (
            bad_mobile_numbers[:15]
            + [f"+91 {number}" for number in bad_mobile_numbers[15:20]]
            + [f"0{number}" for number in bad_mobile_numbers[20:25]]
        ),
        "EMAIL": [
            "synthetic.user@",
            "synthetic.user@example",
            "@example.test",
            "synthetic.user@.test",
            "synthetic user @example.test",
            "synthetic.user@example..test",
            "synthetic.user@@example.test",
            "synthetic.user@example_test.test",
            "synthetic.user@-example.test",
            "synthetic.user@example-.test",
        ]
        + shared_examples
        + invalid_aadhaar[:5]
        + invalid_cards[:5],
    }

    for pii_type in PII_TYPES:
        if len(negatives[pii_type]) < SAMPLE_COUNT:
            negatives[pii_type].extend(shared_examples[: SAMPLE_COUNT - len(negatives[pii_type])])
        negatives[pii_type] = negatives[pii_type][:SAMPLE_COUNT]
    return negatives


def build_corpus() -> dict[str, dict[str, list[str]]]:
    """Build 25 positive and 25 negative examples for every detector."""
    rng = random.Random(20261208)
    positives = _build_positives(rng)
    negatives = _build_negatives(rng)
    return {
        pii_type: {
            "positive": positives[pii_type],
            "negative": negatives[pii_type],
        }
        for pii_type in PII_TYPES
    }
