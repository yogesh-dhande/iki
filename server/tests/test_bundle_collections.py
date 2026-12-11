"""A project's instrument collection rules move in its bundle (ADR 0378): each with its
editions and who saved them, the files it collected with where from and when, their
acquisitions, flags and links. A rule never collects as it arrives, and a file it collected
where it came from isn't collected again here.

At Lab A, the thermal-shift screen's plate reader (a SpectraMax iD5 in bay 3) exports a CSV
per plate to a share on the lab's NAS. Its collection rule was saved twice, collected
three exports into an acquisition a day, and flagged the one that was re-exported after
it was collected.
"""

import contextlib
import hashlib
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import requests
from api_client import Api
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from org_world import World
from test_bundle_imports import SOURCE, applied, run_tasks, same_people, upload, world
from test_workers import ROOMY, WorkerClient

from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, reading
from iki_server.bundles.models import BundleImport
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.files.collection_models import (
    Collection,
    CollectionFlag,
    CollectionLink,
    CollectionRule,
    CollectionRuleVersion,
)
from iki_server.files.models import Upload

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _same_people(world: World) -> None:
    same_people(world)


__all__ = ["world"]

SHARE = r"\\lab-nas01\plate-reader\exports"
READER = "SPECTRAMAX-BAY3"
#: A thermal-shift plate's export, as the plate reader writes it.
EXPORT = (
    b"User: Priya Raman,Path: TSA,Test run no.: 41\r\n"
    b"Test name: Thermal shift,Date: 12/01/2026,Time: 09:12\r\n"
    b"Well,Tm (C)\r\nA1,52.4\r\nA2,52.6\r\nB1,58.9\r\n"
)


class _UndoError(Exception):
    pass


@pytest.fixture(autouse=True)
def keep_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.realtime import views

    monkeypatch.setattr(views, "close_old_connections", lambda: None)


def collector(world: World, name: str = READER) -> WorkerClient:
    """The plate reader PC's collection worker, approved, collecting for the team."""
    token = Api(world.browser("compute_admin")).post(
        "/compute/registration-tokens",
        {
            "label": "Plate reader collectors",
            "tier": "self_hosted",
            "collection_only": True,
            "auto_approve": True,
            "teams": [str(world.team.pk)],
            "projects": [],
            "labels": ["plate-readers"],
        },
    )
    assert token.status_code == 201, token.content
    registered = WorkerClient(token.json()["token"]).post(
        "/register",
        {
            "name": name,
            "hostname": name.lower(),
            "version": "0.1.0",
            "capacity": ROOMY,
            "plugins": [],
            "collection_only": True,
        },
    )
    assert registered.status_code == 201, registered.content
    return WorkerClient(registered.json()["id"])


def configuration(worker: str, **overrides: Any) -> dict[str, Any]:
    return {
        "instrument": "SpectraMax iD5 (bay 3)",
        "folder": SHARE,
        "worker_id": worker,
        "include": ["**/*.csv"],
        "effective_from": "all",
        "grouping": {"by": "folder"},
        # Each export is named for the protein it screened.
        "linking": {
            "from_path": "name",
            "pattern": "{id}_thermal-shift.csv",
            "entity_type": "acme/protein.Protein",
        },
        **overrides,
    }


def control(world: World, rule: str, version: int, change: str) -> Any:
    who = "compute_admin" if change == "approve" else "admin"
    return Api(world.browser(who)).post(
        f"/projects/{world.project.pk}/collection-rules/{rule}/control",
        {"version": version, "change": change},
    )


def observe(
    worker: WorkerClient, rule: str, version: int, path: str, data: bytes, after: int
) -> Any:
    now = timezone.now() + timedelta(seconds=after)
    return worker.post(
        f"/collection/rules/{rule}/observe",
        {
            "version": version,
            "relative_path": path,
            "observed_at": now.isoformat(),
            "modified_at": now.isoformat(),
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
    )


def collect(
    worker: WorkerClient, rule: str, version: int, path: str, data: bytes, after: int
) -> None:
    """The collector sees a finished export, uploads it, and Iki files it."""
    seen = observe(worker, rule, version, path, data, after)
    assert seen.json()["state"] == "pending", seen.content
    transfer = f"/collection/rules/{rule}/files/{seen.json()['id']}"
    [part] = worker.post(f"{transfer}/parts", {"version": version, "numbers": [1]}).json()
    assert requests.put(part["url"], data=data, timeout=10).status_code == 200
    assert worker.post(f"{transfer}/complete", {"version": version}).status_code == 200
    run_tasks()
    assert observe(worker, rule, version, path, data, after).json()["state"] == "ready"


def screened(world: World, reader: WorkerClient) -> dict[str, Any]:
    """At Lab A: the rule, saved twice, and what it collected and flagged."""
    admin = Api(world.browser("admin"))
    hsp90 = Entity.objects.get(
        pk=services.create(
            world.users["admin"], "acme/protein.Protein", world.project, {"sequence": "MPEETQTQDQ"}
        ).entity.pk
    )
    made = admin.post(
        f"/projects/{world.project.pk}/collection-rules", configuration(reader.credential)
    )
    assert made.status_code == 200, made.content
    rule = made.json()["id"]
    assert control(world, rule, 1, "approve").status_code == 200
    assert control(world, rule, 1, "start").status_code == 200
    assert reader.post(f"/collection/rules/{rule}/health", {"version": 1}).status_code == 204
    first = f"2026-12-01/{hsp90.hrid}_thermal-shift.csv"
    collect(reader, rule, 1, first, EXPORT, 0)
    # Blank-plate reads aren't kept: the rule's second edition leaves them out.
    edited = admin.put(
        f"/projects/{world.project.pk}/collection-rules/{rule}",
        {"version": 1, "config": configuration(reader.credential, exclude=["**/blank-*.csv"])},
    )
    assert edited.json()["version"] == 2
    assert control(world, rule, 2, "approve").status_code == 200
    assert control(world, rule, 2, "start").status_code == 200
    assert reader.post(f"/collection/rules/{rule}/health", {"version": 2}).status_code == 204
    second = EXPORT.replace(b"run no.: 41", b"run no.: 42").replace(b"52.4", b"61.0")
    collect(reader, rule, 2, "2026-12-02/HSP90-NTD-L2_thermal-shift.csv", second, 10)
    # The first plate was re-exported with its baseline corrected: flagged, and kept as a
    # later version of the first.
    corrected = EXPORT.replace(b"52.4", b"52.1")
    collect(reader, rule, 2, first, corrected, 20)
    return {
        "rule": rule,
        "protein": hsp90.pk,
        "exports": {first: corrected, "2026-12-02/HSP90-NTD-L2_thermal-shift.csv": second},
        "collections": list(
            Collection.objects.filter(source__rule_id=rule).order_by("pk").values()
        ),
        "flags": list(CollectionFlag.objects.filter(source__rule_id=rule).values()),
        "editions": list(
            CollectionRuleVersion.objects.filter(rule_id=rule).order_by("version").values()
        ),
    }


def exported(world: World, tmp_path: Path, make: Callable[[], Any]) -> Path:
    """The whole project's bundle of what ``make`` makes at Lab A, which is then undone."""
    path = tmp_path / f"project-{len(list(tmp_path.iterdir()))}.tar.gz"
    with (
        override_settings(IKI_ENVIRONMENT=SOURCE),
        contextlib.suppress(_UndoError),
        transaction.atomic(),
    ):
        make()
        export.write(
            world.project,
            None,
            path,
            by=world.users["admin"],
            reason="Moving the thermal-shift screen to the institute's Iki",
            selection="The whole project",
        )
        raise _UndoError
    return path


def imported(world: World, path: Path) -> dict[str, Any]:
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    done = applied(api, made, reason="Moving the thermal-shift screen here")
    assert done["state"] == "applied", done
    return made


def decided(made: dict[str, Any]) -> dict[str, Any]:
    """The plan's decisions about each rule, as the import keeps them."""
    plan: dict[str, Any] = BundleImport.objects.get(pk=made["id"]).plan
    collections: dict[str, Any] = plan["members"]["collections"]
    return collections


def without_ids(rows: list[Any], *fields: str) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in fields} for row in rows]


def test_a_rule_arrives_with_what_it_collected_and_doesnt_collect_it_again(
    world: World, tmp_path: Path
) -> None:
    # The same plate reader PC collects here: its worker is registered on both.
    reader = collector(world)
    source: dict[str, Any] = {}
    path = exported(world, tmp_path, lambda: source.update(screened(world, reader)))
    bundle = reading.read(path, {}, limit=1024**3)
    rows = [line["row"] for line in bundle.lines("collections.ndjson")]
    # The rule first, then its acquisitions (a day each), sources, collections and flag.
    assert rows == ["rule", "acquisition", "acquisition", "source", "source"] + [
        "collection"
    ] * 3 + ["flag"]
    assert bundle.manifest["counts"]["collections"] == len(rows)
    assert {f["id"] for f in bundle.lines("files.ndjson")} >= {
        str(c["file_id"]) for c in source["collections"]
    }
    assert "iki_files.CollectionRule" not in bundle.manifest["not_carried"]

    made = imported(world, path)
    rule = source["rule"]
    assert made["plan"]["sections"]["collections"] == {
        "rules": 1,
        "add": 1,
        "extend": 0,
        "here": 0,
        "conflicts": 0,
        "paused": 0,
        "editions": 2,
        "acquisitions": 2,
        "sources": 2,
        "collections": 3,
        "flags": 1,
        "links": 2,
        "links_left": 0,
    }
    # Its editions as they were saved, by whom and when: no new one, its worker is here.
    assert (
        list(CollectionRuleVersion.objects.filter(rule_id=rule).order_by("version").values())
        == source["editions"]
    )
    here = CollectionRule.objects.get(pk=rule)
    assert (here.version, here.paused, here.approved_at, here.started_at) == (2, "", None, None)
    # What it collected, from where and when: by the worker named, not linked, since it
    # collected there.
    collections: list[dict[str, Any]] = [
        dict(c) for c in Collection.objects.filter(source__rule_id=rule).order_by("pk").values()
    ]
    assert without_ids(collections, "worker_id", "upload_id") == without_ids(
        source["collections"], "worker_id", "upload_id"
    )
    assert {c["worker_name"] for c in collections} == {READER}
    assert {(c["worker_id"], c["upload_id"]) for c in collections} == {(None, None)}
    later = next(c for c in collections if c["original_id"] is not None)
    assert later["original_id"] == min(c["id"] for c in collections)
    [flag] = CollectionFlag.objects.filter(source__rule_id=rule).values()
    [flagged] = source["flags"]
    assert (flag["kind"], flag["previous_sha256"], flag["observed_sha256"]) == (
        "changed",
        flagged["previous_sha256"],
        flagged["observed_sha256"],
    )
    assert (
        CollectionLink.objects.filter(
            collection__source__rule_id=rule, entity_id=source["protein"]
        ).count()
        == 2
    )
    # It arrived stopped, waiting for a Compute admin here.
    admin = Api(world.browser("admin"))
    read = admin.get(f"/projects/{world.project.pk}/collection-rules/{rule}").json()
    assert (read["status"], read["paused"]) == ("stopped", "")
    waiting = Api(world.browser("compute_admin")).get("/compute/collection-rules").json()
    assert [r["id"] for r in waiting["items"]] == [rule]
    files = admin.get(f"/projects/{world.project.pk}/collection-rules/{rule}/files").json()
    assert {f["worker_name"] for f in files["items"]} == {READER}
    assert {f["worker_id"] for f in files["items"]} == {None}

    # Approved and started here, its collector reports what's in the share: nothing is
    # collected again.
    uploads = Upload.objects.count()
    assert control(world, rule, 2, "approve").status_code == 200
    assert control(world, rule, 2, "start").status_code == 200
    reader.access = ""
    assert reader.post(f"/collection/rules/{rule}/health", {"version": 2}).status_code == 204
    for at, data in source["exports"].items():
        assert observe(reader, rule, 2, at, data, 60).json()["state"] == "ready"
    assert Upload.objects.count() == uploads
    assert Collection.objects.filter(source__rule_id=rule).count() == 3
    assert CollectionFlag.objects.filter(source__rule_id=rule).count() == 1


def test_a_rule_whose_collector_isnt_here_arrives_paused_with_its_history(
    world: World, tmp_path: Path
) -> None:
    source: dict[str, Any] = {}
    # The plate reader PC's worker is registered only at Lab A.
    path = exported(world, tmp_path, lambda: source.update(screened(world, collector(world))))
    made = imported(world, path)
    rule = source["rule"]
    why = (
        f"No collection worker here is {READER}, which collected for the rule at {SOURCE}: "
        "register that PC's worker here, then edit the rule to choose it."
    )
    assert made["plan"]["sections"]["collections"]["paused"] == 1
    assert decided(made)[rule]["paused"] == why
    here = CollectionRule.objects.get(pk=rule)
    assert (here.version, here.paused) == (2, why)
    assert (
        list(CollectionRuleVersion.objects.filter(rule_id=rule).order_by("version").values())
        == source["editions"]
    )
    assert Collection.objects.filter(source__rule_id=rule).count() == 3
    assert CollectionFlag.objects.filter(source__rule_id=rule).count() == 1
    read = Api(world.browser("admin")).get(f"/projects/{world.project.pk}/collection-rules/{rule}")
    assert (read.json()["status"], read.json()["paused"]) == ("paused", why)
    # Nobody can approve or start it until it's edited to name a collector here.
    assert (
        Api(world.browser("compute_admin")).get("/compute/collection-rules").json()["items"] == []
    )
    refused = control(world, rule, 2, "approve")
    assert refused.status_code == 409 and refused.json()["detail"] == why
    assert control(world, rule, 2, "start").status_code == 409
    reader = collector(world)
    edited = Api(world.browser("admin")).put(
        f"/projects/{world.project.pk}/collection-rules/{rule}",
        {"version": 2, "config": configuration(reader.credential, exclude=["**/blank-*.csv"])},
    )
    assert edited.status_code == 200, edited.content
    assert (edited.json()["version"], edited.json()["paused"]) == (3, "")
    assert control(world, rule, 3, "approve").status_code == 200


def test_a_collector_here_of_the_same_name_is_named_in_a_new_edition(
    world: World, tmp_path: Path
) -> None:
    source: dict[str, Any] = {}
    path = exported(world, tmp_path, lambda: source.update(screened(world, collector(world))))
    # The PC's worker registered here afresh: the same machine, under another ID.
    reader = collector(world)
    made = imported(world, path)
    rule = source["rule"]
    assert decided(made)[rule] | {"label": ""} == {
        "label": "",
        "action": "add",
        "editions": 2,
        "acquisitions": 2,
        "sources": 2,
        "collections": 3,
        "flags": 1,
        "links": 2,
        "links_left": 0,
        "paused": "",
        "worker": reader.credential,
    }
    editions = list(CollectionRuleVersion.objects.filter(rule_id=rule).order_by("version"))
    assert [e.version for e in editions] == [1, 2, 3]
    assert editions[2].config == {**editions[1].config, "worker_id": reader.credential}
    assert editions[2].configured_by == world.users["admin"]
    event = AuditEvent.objects.get(action="collection.rule_configured", target_id=rule)
    assert event.data["import"] == made["id"]
    assert event.data["after"]["worker_id"] == reader.credential
    assert CollectionRule.objects.get(pk=rule).version == 3


def test_a_second_bundle_of_the_same_rule_adds_nothing(world: World, tmp_path: Path) -> None:
    reader = collector(world)
    source: dict[str, Any] = {}
    path = exported(world, tmp_path, lambda: source.update(screened(world, reader)))
    imported(world, path)
    again = upload(Api(world.browser("admin")), world.project, path)
    assert decided(again)[source["rule"]]["action"] == "here"
    assert again["plan"]["sections"]["collections"]["here"] == 1
