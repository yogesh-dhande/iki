"""Signing requirements for activating and using a review procedure."""

from iki_server.accounts.signing import (
    SECOND_FACTOR_REQUIRED,
    active_provider,
    requires_second_factor,
)
from iki_spec.model import ReviewProcedure


def needs_second_factor(procedure: ReviewProcedure, flow: str) -> bool:
    """Regulated QC and signed flows in procedures explicitly designated for GxP."""
    if flow == "regulated_qc":
        return True
    return procedure.annotations.get("signing_assurance") == "second_factor" and any(
        procedure.states[state].signature is not None for state in procedure.flows[flow].states
    )


def signing_problem(procedure: ReviewProcedure, flow: str, *, lock: bool = False) -> str | None:
    if needs_second_factor(procedure, flow) and not requires_second_factor(
        active_provider(lock=lock)
    ):
        return SECOND_FACTOR_REQUIRED
    return None
