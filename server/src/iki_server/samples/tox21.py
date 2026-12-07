"""The Tox21 firefly luciferase sample: apigenin and daidzein, PubChem AID 1224835.

Every figure below is read from the deposit's files in ``data/`` (data/README.md), so the
entries say what the source says: the deposited normalized activity (%), signed so that
vehicle is 0% and the inhibition control -100%, and the deposited potency (IC50) of each
replicate. Nothing is fitted here.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().with_name("data")
READER = DATA / "aid-1224835-activity.csv"
DEPOSIT = DATA / "aid-1224835.json"
SOURCE_URL = "https://pubchem.ncbi.nlm.nih.gov/bioassay/1224835"
#: Photinus pyralis, the common eastern firefly, whose luciferase the screen used.
FIREFLY_TAXON = 7054
FIREFLY = "Photinus pyralis"

ACCOUNT_DESCRIPTION = (
    "Writes the sample data Iki loads to try it with (iki-server load_samples). "
    "Nobody signs in as it."
)
TEAM_DESCRIPTION = (
    "Holds the sample data projects Iki loads to try it with. Archive a sample's project "
    "when you're done with it."
)


@dataclass(frozen=True)
class Sample:
    key: str
    title: str
    registry: str
    registry_description: str
    project: str
    project_description: str
    #: key → (source, name in Iki, media type)
    files: dict[str, tuple[Path, str, str]]
    #: key → (type, values): records with an identity, so a load finds them again.
    records: dict[str, tuple[str, dict[str, Any]]]
    #: The notebook entries' values, from what was made and the day they're written.
    entries: Callable[[dict[str, Any], date], list[dict[str, Any]]]


def _deposit() -> dict[str, Any]:
    with DEPOSIT.open() as source:
        found: dict[str, Any] = json.load(source)
    return found


def _activities() -> dict[str, list[Decimal]]:
    """Each plate row's normalized activities (%), by row letter, columns 1–12."""
    with READER.open(newline="") as source:
        rows = list(csv.reader(source))
    return {row[0]: [Decimal(value) for value in row[1:]] for row in rows[2:]}


def _number(value: Decimal | float, places: str = "0.01") -> str:
    text = str(Decimal(str(value)).quantize(Decimal(places), rounding=ROUND_HALF_EVEN))
    return text.replace("-", "\N{MINUS SIGN}")


def _list(values: list[str]) -> str:
    return f"{', '.join(values[:-1])} and {values[-1]}"


def prose(text: str) -> dict[str, Any]:
    return {"kind": "prose", "prose": [{"text": text}]}


def section(day: date, heading: str) -> dict[str, Any]:
    return {"kind": "section", "date": day.isoformat(), "heading": heading}


def _entries(made: dict[str, Any], day: date) -> list[dict[str, Any]]:
    deposit = _deposit()
    series = deposit["series"]
    doses = deposit["concentrations_uM"]
    rows = _activities()
    top = len(doses) - 1  # the highest concentration's column
    apigenin, daidzein = series["apigenin"], series["daidzein"]

    def at_top(compound: dict[str, Any]) -> str:
        return _list([f"{_number(rows[letter][top], '0.1')}%" for letter in compound["rows"]])

    def potencies(compound: dict[str, Any]) -> str:
        return _list([f"{p} µM" for p in compound["potencies_uM"]])

    def mean(compound: dict[str, Any]) -> Decimal:
        values = [Decimal(str(p)) for p in compound["potencies_uM"]]
        return sum(values, Decimal(0)) / len(values)

    controls = {c["control"]: c["sid"] for c in deposit["controls"]}
    active = next(name for name in controls if "positive" in name)
    inactive = next(name for name in controls if "negative" in name)
    files = made["files"]
    experiment = {
        "title": "Apigenin and daidzein inhibit firefly luciferase (Tox21 qHTS, PubChem AID "
        f"{deposit['aid']})",
        "entry_kind": "experiment",
        "protocol_id": f"PubChem AID {deposit['aid']}",
        "protocol_revision": deposit["procedure_revision"],
        "body": [
            section(day, "Aim"),
            prose(
                "Find out whether the dietary flavonoids apigenin and daidzein inhibit firefly "
                "luciferase, the reporter enzyme behind many cell-based assays, and how "
                "potently."
            ),
            {"kind": "mention", "record_id": str(made["firefly"].pk)},
            section(day, "Method"),
            prose(
                f"Tox21 quantitative high-throughput screen against purified {FIREFLY} "
                f"luciferase (PubChem AID {deposit['aid']}, revision "
                f"{deposit['procedure_revision']}). Each compound was titrated in three "
                "replicates. This entry uses the eleven highest concentrations the two series "
                f"share, {_list([str(d) for d in doses])} µM. Activity is normalized so that "
                "vehicle reads 0% and the inhibition control \N{MINUS SIGN}100%."
            ),
            {
                "kind": "checklist",
                "steps": [
                    {
                        "text": f"Read the deposited activities of SID {apigenin['sid']} "
                        f"(apigenin, CID {apigenin['cid']}) and SID {daidzein['sid']} "
                        f"(daidzein, CID {daidzein['cid']})",
                        "checked": True,
                    },
                    {
                        "text": "Laid each replicate out as a plate row: A–C apigenin, D–F "
                        "daidzein, columns 1–11 from the lowest concentration to the highest",
                        "checked": True,
                    },
                    {
                        "text": f"Added the comparators at 0.435 µM in column 12: {active} "
                        f"(SID {controls[active]}) and {inactive} (SID {controls[inactive]})",
                        "checked": True,
                    },
                    {
                        "text": "Checked values against the deposit's Activity at "
                        "<concentration> uM-Replicate_<n> columns",
                        "checked": True,
                    },
                ],
            },
            section(day, "Results"),
            {
                "kind": "file",
                "file": str(files["activity"].pk),
                "caption": "Normalized activity (%) as a 96-well matrix: rows A–C apigenin, "
                "D–F daidzein, columns 1–11 by concentration, column 12 the comparators.",
            },
            prose(
                "Both flavonoids inhibit the enzyme more as their concentration rises. At "
                f"{doses[top]} µM, apigenin's replicates read {at_top(apigenin)} activity, and "
                f"daidzein's {at_top(daidzein)}."
            ),
            prose(
                f"The deposit reports potencies (IC50) of {potencies(apigenin)} for apigenin's "
                f"replicates, and {potencies(daidzein)} for daidzein's: means of "
                f"{_number(mean(apigenin))} µM and {_number(mean(daidzein))} µM."
            ),
            {
                "kind": "file",
                "file": str(files["deposit"].pk),
                "caption": "The deposit's substances, concentrations, replicate potencies and "
                "comparator wells.",
            },
            section(day, "Conclusion"),
            prose(
                "Apigenin inhibits firefly luciferase about twice as potently as daidzein. A "
                "compound that inhibits the reporter enzyme can change a luciferase reporter "
                "assay's readout without acting on the assay's target, so read luciferase-based "
                "results for these flavonoids with that in mind."
            ),
        ],
    }
    about = {
        "title": "About this sample",
        "entry_kind": "note",
        "body": [
            section(day, "About this sample"),
            prose(
                "This project holds sample data for trying Iki: a notebook experiment built "
                f"from public Tox21 measurements ({SOURCE_URL}), the two files it comes from, "
                f"and the NCBI Taxonomy entry for {FIREFLY}. The measurements are U.S. "
                "government data in the public domain."
            ),
            prose(
                f"The project is in a registry of its own, {SAMPLE.registry}, which no team is "
                "offered for new projects, so nothing you register elsewhere mixes with it. "
                "When you're done with it, archive the project: Project settings → Archive "
                "project."
            ),
        ],
    }
    return [experiment, about]


SAMPLE = Sample(
    key="tox21-luciferase",
    title="Tox21 luciferase inhibition",
    registry="Tox21 luciferase inhibition (sample)",
    registry_description=(
        "Sample data only: the Tox21 luciferase inhibition sample's records. No team is "
        "offered it for new projects."
    ),
    project="Tox21 luciferase inhibition (sample)",
    project_description=(
        "Sample data: apigenin and daidzein against firefly luciferase, from the public "
        f"Tox21 screen ({SOURCE_URL}). Archive this project when you're done with it."
    ),
    files={
        "activity": (READER, "aid-1224835-activity.csv", "text/csv"),
        "deposit": (DEPOSIT, "aid-1224835.json", "application/json"),
    },
    records={
        "firefly": (
            "iki/core.Organism",
            {"taxon_id": FIREFLY_TAXON, "scientific_name": FIREFLY, "rank": "species"},
        ),
    },
    entries=_entries,
)
