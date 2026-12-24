"""The product checks: each in a project of its own, by people of its own, several at once
where nothing they share can tell, then what they left is checked across their projects."""

import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from deploy.dev import sso


@pytest.mark.parametrize("fixtures", [False, True])
def test_check_runs_the_product_checks_then_checks_what_they_left(
    monkeypatch: pytest.MonkeyPatch, fixtures: bool
) -> None:
    seed = Mock()
    stages = {
        "proteins": sso.Stage({"id": "p2"}, {}),
        "plate_assay": sso.Stage({"id": "p1"}, {}),
        "instrument_collection": sso.Stage({"id": "p1"}, {}),
    }
    seed.run_scenarios.return_value = stages
    seed.kubectl.return_value = ""
    steps = [
        "route",
        "set_up",
        "check",
        "audit_archive",
        "verify_records_job",
        "provisioning",
        "rest_api",
        "webhooks",
        "certify_dev_signatures",
        "run_scenarios",
        "kubectl",
        "oauth",
        "saml",
        "academic_sign_in",
    ]
    for name in steps:
        monkeypatch.setattr(sso, name, getattr(seed, name))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sso.py",
            "--check",
            "--iki-port",
            "18000",
            "--keycloak-port",
            "18080",
            "--shibboleth-port",
            "18081",
            "--jobs",
            "3",
            *(["--fixtures"] if fixtures else []),
        ],
    )
    sso.main()

    seed.route.assert_called_once_with(18000, 18080, 18081)
    scenarios, admin, jobs, scim = seed.run_scenarios.call_args.args
    assert (admin, jobs, scim) == ("bob", 3, seed.provisioning.return_value)
    names = [s.name for s in scenarios]
    fixture_checks = {"lims", "foldcloud", "plugin_export", "containers", "instrument_collection"}
    assert fixture_checks.issubset(names) == fixtures
    assert fixture_checks.isdisjoint(names) != fixtures
    assert {"signatures", "plate_assay", "reagent_stock", "whole_plasmid"}.issubset(names)
    # What they left is checked in the projects they ran in, each once.
    command = seed.kubectl.call_args
    assert "IKI_SEED_PROJECTS=p1,p2" in command.args
    assert command.kwargs["stdin"] == Path(sso.__file__).with_name("check_seed.py").read_text()
    order = [c[0] for c in seed.mock_calls if c[0] in steps]
    assert order[order.index("check") + 1 : order.index("provisioning")] == (
        ["audit_archive", "verify_records_job"] if fixtures else []
    )
    assert order[order.index("run_scenarios") :] == [
        "run_scenarios",
        "kubectl",
        "oauth",
        "saml",
        *(["academic_sign_in"] if fixtures else []),
    ]


def test_serial_runs_the_product_checks_one_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    seed = Mock()
    seed.run_scenarios.return_value = {"proteins": sso.Stage({"id": "p"}, {})}
    seed.kubectl.return_value = ""
    for name in ("route", "set_up", "check", "provisioning", "rest_api", "webhooks"):
        monkeypatch.setattr(sso, name, getattr(seed, name))
    for name in ("certify_dev_signatures", "run_scenarios", "kubectl", "oauth", "saml"):
        monkeypatch.setattr(sso, name, getattr(seed, name))
    monkeypatch.setattr(sys, "argv", ["sso.py", "--check", "--serial", "--jobs", "5"])
    sso.main()
    assert seed.run_scenarios.call_args.args[2] == 1


def test_the_scenarios_that_must_run_alone_say_why_and_one_reads_what_another_made() -> None:
    scenarios = {s.name: s for s in sso.product((1, 2), fixtures=True)}
    assert len(scenarios) == len(sso.product((1, 2), fixtures=True))
    alone = {name for name, s in scenarios.items() if s.alone}
    assert alone == {"reagent_stock", "containers", "instrument_collection"}
    following = {name: s.after for name, s in scenarios.items() if s.after}
    # A budget warns once its project has spent: proteins' ran on priced container templates.
    assert following == {"instrument_collection": "plate_assay", "budget_warns": "proteins"}


@pytest.fixture
def staged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Scenarios run without a cluster: their people added and staged, as by sso.py."""
    added: list[str] = []
    monkeypatch.setattr(
        sso, "add_people", lambda scenarios, scim: added.extend(s.name for s in scenarios)
    )

    def stage(scenario: sso.Scenario, admin: str) -> sso.Stage:
        cast = {user: f"{user}.{scenario.slug}" for user in sso.CAST}
        sso._SCENARIO.cast = cast
        return sso.Stage({"id": scenario.name}, cast)

    monkeypatch.setattr(sso, "stage", stage)
    monkeypatch.setattr(sso, "sign_in_as", lambda user: sso.persona(user))
    return added


def test_scenarios_run_at_once_each_by_its_own_people(staged: list[str]) -> None:
    seen: dict[str, tuple[str, str]] = {}
    together = threading.Barrier(3, timeout=5)

    def check(alice: Any, project: dict[str, Any]) -> None:
        together.wait()  # all three are running at once
        seen[project["id"]] = (alice, sso.persona("bob"))

    scenarios = [sso.Scenario(name, check) for name in ("one", "two", "three")]
    stages = sso.run_scenarios(scenarios, "bob", 3, Mock())

    assert staged == ["one", "two", "three"]
    assert seen == {
        "one": ("alice.one", "bob.one"),
        "two": ("alice.two", "bob.two"),
        "three": ("alice.three", "bob.three"),
    }
    assert set(stages) == {"one", "two", "three"}
    assert sso.persona("alice") == "alice"  # outside a scenario, the dev realm's own


def test_one_follows_what_it_reads_and_those_alone_run_after_the_rest(staged: list[str]) -> None:
    order: list[str] = []
    running: list[str] = []

    def check(name: str, wait: float = 0) -> Any:
        def run(alice: Any, project: dict[str, Any]) -> None:
            running.append(name)
            if name == "alone":
                assert running == ["alone"]  # nothing else runs beside it
            time.sleep(wait)
            order.append(f"{name} in {project['id']} by {alice}")
            running.remove(name)

        return run

    scenarios = [
        sso.Scenario("reader", check("reader"), after="first"),
        sso.Scenario("alone", check("alone"), alone=True),
        sso.Scenario("first", check("first", 0.2)),
        sso.Scenario("second", check("second", 0.1)),
    ]
    sso.run_scenarios(scenarios, "bob", 4, Mock())

    assert order.index("first in first by alice.first") < order.index(
        "reader in first by alice.first"
    )
    assert order[-1] == "alone in alone by alice.alone"
    assert staged == ["reader", "alone", "first", "second"]


def test_a_scenario_seeds_its_own_project_with_what_it_reads(staged: list[str]) -> None:
    steps: list[tuple[str, str, str]] = []

    def seed(alice: Any, project: dict[str, Any]) -> None:
        steps.append(("seed", project["id"], alice))

    def check(alice: Any, project: dict[str, Any]) -> None:
        steps.append(("check", project["id"], alice))

    sso.run_scenarios(
        [sso.Scenario("one", check, needs=(seed,)), sso.Scenario("two", check)], "bob", 2, Mock()
    )
    one = [step for step in steps if step[1] == "one"]
    assert one == [("seed", "one", "alice.one"), ("check", "one", "alice.one")]
    assert [step for step in steps if step[1] == "two"] == [("check", "two", "alice.two")]
    # The primers' and oligonucleotides' HELM refers to the monomer library in their project.
    needing = {s.name for s in sso.product((1, 2), fixtures=True) if sso.monomer_library in s.needs}
    assert needing == {"dna_actions", "oligonucleotides", "conjugates", "plasmids", "lots"}


def test_a_failure_stops_the_rest_from_starting_and_fails_the_whole(staged: list[str]) -> None:
    ran: list[str] = []

    def passes(alice: Any, project: dict[str, Any]) -> None:
        ran.append(project["id"])

    def fails(alice: Any, project: dict[str, Any]) -> None:
        sso.fail("it went wrong")

    scenarios = [
        sso.Scenario("broken", fails),
        sso.Scenario("later", passes),
        sso.Scenario("alone", passes, alone=True),
    ]
    with pytest.raises(SystemExit):
        sso.run_scenarios(scenarios, "bob", 1, Mock())
    assert ran == []


def test_each_persona_has_their_own_authenticator(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1_000_000 * 30 + 10.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(sso, "_OTP_WINDOWS", {})
    monkeypatch.setattr(
        sso, "_SEEDS", {"bob.one": b"12345678901234567890", "bob.two": b"09876543210987654321"}
    )
    monkeypatch.setattr(sso, "secret", Mock(side_effect=AssertionError("not the dev realm's")))

    first = sso.totp("bob.one")
    other = sso.totp("bob.two")
    assert clock[0] == 1_000_000 * 30 + 10.0  # neither waited for the other's code
    assert first != other
    sso.totp("bob.one")
    assert clock[0] >= 1_000_001 * 30  # their own second code waits, as before


def test_sign_in_checks_web_and_audit_logs_without_confusing_task_state_with_oauth() -> None:
    sso.check_sign_in_logs("request", [{"event": "Task state=RUNNING"}])
    with pytest.raises(SystemExit):
        sso.check_sign_in_logs("/login/?code=test", [])
    with pytest.raises(SystemExit):
        sso.check_sign_in_logs("", [{"logger": "iki.audit", "data": {"url": "?state=test"}}])
