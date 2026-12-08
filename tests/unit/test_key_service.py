"""Unit tests for API-key material generation."""

import hashlib
import re

from app.services.keys import generate_api_key


def test_generated_key_contains_256_bit_secret_and_hashes_full_value() -> None:
    generated = generate_api_key()

    assert re.fullmatch(r"gw_live_[0-9a-f]{12}_[A-Za-z0-9_-]{43}", generated.plaintext)
    assert generated.key_hash == hashlib.sha256(
        generated.plaintext.encode("utf-8")
    ).hexdigest()
    assert generated.prefix == generated.plaintext.split("_", maxsplit=3)[2]
