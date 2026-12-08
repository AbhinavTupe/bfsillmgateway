"""Classify requests for sensitivity-aware provider routing."""

from app.core.pii.redactor import RedactionResult
from app.core.routing.router import Sensitivity


def classify(
    result: RedactionResult,
    injection_flagged: bool,
    client_hint: Sensitivity | None,
) -> Sensitivity:
    """Raise sensitivity for findings, flagged input, or an explicit client hint."""
    if result.findings or injection_flagged or client_hint is Sensitivity.SENSITIVE:
        return Sensitivity.SENSITIVE
    return Sensitivity.STANDARD
