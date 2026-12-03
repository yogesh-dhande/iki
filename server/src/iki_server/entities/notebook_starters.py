"""Reusable working table layouts installed as ordinary notebook templates."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

Starter = Literal["dilution_series", "pcr_master_mix", "sample_normalisation"]

LABELS: dict[Starter, str] = {
    "dilution_series": "Dilution series",
    "pcr_master_mix": "PCR master mix",
    "sample_normalisation": "Sample normalisation",
}


def column(
    name: str,
    label: str,
    unit: str | None = None,
    *,
    formula: str | None = None,
    planned: str | None = None,
) -> dict[str, Any]:
    return {"name": name, "label": label, "unit": unit, "formula": formula, "planned": planned}


def table(*columns: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "working_table", "working_table": {"columns": list(columns), "rows": []}}


_DOCUMENTS: dict[Starter, list[dict[str, Any]]] = {
    "dilution_series": [
        table(
            column("source", "Source sample"),
            column("stock_concentration", "Source concentration", "mg/mL"),
            column("dilution", "Dilution factor"),
            column("final_volume", "Final volume", "uL"),
            column("planned_stock", "Planned stock", "uL", formula="final_volume / dilution"),
            column("actual_stock", "Actual stock", "uL", planned="planned_stock"),
            column("diluent", "Diluent volume", "uL", formula="final_volume - actual_stock"),
            column(
                "concentration",
                "Final concentration",
                "mg/mL",
                formula="stock_concentration * actual_stock / final_volume",
            ),
        ),
    ],
    "pcr_master_mix": [
        {"kind": "working_values", "working_values": {"reactions": {"value": None}}},
        table(
            column("reagent", "Reagent record"),
            column("per_reaction", "Volume per reaction", "uL"),
            column(
                "planned_volume", "Planned mix volume", "uL", formula="per_reaction * reactions"
            ),
            column("actual_volume", "Actual mix volume", "uL", planned="planned_volume"),
        ),
    ],
    "sample_normalisation": [
        {
            "kind": "working_values",
            "working_values": {
                "target": {"value": None, "unit": "mg/mL"},
                "final_volume": {"value": None, "unit": "uL"},
            },
        },
        table(
            column("sample", "Sample record"),
            column("measured", "Measured concentration", "mg/mL"),
            column(
                "planned_sample",
                "Planned sample volume",
                "uL",
                formula="target * final_volume / measured",
            ),
            column("actual_sample", "Actual sample volume", "uL", planned="planned_sample"),
            column("diluent", "Diluent volume", "uL", formula="final_volume - actual_sample"),
        ),
    ],
}


def document(starter: Starter) -> list[dict[str, Any]]:
    return deepcopy(_DOCUMENTS[starter])
