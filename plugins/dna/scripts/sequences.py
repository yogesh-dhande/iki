"""The DNA plugin's sequence calculations: `composition` for DNA sequences, `primers` for
primers.

It reads the run and writes its results with Iki's action helper, iki_action.py, and
reports progress with `::progress` lines.

GC content counts G, C and S (G or C) among the bases whose pairing is known (A, C,
G, T, U, S and W); other IUPAC codes, such as N, are left out of it. A sequence with
none has no GC content.

A primer is an oligonucleotide (ADR 0323): its bases, and what its strand is (its
`strand_chemistry`), are computed by the oligo plugin from the monomers it's made of. Its
melting temperatures and checks are computed only when its strand is unmodified DNA, and of
its bases alone: a group at its ends, a 5′ biotin or a dye, isn't counted, as the parameters
describe the strand. A modified strand (a phosphorothioate, a 2′-modified sugar,
5-methylcytosine) or an RNA one gets its GC content and longest run, which are of its bases,
and a note saying why the rest are empty.

A primer carries two melting temperatures, each under its own stated conditions.

`melting_temperature` is the packaged oligo measurement, the same number the server and the
web app quote for any stretch of DNA (ADR 0191): SantaLucia's unified nearest-neighbour
parameters (PNAS 95, 1460; 1998) with his salt correction, at 50 mM Na+ alone, no Mg2+ or
dNTPs. Its strands are 50 nM in all, his CT, the total strand concentration: 25 nM each of
the primer and its complement, so Tm = ΔH / (ΔS + R ln(CT/4)), or 50 nM of a primer that
pairs with itself, at CT (his equation 3). The mutagenesis and guide designs compare
against it. It's computed only for primers of A, C, G and T alone.

The rest of a primer's checks -- `buffer_melting_temperature`, its Tm in the buffer a PCR
runs in (Primer3's default: 1.5 mM Mg2+ and 0.6 mM dNTPs besides the 50 mM Na+, corrected
for the magnesium by Owczarzy et al. 2008), the hairpin it folds into, the dimer it forms
with another copy of itself, how firmly its 3' end sits and its longest run of one base --
are computed by the packaged checks module (ADR 0201, `oligos.py`), not here.
"""

import math
from functools import cache
from pathlib import Path
from typing import Any

import iki_action as iki
import oligos
import wasmtime

GC = frozenset("GCS")
KNOWN = frozenset("ACGTUSW")
COMPLEMENT = str.maketrans("ACGT", "TGCA")
MEASUREMENT = Path(__file__).resolve().parent.parent / "data" / "oligo-measurement.wasm"
#: What the checks module reports per oligo, and the field each value goes in. A value the
#: module leaves out -- an oligo with ambiguity codes has no thermodynamics, and an oligo
#: that folds into nothing has no hairpin -- leaves its field alone.
CHECKED = {
    "melting_temperature": "buffer_melting_temperature",
    "end_stability": "end_stability",
    "longest_run": "longest_run",
}


@cache
def _measurement_module() -> tuple[wasmtime.Engine, wasmtime.Module]:
    """Compile the action archive's pinned module once per process for a batch of records."""
    engine = wasmtime.Engine()
    return engine, wasmtime.Module.from_file(engine, str(MEASUREMENT))


def gc_content(bases: str) -> float | None:
    counted = [base for base in bases.upper() if base in KNOWN]
    if not counted:
        return None
    return round(100 * sum(base in GC for base in counted) / len(counted), 2)


def reverse_complement(bases: str) -> str:
    return bases.translate(COMPLEMENT)[::-1]


def melting_temperature(bases: str) -> float | None:
    """°C, or None for a primer with other bases than A, C, G and T, or fewer than two."""
    if not bases.isascii() or len(bases) < 2:
        return None
    engine, module = _measurement_module()
    with wasmtime.Store(engine) as store:
        exports = wasmtime.Instance(store, module, []).exports(store)
        memory = exports["memory"]
        allocate = exports["iki_input"]
        measure = exports["iki_melting_temperature_value"]
        if not (
            isinstance(memory, wasmtime.Memory)
            and isinstance(allocate, wasmtime.Func)
            and isinstance(measure, wasmtime.Func)
        ):
            raise RuntimeError("The packaged oligo measurement has an incompatible ABI.")
        encoded = bases.encode("ascii")
        at = allocate(store, len(encoded))
        if not at:
            raise ValueError("The oligo exceeds the measurement module’s 64 MiB input limit.")
        memory.write(store, encoded, at)
        result = float(measure(store))
        return None if math.isnan(result) else result


def composition(bases: str) -> dict[str, float]:
    values: dict[str, float] = {"length": len(bases)}
    gc = gc_content(bases)
    if gc is not None:
        values["gc_content"] = gc
    return values


#: A primer's checks that need its strand to be unmodified DNA: SantaLucia's and Primer3's
#: parameters are for natural DNA.
THERMODYNAMIC = (
    "melting_temperature",
    "buffer_melting_temperature",
    "hairpin_free_energy",
    "self_dimer_free_energy",
    "end_stability",
)
DNA = "dna"


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


#: What each check is called in a note, by its field.
CHECK_NAMES = {
    "melting_temperature": "melting temperature",
    "buffer_melting_temperature": "Tm in PCR buffer",
    "hairpin_free_energy": "hairpin",
    "self_dimer_free_energy": "self-dimer",
    "end_stability": "3′ end stability",
}


def _note(values: dict[str, Any], bases: str, chemistry: str | None, mods: list[str]) -> str:
    """How a primer's checks were computed, or why they weren't."""
    ends = [m for m in mods if m.startswith(("5′ ", "3′ "))]
    if chemistry == DNA:
        ambiguous = sorted({b for b in bases.upper() if b not in "ACGT"})
        if ambiguous:
            missing = [CHECK_NAMES[f] for f in THERMODYNAMIC if values.get(f) is None]
            return (
                f"Its bases have the ambiguity codes {_and(ambiguous)}, so it's a mixture "
                "of strands, each with its own thermodynamics"
                + (f": its {_and(missing)} weren't computed" if missing else "")
                + ". Its GC content counts the bases whose pairing is known."
            )
        if ends:
            return (
                f"Of its bases alone: its {_and(ends)} isn't counted, as SantaLucia's and "
                "Primer3's parameters describe the strand."
            )
        return "Of its bases: its strand is natural DNA."
    if chemistry == "rna":
        what = "its strand is RNA, and these are DNA's parameters"
    else:
        inside = [m for m in mods if m not in ends]
        what = (
            "its strand has modifications no nearest-neighbour parameters describe: " + _and(inside)
            if inside
            else "its strand isn't natural DNA, which the parameters describe"
        )
    return (
        "Its melting temperatures, hairpin, self-dimer and 3′ end stability weren't "
        f"computed: {what}. Its GC content and longest run are of its bases."
    )


def primers(entities: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
    """Each primer's GC content and the checks the module computes, in one call:
    compiling the module costs more than folding a plate of oligos. None for one whose
    bases the oligo plugin hasn't computed yet: it's worked out again when they are."""
    ready = [e for e in entities if (e.get("values") or {}).get("bases")]
    asked = [
        {
            "hrid": entity["hrid"],
            "name": entity.get("values", {}).get("name") or "",
            "bases": entity["values"]["bases"],
        }
        for entity in ready
    ]
    answer = oligos.call("iki_check_oligos", {"oligos": asked}) if asked else {"oligos": []}
    if "error" in answer:
        raise RuntimeError(f"The primer checks were refused: {answer['error']}")
    by_hrid = {checked["oligo"]: checked for checked in answer["oligos"]}
    out: list[dict[str, Any] | None] = []
    for entity in entities:
        given = entity.get("values") or {}
        bases = given.get("bases")
        if not bases:
            out.append(None)
            continue
        chemistry = given.get("strand_chemistry")
        values: dict[str, Any] = {}
        gc = gc_content(bases)
        if gc is not None:
            values["gc_content"] = gc
        checked = by_hrid.get(entity["hrid"], {})
        if checked.get("longest_run") is not None:
            values["longest_run"] = checked["longest_run"]
        if chemistry == DNA:
            tm = melting_temperature(bases)
            if tm is not None:
                values["melting_temperature"] = tm
            for key, field in CHECKED.items():
                if checked.get(key) is not None and field != "longest_run":
                    values[field] = (
                        round(checked[key], 2) if isinstance(checked[key], float) else checked[key]
                    )
            for kind, field in (
                ("hairpin", "hairpin_free_energy"),
                ("self_dimer", "self_dimer_free_energy"),
            ):
                structure = checked.get(kind)
                if structure is not None:
                    values[field] = round(structure["free_energy"], 2)
        # Each check it hasn't is empty, so working it out again gives the same values.
        for field in THERMODYNAMIC:
            values.setdefault(field, None)
        values["thermodynamics_note"] = _note(
            values, bases, chemistry, list(given.get("modifications") or [])
        )
        out.append(values)
    return out


def compute(kind: str, run: iki.Run) -> iki.Output:
    name = {"composition": "sequence", "primers": "primer"}[kind]
    entities = run.inputs(name)
    computed: list[dict[str, Any] | None] = (
        list(primers(entities))
        if kind == "primers"
        else [composition(entity["values"]["bases"]) for entity in entities]
    )
    out = run.output()
    for done, (entity, values) in enumerate(zip(entities, computed, strict=True), start=1):
        if values is None:
            print(f"{entity['hrid']}: its bases aren't computed yet")
        else:
            out.update(name, entity, values)
            print(f"{entity['hrid']}: {', '.join(f'{k} {v}' for k, v in values.items())}")
        iki.progress(done / len(entities), f"{done} of {len(entities)}")
    return out


if __name__ == "__main__":
    iki.main({kind: lambda run, k=kind: compute(k, run) for kind in ("composition", "primers")})
