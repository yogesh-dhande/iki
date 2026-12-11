"""A plasmid prep's calculation (ADR 0317): its concentration from its A260, 50 µg/mL of
double-stranded DNA for an absorbance of 1 over 1 cm (Sambrook & Russell, 2001). Each run
reads its input and writes its output with Iki's action helper, iki_action.py, and what
every lot calculation shares is in iki_runtime.lot."""

from __future__ import annotations

import iki_action as iki

from iki_runtime.lot import Lot, calculated, compute, path_length, shown

#: Double-stranded DNA's concentration for an A260 of 1 over 1 cm, in ng/µL (50 µg/mL).
DSDNA_PER_A260 = 50.0


def plasmid(lot: Lot) -> None:
    if not calculated(lot, "a260"):
        # Measured another way, it's as entered; what an A260 gives isn't what it is.
        lot.set("a260_concentration", None)
        return
    a260 = lot.get("a260")
    result: float | None = None
    path = None if a260 is None else path_length(lot)
    if a260 is not None and path is not None:
        dilution = lot.get("dilution_factor") or 1.0
        result = round(a260 * dilution * DSDNA_PER_A260 / path, 4)
        print(
            f"{lot.hrid}: A260 {shown(a260, 4)} × {shown(dilution, 4)} × 50 ng/µL / "
            f"{shown(path, 4)} cm = {shown(result, 4)} ng/µL"
        )
    lot.follows("concentration", "a260_concentration", result, "A260")


if __name__ == "__main__":
    iki.main(lambda run: compute(plasmid, run))
