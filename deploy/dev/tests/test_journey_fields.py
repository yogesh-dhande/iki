"""Check journey selectors against product plugins without starting the dev cluster."""

from pathlib import Path

import yaml
from deploy.dev.journeys.test_core_facility_request import TUBES_LABEL

ROOT = Path(__file__).resolve().parents[3]


def test_request_list_selectors_use_the_shipping_field_label() -> None:
    request = yaml.safe_load((ROOT / "plugins/requests/types/request.yaml").read_text())
    field = request["service"]["request"]["receives"]["field"]
    assert request["fields"][field]["label"] == TUBES_LABEL
