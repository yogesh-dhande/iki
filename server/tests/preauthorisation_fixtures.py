"""One-dollar estimates for approval tests."""

import json
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from test_runs import PREDICT, bind_vm

from iki_server.runs import catalog

PATH = "/run-preauthorisations"


def priced_vm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bind_vm(monkeypatch, tmp_path)
    file = tmp_path / "with-vm.json"
    compute = json.loads(file.read_text())
    action = catalog.action(PREDICT)
    assert action is not None
    compute["templates"]["a100"].update(currency="USD", price_per_hour=3600 / action.timeout)
    file.write_text(json.dumps(compute))
    catalog.compute.cache_clear()


def budget(
    api: Api, kind: str, amount: str = "1.00", *, kinds: tuple[str, ...] = ("vm",)
) -> dict[str, Any]:
    [item] = [c for c in api.every(PATH) if c["kind"] == kind]
    answer = api.put(f"{PATH}/{item['credential']}", {"amount": amount, "kinds": list(kinds)})
    assert answer.status_code == 200, answer.content
    return {**answer.json(), "credential": item["credential"]}


def on_container(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Run the fixture action on a priced container instead of its usual backend."""
    from dataclasses import replace

    from iki_server.runs import budgets, costs

    actions = catalog.actions().copy()
    actions[name] = replace(actions[name], tier="container")
    monkeypatch.setattr(catalog, "actions", lambda: actions)
    monkeypatch.setattr(catalog, "availability", lambda *args, **kw: catalog.Availability(True))
    monkeypatch.setattr(budgets, "currency", lambda: "USD")
    monkeypatch.setattr(costs, "estimate", lambda action: {"typical": 1.0, "currency": "USD"})
