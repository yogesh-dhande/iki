"""Published Tox21 plate and reader data for the worked assay."""

import json
from pathlib import Path
from typing import Any

# One copy of the deposit, which the server ships for its sample data (iki_server.samples).
DATA = Path(__file__).resolve().parents[2] / "server/src/iki_server/samples/data"
READER_FILE = DATA / "aid-1224835-activity.csv"
ASSAY = "PubChem AID 1224835"
PLATE_NAME = "Tox21 firefly luciferase inhibition"
with (DATA / "aid-1224835.json").open() as archive:
    SOURCE = json.load(archive)
SERIES: dict[str, dict[str, Any]] = SOURCE["series"]

# Canonical Photinus pyralis luciferase, UniProt P08659, sequence version 1.
LUCIFERASE = (
    "MEDAKNIKKGPAPFYPLEDGTAGEQLHKAMKRYALVPGTIAFTDAHIEVNITYAEYFEMSVRLAEAMKRYGLNTNHRIVV"
    "CSENSLQFFMPVLGALFIGVAVAPANDIYNERELLNSMNISQPTVVFVSKKGLQKILNVQKKLPIIQKIIIMDSKTDYQG"
    "FQSMYTFVTSHLPPGFNEYDFVPESFDRDKTIALIMNSSGSTGLPKGVALPHRTACVRFSHARDPIFGNQIIPDTAILSV"
    "VPFHHGFGMFTTLGYLICGFRVVLMYRFEEELFLRSLQDYKIQSALLVPTLFSFFAKSTLIDKYDLSNLHEIASGGAPLS"
    "KEVGEAVAKRFHLPGIRQGYGLTETTSAILITPEGDDKPGAVGKVVPFFEAKVVDLDTGKTLGVNQRGELCVRGPMIMSG"
    "YVNNPEATNALIDKDGWLHSGDIAYWDEDEHFFIVDRLKSLIKYKGYQVAPAELESILLQHPNIFDAGVAGLPDDDAGEL"
    "PAAVVVLEHGKTMTEKEIVDYVASQVTTAKKLRGGVVFVDEVPKGLTGKLDARKIREILIKAKKGGKSKL"
)


def compound_values(key: str) -> dict[str, str]:
    series = SERIES[key]
    return {
        "name": series["name"],
        "smiles": series["smiles"],
        "inchikey": series["inchikey"],
        "pubchem_cid": str(series["cid"]),
    }


def assignments(compounds: dict[str, str]) -> list[dict[str, Any]]:
    rows = []
    for key, series in SERIES.items():
        for replicate, letter in enumerate(series["rows"], 1):
            for column, dose in enumerate(SOURCE["concentrations_uM"], 1):
                rows.append(
                    {
                        "well": f"{letter}{column}",
                        "sample": compounds[key],
                        # In the unit the deposit gives, which the plate keeps (ADR 0316).
                        "concentration": {"value": dose, "unit": "umol/L"},
                        "replicate": replicate,
                    }
                )
    rows.extend(
        {
            **{key: value for key, value in c.items() if key not in ("sid", "concentration_unit")},
            "concentration": {"value": c["concentration"], "unit": "umol/L"},
        }
        for c in SOURCE["controls"]
    )
    return rows
