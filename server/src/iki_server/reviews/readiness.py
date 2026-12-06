"""Signing requirements for activating and using a review procedure."""

from iki_server.accounts.signing import (
    SECOND_FACTOR_REQUIRED,
    active_provider,
    requires_second_factor,
)
from iki_spec import procedures
from iki_spec.model import ReviewProcedure


def needs_second_factor(procedure: ReviewProcedure, flow: str) -> bool:
    """Regulated QC and signed flows in procedures explicitly designated for GxP."""
    return procedures.regulated(procedure, flow)


def signing_problem(procedure: ReviewProcedure, flow: str, *, lock: bool = False) -> str | None:
    if needs_second_factor(procedure, flow) and not requires_second_factor(
        active_provider(lock=lock)
    ):
        return SECOND_FACTOR_REQUIRED
    return None
