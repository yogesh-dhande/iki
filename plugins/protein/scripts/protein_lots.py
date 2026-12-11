"""A protein or complex lot's calculation (ADR 0317): its concentration from its A280,
c = A × dilution / (ε × l), with ε its measured mass extinction coefficient, or its
protein's or complex's molar ε280 (Pace et al., 1995) over its molecular weight. With its
cysteines as cystines, each cystine takes two hydrogens off its molecular weight: a
protein's every pair of cysteines, as its oxidized ε280 counts them, and a complex's the
disulfides its bonds place, which add a cystine's 125 L/(mol·cm) each too, as its
Composition tab shows. A complex's are kept with each cysteine's thiol free (ADR 0161).
Each run reads its input and writes its output with Iki's action helper, iki_action.py,
and what every lot calculation shares is in iki_runtime.lot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import iki_action as iki

from iki_runtime.lot import Lot, by_a280, compute, included, number
from iki_runtime.weights import AVERAGE

#: A cystine's molar absorbance at 280 nm in water, L/(mol·cm) (Pace et al., 1995).
CYSTINE = 125
#: Hydrogen's atomic weight in the table every Iki plugin weighs by, as the complex plugin
#: weighs a disulfide's two.
HYDROGEN = AVERAGE["H"]


#: Why a sequence's ε280 is an estimate when the lot doesn't say what its cysteines are.
ASSUMED = (
    "its cysteines aren't stated, so they're taken as cystines, as a secreted protein's "
    "are. Say whether they're cystines or reduced, or give a measured ε280."
)


def protein(lot: Lot) -> None:
    found = included(lot.entity, "protein")
    theirs: Mapping[str, Any] = found["values"] if found else {}
    stated = lot.values.get("cysteines")
    oxidized = stated != "reduced"
    basis = "cystines" if oxidized else "reduced"
    weight = number(theirs.get("molecular_weight"))
    if "components" not in theirs:
        reduced = number(theirs.get("extinction_coefficient_reduced"))
        if not oxidized:
            by_a280(lot, reduced, weight, "its protein", basis=basis)
            return
        molar = number(theirs.get("extinction_coefficient_oxidized"))
        # Its oxidized ε280 counts a cystine for every pair of its cysteines; each is two
        # hydrogens lighter, as a complex's disulfides are.
        if molar is None or reduced is None:
            by_a280(lot, None, None, "its protein")
            return
        cystines = round((molar - reduced) / CYSTINE)
        note = ""
        if cystines and weight is not None:
            weight -= 2 * HYDROGEN * cystines
            note = (
                f"its protein's {cystines} cystine{'s' if cystines != 1 else ''} take "
                f"{2 * HYDROGEN * cystines:.2f} g/mol off its sequence's molecular weight"
            )
        # Without a pair of cysteines, the two states are one: nothing is assumed.
        estimate = ASSUMED if stated is None and cystines else ""
        by_a280(lot, molar, weight, "its protein", note=note, basis=basis, estimate=estimate)
        return
    molar = number(theirs.get("extinction_coefficient_reduced"))
    bonds = theirs.get("bonds") or []
    # Its own disulfides, and those its parts have of their own (a Fab's, in a complex of
    # the Fab and its antigen), which its composition counted for this project.
    own = sum(1 for b in bonds if b.get("kind") == "disulfide")
    placed = own + int(theirs.get("part_disulfides") or 0)
    disulfides = placed if oxidized else 0
    estimate = ""
    if oxidized and (
        theirs.get("bond_map") in ("incomplete", "predominant")
        or theirs.get("part_bonds_complete") is False
        or (theirs.get("molecular_formula") and theirs.get("part_disulfides") is None)
    ):
        estimate = (
            "its complex's disulfides may not all be counted (its Composition tab says "
            "which), so its concentration from its A280 may be off by a cystine's 125 "
            "L/(mol·cm) for each."
        )
    elif stated is None and placed:
        estimate = ASSUMED
    note = ""
    if disulfides:
        molar = None if molar is None else molar + CYSTINE * disulfides
        weight = None if weight is None else weight - 2 * HYDROGEN * disulfides
        note = (
            f"its complex's {disulfides} disulfide{'s' if disulfides != 1 else ''} "
            f"add {CYSTINE * disulfides} L/(mol·cm) and take {2 * HYDROGEN * disulfides:.2f} "
            "g/mol off"
        )
    by_a280(lot, molar, weight, "its complex", note=note, basis=basis, estimate=estimate)


if __name__ == "__main__":
    iki.main(lambda run: compute(protein, run))
