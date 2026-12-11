"""A conjugate lot's calculation (ADR 0317): its DAR from its drug load distribution, the
mean drug load weighted by each species' share of the area: of the intact conjugate (HIC,
intact LC-MS), or for reduced chains each chain's mean times the copies of it its
conjugate has (two of each in an IgG, one in a Fab), which a complex of them says; its
unconjugated share (DAR 0); and its concentration from its A280 with its own measured
ε280, which its payload adds to. Each run reads its input and writes its output with
Iki's action helper, iki_action.py, and what every lot calculation shares is in iki_runtime.lot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import iki_action as iki

from iki_runtime.lot import Lot, by_a280, compute, included


def mean_load(rows: list[Mapping[str, Any]]) -> float | None:
    """The mean drug load of ``rows``, weighted by each one's area; None without area."""
    total = sum(float(r["area"]) for r in rows)
    if total <= 0:
        return None
    return sum(int(r["drug_load"]) * float(r["area"]) for r in rows) / total


def chains(conjugate: Mapping[str, Any] | None) -> tuple[int, int] | None:
    """How many light and heavy chains each molecule of ``conjugate`` (its values) has, by
    the counts its registered antibody carrier contributes: (2, 2) for an IgG, (1, 1)
    for a Fab. Both chain types must be present for a two-chain distribution."""
    if conjugate is None:
        return None
    light = conjugate.get("carrier_light_copies")
    heavy = conjugate.get("carrier_heavy_copies")
    return (light, heavy) if light and heavy else None


def dar(
    rows: list[Mapping[str, Any]], copies: tuple[int, int] | None = None
) -> tuple[float | None, float | None, str]:
    """A distribution's DAR, its unconjugated share (intact only), and how it was worked
    out, or why it wasn't. A reduced one's needs ``copies``, its light and heavy chains."""
    intact = [r for r in rows if r["chain"] == "intact"]
    if intact:
        mean = mean_load(intact)
        total = sum(float(r["area"]) for r in intact)
        naked = sum(float(r["area"]) for r in intact if int(r["drug_load"]) == 0)
        unconjugated = None if not total else 100 * naked / total
        if mean is None:
            return None, unconjugated, "its distribution has no area"
        return mean, unconjugated, f"{len(intact)} intact species"
    light = mean_load([r for r in rows if r["chain"] == "light"])
    heavy = mean_load([r for r in rows if r["chain"] == "heavy"])
    if light is None or heavy is None:
        return None, None, "its distribution has no area"
    if copies is None:
        return (
            None,
            None,
            "the conjugate doesn't say how many light and heavy chains its carrier has "
            "for this reduced distribution",
        )
    each_light, each_heavy = copies
    return (
        each_light * light + each_heavy * heavy,
        None,
        f"{each_light} × {light:.4f} light + {each_heavy} × {heavy:.4f} heavy",
    )


def conjugate(lot: Lot) -> None:
    rows = list(lot.values.get("drug_loads") or [])
    found = included(lot.entity, "conjugate")
    result: float | None = None
    unconjugated: float | None = None
    if rows:
        average, unconjugated, how = dar(rows, chains(found["values"] if found else None))
        if average is None:
            lot.say("warning", f"its DAR isn't worked out: {how}.")
        else:
            result = round(average, 2)
            print(f"{lot.hrid}: DAR {average:.2f}, from {how}")
    lot.set("unconjugated", None if unconjugated is None else round(unconjugated, 2))
    method = lot.values.get("dar_method")
    if method is not None and method != lot.values.get("distribution_method"):
        # Its DAR was measured another way, such as by UV/Vis: it's kept as entered, and
        # what the distribution gives is kept beside it, so both can be compared.
        lot.set("distribution_dar", result)
    else:
        lot.follows("dar", "distribution_dar", result, "drug load distribution")
    by_a280(lot, None, None, "a conjugate")


if __name__ == "__main__":
    iki.main(lambda run: compute(conjugate, run))
