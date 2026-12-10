"""Deterministic prompt-injection checks for client-supplied messages."""

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.config import get_settings

InjectionAction = Literal["none", "flagged", "blocked"]


@dataclass(frozen=True)
class InjectionResult:
    action: InjectionAction
    rule_ids: list[str]
    score: int


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    weight: int
    pattern: re.Pattern[str]


_SCANNED_ROLES = frozenset({"user", "tool", "function", "system"})
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf"})


@lru_cache(maxsize=1)
def _load_rules() -> tuple[_Rule, ...]:
    raw_rules = json.loads(
        Path(__file__).with_name("rules.json").read_text(encoding="utf-8")
    )
    if not isinstance(raw_rules, list):
        raise ValueError("Invalid prompt-injection rules configuration")

    rules: list[_Rule] = []
    seen_ids: set[str] = set()
    for raw_rule in raw_rules:
        if not isinstance(raw_rule, dict):
            raise ValueError("Invalid prompt-injection rules configuration")
        rule_id = raw_rule.get("id")
        weight = raw_rule.get("weight")
        pattern = raw_rule.get("pattern")
        if (
            not isinstance(rule_id, str)
            or not rule_id
            or rule_id in seen_ids
            or type(weight) is not int
            or weight < 1
            or not isinstance(pattern, str)
        ):
            raise ValueError("Invalid prompt-injection rules configuration")
        rules.append(_Rule(rule_id, weight, re.compile(pattern)))
        seen_ids.add(rule_id)
    if not rules:
        raise ValueError("Invalid prompt-injection rules configuration")
    return tuple(rules)


def _normalize(text: str, max_chars: int) -> str:
    bounded = unicodedata.normalize("NFKC", text[:max_chars]).casefold()
    without_controls = "".join(
        " "
        if character.isspace()
        else character
        for character in bounded
        if unicodedata.category(character) not in _CONTROL_CATEGORIES
        or character.isspace()
    )
    return " ".join(without_controls.split())


def _content_text(content: object) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        return " ".join(parts) if parts else None
    return None


def check(messages: list[dict]) -> InjectionResult:
    """Scan supported message roles and return metadata without retaining matched text."""
    settings = get_settings()
    if settings.injection_mode == "off":
        return InjectionResult(action="none", rule_ids=[], score=0)

    matched_ids: list[str] = []
    score = 0
    for message in messages:
        if message.get("role") not in _SCANNED_ROLES:
            continue
        content = _content_text(message.get("content"))
        if content is None:
            continue
        normalized = _normalize(content, settings.injection_max_message_chars)
        for rule in _load_rules():
            if rule.rule_id not in matched_ids and rule.pattern.search(normalized):
                matched_ids.append(rule.rule_id)
                score += rule.weight

    if score < settings.injection_flag_threshold:
        action: InjectionAction = "none"
    elif settings.injection_mode == "flag":
        action = "flagged"
    elif score >= settings.injection_block_threshold:
        action = "blocked"
    else:
        action = "flagged"
    return InjectionResult(action=action, rule_ids=matched_ids, score=score)
