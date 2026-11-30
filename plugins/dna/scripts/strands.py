"""A primer's strand as HELM, and the registered monomers it's made of (ADR 0323).

A primer is an oligonucleotide (``iki/oligo.Oligonucleotide``), whose identity is its
canonical HELM. An unmodified primer is natural DNA: 5′ to 3′, each nucleotide a
2′-deoxyribose (``[dR]``) with its base, joined by phosphates (``P``), as the HELM monomer
library names them, so ACG is ``RNA1{[dR](A)P.[dR](C)P.[dR](G)}$$$$V2.0``. HELM writes DNA
as an RNA polymer with deoxyribose. A degenerate base is a mixture of the bases its IUPAC
code stands for, as mixed phosphoramidites synthesise it: Y is ``[dR](C+T)``.

A primer refers to the monomers its HELM names by their identity, their polymer type and
symbol (``{"$entry": …}``, ADR 0324): Iki finds the registry's own as it writes the run's
results, and the oligo plugin computes the primer's weight, formula and bases from them.
"""

from __future__ import annotations

import re
from typing import Any

import iki_action as iki

from iki_runtime import helm as iki_helm

MONOMER = "iki/oligo.Monomer"
#: The bases each IUPAC code stands for (Cornish-Bowden, Nucleic Acids Res. 13, 3021,
#: 1985): a primer synthesised with a mixture of them at that base.
DEGENERATE = {
    "R": "AG",
    "Y": "CT",
    "S": "CG",
    "W": "AT",
    "K": "GT",
    "M": "AC",
    "B": "CGT",
    "D": "AGT",
    "H": "ACT",
    "V": "ACG",
    "N": "ACGT",
}
#: The most bases an oligonucleotide's bases hold.
MOST_BASES = 600


class StrandError(ValueError):
    """Why bases or HELM aren't a primer's strand, as the run's page shows it."""


def helm_of(bases: str) -> str:
    """The canonical HELM of a primer of natural DNA with these bases, 5′ to 3′, in IUPAC
    codes. Raises StrandError naming a letter that isn't one."""
    written = re.sub(r"\s", "", bases).upper()
    if not written:
        raise StrandError("It has no bases.")
    if len(written) > MOST_BASES:
        raise StrandError(f"It's {len(written):,} bases, and an oligonucleotide is at most 600.")
    units = []
    for position, letter in enumerate(written, start=1):
        if letter in "ACGT":
            base = letter
        elif letter in DEGENERATE:
            base = "+".join(DEGENERATE[letter])
        else:
            what = (
                "U is RNA's: a primer with deoxyuridine is a modified one, given by its HELM"
                if letter == "U"
                else "it isn't an IUPAC base"
            )
            raise StrandError(f"Its base {position} is {letter!r}: {what}.")
        units.append(f"[dR]({base})")
    return canonical("RNA1{" + "P.".join(units) + "}$$$$V2.0")


def canonical(text: str) -> str:
    """``text``'s canonical HELM, as an identity reads it (ADR 0144). Raises StrandError if
    it isn't HELM, or isn't one strand with the chemical groups on it."""
    try:
        reading = iki_helm.read(text)
    except iki_helm.HelmError as error:
        at = f", at character {error.at + 1}" if error.at else ""
        raise StrandError(f"It isn't HELM{at}: {error.message}") from None
    strands = [p for p in reading.polymers if p.type == "RNA"]
    if len(strands) != 1:
        raise StrandError(
            f"A primer is one strand: its HELM has {len(strands)} RNA polymers (HELM writes "
            "DNA as RNA with deoxyribose, [dR])."
        )
    other = [p.id for p in reading.polymers if p.type not in ("RNA", "CHEM")]
    if other:
        raise StrandError(
            f"It has {', '.join(other)}: a primer's HELM has its strand and the chemical "
            "groups on it (CHEM)."
        )
    inline = [m.id for p in reading.polymers for m in p.monomers if m.smiles]
    if inline:
        raise StrandError(
            "It has a monomer in in-line SMILES: register it as a monomer, and use its symbol."
        )
    _check_joined(reading, text, strands[0].id)
    return reading.canonical


def _check_joined(reading: iki_helm.Reading, text: str, strand: str) -> None:
    """Every chemical group is bonded to the strand, directly or through others, as the
    oligo plugin checks an oligonucleotide's: a primer is one molecule, so one written
    beside it is refused here, before it's registered. Raises StrandError naming it."""
    reached = {strand}
    bonds = [c for c in reading.connections if not c.pair]
    grew = True
    while grew:
        grew = False
        for c in bonds:
            ends = {c.one.polymer, c.other.polymer}
            if ends & reached and not ends <= reached:
                reached |= ends
                grew = True
    apart = [p.id for p in reading.polymers if p.id not in reached]
    if not apart:
        return
    # Each polymer's canonical notation, to say what a polymer the canonical form
    # renumbered is: none has in-line SMILES, by now.
    notations = dict(
        zip(
            (p.id for p in reading.polymers),
            reading.canonical.split("$", 1)[0].split("|"),
            strict=False,
        )
    )
    renumbered = [f"{i} is {notations[i]}" for i in apart if notations.get(i, i) not in text]
    raise StrandError(
        f"{_and(apart)} {'is' if len(apart) == 1 else 'are'}n't joined to the strand: a "
        "primer is one molecule, so connect each chemical group to it, as "
        f"{strand},{apart[0]},1:R1-1:R1 joins one to its 5′ end."
        + (
            f" Its polymers are numbered as its canonical HELM numbers them: {_and(renumbered)}."
            if renumbered
            else ""
        )
    )


def _and(items: list[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def monomers(text: str) -> list[dict[str, Any]]:
    """Each monomer ``text`` names, once, in the order it first names them, as a reference
    to the registry's by its polymer type and symbol: a mixture's each."""
    seen: dict[tuple[str, str], None] = {}
    for polymer in iki_helm.read(text).polymers:
        for m in polymer.monomers:
            for symbol in _members(m.id) if m.list else (m.id,):
                seen.setdefault((polymer.type, symbol), None)
    return [iki.entry(MONOMER, polymer_type=kind, symbol=symbol) for kind, symbol in seen]


def _members(text: str) -> tuple[str, ...]:
    """The symbols a mixture or list names: `(C+T)` is C and T, `([5meC]:0.5+T:0.5)`
    5meC and T."""
    out: dict[str, None] = {}
    for part in re.split(r"[+,]", text.strip()[1:-1]):
        symbol = part.split(":", 1)[0].strip()
        if symbol.startswith("[") and symbol.endswith("]"):
            symbol = symbol[1:-1]
        out.setdefault(symbol, None)
    return tuple(out)


def primer_values(*, bases: str | None = None, helm: str | None = None) -> dict[str, Any]:
    """A primer's HELM and the monomers it names, from its bases or its HELM, one of the
    two. Raises StrandError saying what's wrong."""
    if (bases is None) == (helm is None):
        raise StrandError("Give its bases or its HELM, not both.")
    text = helm_of(bases) if bases is not None else canonical(helm or "")
    return {"helm": text, "monomers": monomers(text)}
