"""A conjugate's class and its carrier antibody's chains: `describe_carrier`.

A conjugate is a complex of one carrier and its attachments (ADR 0326), each a row of its
`components`. Its class is worked out from them, not chosen, so it can't disagree with
them:

- an antibody carrying a payload is an antibody–drug conjugate (`antibody_drug`), and one
  carrying a polydisperse PEG, its grade given, a PEGylated protein, as certolizumab pegol
  is (a Fab with a 40 kDa PEG);
- another protein carrying a polydisperse PEG is a PEGylated protein too, as
  peginterferon alfa-2a is, and one carrying anything else a protein conjugate;
- an oligonucleotide or a duplex carrying anything is an oligo conjugate, as givosiran
  (an siRNA with a GalNAc ligand) and pegaptanib (an aptamer with a PEG) are.

An antibody carrier's heavy and light chain copies are its components' in those roles,
which a lot's reduced-chain DAR weighs each chain's drug load by (ADR 0182): two of each
in an IgG, one of each in a Fab.
"""

from __future__ import annotations

from typing import Any

import iki_action as iki

ANTIBODY = "iki/antibody.Antibody"
PROTEIN = "iki/protein.Protein"
OLIGOS = ("iki/oligo.Oligonucleotide", "iki/oligo.Duplex")


def describe(entity: dict[str, Any]) -> dict[str, Any]:
    """The conjugate's class and its carrier's heavy and light chain copies. Raises
    :class:`iki.Refused` when its carrier wasn't given."""
    rows = entity["values"].get("components") or []
    parts = (entity.get("included") or {}).get("components.part") or []
    if len(parts) != len(rows):
        raise iki.Refused("Its parts weren't given to the run.")
    carriers = [part for row, part in zip(rows, parts, strict=True) if row["role"] == "carrier"]
    if len(carriers) != 1:
        raise iki.Refused("It has no one carrier.")
    (carrier,) = carriers
    pegylated = any(row.get("peg_grade") for row in rows if row["role"] != "carrier")
    values: dict[str, Any] = {"carrier_heavy_copies": None, "carrier_light_copies": None}
    if iki.is_a(carrier, ANTIBODY):
        values["conjugate_class"] = "pegylated_protein" if pegylated else "antibody_drug"
        chains = carrier["values"].get("components") or []
        for role in ("heavy", "light"):
            values[f"carrier_{role}_copies"] = sum(
                int(row.get("copies") or 0) for row in chains if row.get("role") == role
            )
    elif any(iki.is_a(carrier, kind) for kind in OLIGOS):
        values["conjugate_class"] = "oligo_conjugate"
    elif iki.is_a(carrier, PROTEIN):
        values["conjugate_class"] = "pegylated_protein" if pegylated else "protein_conjugate"
    else:
        raise iki.Refused(f"Its carrier, {carrier.get('hrid')}, isn't one a conjugate takes.")
    return values


def compute(run: dict[str, Any]) -> dict[str, Any]:
    updates = []
    for entity in run["inputs"]["conjugate"]:
        values = describe(entity)
        print(f"{entity.get('hrid') or entity['id']}: {values['conjugate_class']}")
        updates.append({"entity": entity["id"], "values": values})
    return {"updates": {"conjugate": updates}}


if __name__ == "__main__":
    iki.main(compute)
