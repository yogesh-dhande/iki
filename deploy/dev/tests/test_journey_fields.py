"""Check journey selectors against product plugins without starting the dev cluster."""

from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
import yaml
from deploy.dev.journeys import test_dose_response_release as dose
from deploy.dev.journeys.test_core_facility_request import TUBES_LABEL

ROOT = Path(__file__).resolve().parents[3]


def test_request_list_selectors_use_the_shipping_field_label() -> None:
    request = yaml.safe_load((ROOT / "plugins/requests/types/request.yaml").read_text())
    field = request["service"]["request"]["receives"]["field"]
    assert request["fields"][field]["label"] == TUBES_LABEL


def test_regulated_starter_records_a_reason_before_applying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = MagicMock()
    monkeypatch.setattr(dose, "expect", MagicMock())
    monkeypatch.setattr(dose, "toast", MagicMock())
    dose.apply_regulated_qc(page, {"slug": "qc"})
    label = "Reason for making it regulated"
    assert f'label="{label}"' in (ROOT / "web/app/src/pages/project-starters.tsx").read_text()
    card = page.get_by_role.return_value
    card.assert_has_calls(
        [
            call.get_by_role("textbox", name=label),
            call.get_by_role().fill("QA releases these results for lot decisions."),
            call.get_by_role("button", name="Apply"),
            call.get_by_role().click(),
        ]
    )
