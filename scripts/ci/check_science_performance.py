"""Fixed nightly budgets for five shipped scientific computations (ADR 0379): each leaves
headroom over the slowest median GitHub's hosted runners have measured, so an ordinary
runner passes and a regression of a few times fails."""

from __future__ import annotations

import gzip
import importlib
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from machine_diagnostics import cpu_times, describe

from iki_spec import helm

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

PLUGINS = Path(__file__).resolve().parents[2] / "plugins"
# Common reference vector, checked in with the plasmid sequencing tests.
PLASMID_PATH = PLUGINS / "plasmid_sequencing/tests/data/L09137.2.fasta"
STRUCTURE_PATH = PLUGINS / "protein/images/structure-tools/1EMA.cif.gz"
MOLECULES = (
    "CC(=O)OC1=CC=CC=C1C(=O)O",
    "CN1C=NC2=C1C(=O)N(C(=O)N2C)C",
    "CC(C)CC1=CC=C(C=C1)C(C)C(=O)O",
    "CC(=O)NC1=CC=C(C=C1)O",
)
HELMS = tuple(
    "RNA1{P."
    + ".".join(
        f"[dR]({base})[sP]" if at in (0, 1, 18, 19) else f"[dR]({base})P"
        for at, base in enumerate("ACGT"[(i // 4) % 4] + "ACGT"[i % 4] + "GTCGATGCTACGACGTTGC")
    )
    + "}|CHEM1{[5BioTEG]}$RNA1,CHEM1,1:R1-1:R1$$$V2.0"
    for i in range(16)
)


@dataclass(frozen=True)
class Case:
    label: str
    ms: int
    run: Callable[[], Any]
    validate: Callable[[Any], bool]


def _plugin(plugin: str, module: str) -> ModuleType:
    scripts = PLUGINS / plugin / "scripts"
    with patch.object(sys, "path", [str(scripts), *sys.path]):
        return importlib.import_module(module)


def _cases(work: Path) -> list[Case]:
    annotation = _plugin("plasmid", "plasmids")
    alignment = _plugin("dna", "align")
    structure = _plugin("protein", "structures")
    chemistry = _plugin("small_molecule", "chemistry")

    structure_file = work / "1EMA.cif"
    structure_file.write_bytes(gzip.decompress(STRUCTURE_PATH.read_bytes()))
    bases = "".join(PLASMID_PATH.read_text().splitlines()[1:])
    other = bases[:818] + bases[827:1900] + "T" + bases[1901:]
    document = {
        "run": {"hrid": "RUN-000001"},
        "inputs": {
            "query": [{"id": "query", "hrid": "DNA-000001", "values": {"bases": bases}}],
            "target": [{"id": "target", "hrid": "DNA-000002", "values": {"bases": other}}],
        },
        "params": {"mode": "global", "strand": "either", "gap_open": 10, "gap_extend": 0.5},
    }
    plasmid = {
        "inputs": {
            "plasmid": [
                {
                    "id": "plasmid",
                    "hrid": "PLS-000001",
                    "included": {
                        "sequence": [{"values": {"bases": bases, "topology": "circular"}}]
                    },
                }
            ],
        },
        "params": {"min_identity": 0.9},
    }
    return [
        Case(
            "Plasmid annotation (pUC19, 2.7 kb)",
            1_500,
            lambda: annotation.annotate(plasmid),
            lambda result: bool(result["updates"]["plasmid"][0]["values"]["annotated_features"]),
        ),
        Case(
            "Pairwise DNA alignment (two 2.7 kb vectors, both strands)",
            1_000,
            lambda: alignment.align(document, work),
            lambda result: result["metrics"]["length"] >= len(other),
        ),
        Case(
            "Structure parse (1EMA mmCIF)",
            10,
            lambda: structure.read(structure_file, "1EMA", "performance"),
            lambda result: bool(result.proteins),
        ),
        Case(
            "Molecule properties (four drug-like compounds)",
            15,
            lambda: [chemistry.descriptors(chemistry.from_smiles(smiles)) for smiles in MOLECULES],
            lambda result: (
                len(result) == len(MOLECULES) and all(row["molecular_weight"] > 0 for row in result)
            ),
        ),
        Case(
            "HELM parse and canonicalization (16 modified 21-mers)",
            25,
            lambda: helm.read_all(HELMS),
            lambda result: (
                len(result) == len(HELMS)
                and all(isinstance(row, dict) and row.get("canonical") for row in result)
            ),
        ),
    ]


def main() -> int:
    started = cpu_times()
    failed = False
    with TemporaryDirectory() as tmp:
        for case in _cases(Path(tmp)):
            try:
                # Each timed call does the work again. The median also discounts
                # first-use runtime initialization and an isolated slow invocation.
                times = []
                for _ in range(3):
                    began = perf_counter()
                    with redirect_stdout(StringIO()):
                        result = case.run()
                    times.append((perf_counter() - began) * 1_000)
                    if not case.validate(result):
                        raise ValueError("a timed call returned incomplete results")
            except Exception as error:
                print(  # noqa: T201 - nightly result
                    f"{case.label}: budget ≤ {case.ms} ms; measured no valid result ({error})"
                )
                failed = True
                continue
            elapsed = median(times)
            print(  # noqa: T201 - nightly result
                f"{case.label}: budget ≤ {case.ms} ms; measured median {elapsed:.1f} ms"
            )
            failed |= elapsed > case.ms
    if failed:
        # The other computations' medians are a figure for this machine's speed too:
        # a slow runner slows them all, a regression in one slows only that one.
        print(describe(started))  # noqa: T201 - nightly result
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
