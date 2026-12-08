"""API-key generation and authentication."""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey
from app.repositories import api_keys

_PREFIX_PATTERN = re.compile(r"[0-9a-f]{12}\Z")


@dataclass(frozen=True)
class GeneratedApiKey:
    plaintext: str
    key_hash: str
    prefix: str


def generate_api_key() -> GeneratedApiKey:
    """Create a high-entropy secret and its only persisted representation."""
    prefix = secrets.token_hex(6)
    secret = secrets.token_urlsafe(32)
    plaintext = f"gw_live_{prefix}_{secret}"
    return GeneratedApiKey(
        plaintext=plaintext,
        key_hash=hashlib.sha256(plaintext.encode("utf-8")).hexdigest(),
        prefix=prefix,
    )


def _extract_prefix(plaintext: str) -> str | None:
    parts = plaintext.split("_", maxsplit=3)
    if (
        len(parts) != 4
        or parts[0] != "gw"
        or parts[1] != "live"
        or not _PREFIX_PATTERN.fullmatch(parts[2])
        or not parts[3]
        or re.fullmatch(r"[A-Za-z0-9_-]+", parts[3]) is None
    ):
        return None
    return parts[2]


async def find_active_key(
    session: AsyncSession, plaintext: str
) -> ApiKey | None:
    """Find a non-revoked key by prefix and compare hashes in constant time."""
    prefix = _extract_prefix(plaintext)
    if prefix is None:
        return None

    candidate_hash = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()
    candidates = await api_keys.get_candidates_by_prefix(session, prefix)
    match: ApiKey | None = None
    for candidate in candidates:
        hashes_match = hmac.compare_digest(candidate_hash, candidate.key_hash)
        if hashes_match and candidate.revoked_at is None:
            match = candidate
    return match
