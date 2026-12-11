"""An oligonucleotide lot's calculation (ADR 0317): its expected mass, its
oligonucleotide's monoisotopic or average mass as the free acid, and its measured mass's
difference from it, exactly as the two decimals differ, which the type's rule holds to its
tolerance; and its yield in nmol from its OD260 and ε260 (nmol = OD × 10⁶ / ε, an OD260
unit being an absorbance of 1 over 1 cm in 1 mL). Each run reads its input and writes its
output with Iki's action helper, iki_action.py, and what every lot calculation shares is
in iki_runtime.lot."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import iki_action as iki

from iki_runtime.lot import Lot, compute, exact, included, number, shown


def nanodaltons(value: float) -> int:
    """A mass or tolerance in whole nanodaltons, rounded half up, by the same double
    arithmetic as the lot's rule in CEL: ``int(x * 1000000000.0 + 0.5)``. That's exactly
    its decimal for one given to nine places or fewer below 1,000,000 Da, as a measured
    mass is. They're never negative, so truncating toward zero rounds."""
    return int(value * 1000000000.0 + 0.5)


def oligo(lot: Lot) -> None:
    oligonucleotide = included(lot.entity, "oligonucleotide")
    theirs: Mapping[str, Any] = oligonucleotide["values"] if oligonucleotide else {}
    basis = lot.values.get("mass_basis") or "monoisotopic"
    field = "monoisotopic_mass" if basis == "monoisotopic" else "molecular_weight"
    expected = number(theirs.get(field))
    measured = lot.get("measured_mass")
    lot.set("expected_mass", expected)
    if expected is None:
        lot.set("mass_error", None)
        if measured is not None:
            lot.say(
                "warning",
                f"its oligonucleotide's {basis} mass isn't computed, so its measured mass "
                "isn't checked against it.",
            )
    elif measured is None:
        lot.set("mass_error", None)
    else:
        # The two decimals' difference, exactly: 5555.03254 less 5554.98250 is 0.05004,
        # not 0.0500, which a tolerance of 0.05001 would pass.
        error = Decimal(repr(measured)) - Decimal(repr(expected))
        lot.set("mass_error", float(error))
        tolerance = lot.get("mass_tolerance")
        sign = "+" if error >= 0 else "-"
        said = (
            f"{lot.hrid}: measured {exact(measured)} Da, expected {exact(expected)} Da "
            f"({basis}), {sign}{exact(abs(error))} Da"
        )
        if tolerance is not None:
            # As the lot's rule decides it, so the two never disagree (oligo_lot.yaml).
            within = abs(nanodaltons(measured) - nanodaltons(expected)) <= nanodaltons(tolerance)
            said += f", {'within' if within else 'outside'} ±{exact(tolerance)} Da"
        print(said)
    od = lot.get("yield_od")
    given = lot.get("extinction_260")
    epsilon = given if given is not None else number(theirs.get("extinction_260"))
    if od is None:
        lot.set("yield_amount", None)
    elif given is not None and given <= 0:
        lot.set("yield_amount", None)
        lot.say(
            "warning",
            f"it has no yield in nmol: the ε260 it gives is {exact(given)}, and an OD260 "
            "is nmol only through an ε260 above 0. Give its supplier's.",
        )
    elif not epsilon:
        lot.set("yield_amount", None)
        lot.say(
            "warning",
            "it has no yield in nmol: its oligonucleotide has no ε260 worked out (ADR 0146), "
            "and the lot gives none. Give its supplier's.",
        )
    else:
        nmol = round(od * 1e6 / epsilon, 2)
        lot.set("yield_amount", nmol)
        print(
            f"{lot.hrid}: {shown(od)} OD260 at ε260 {shown(epsilon, 0)} L/(mol·cm) "
            f"is {shown(nmol)} nmol"
        )


if __name__ == "__main__":
    iki.main(lambda run: compute(oligo, run))
