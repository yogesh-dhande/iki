"""Notebook amendment history survives export, offline verification and import."""

import tarfile
from pathlib import Path
from typing import Any

import pytest
from api_client import Api, seen
from org_world import World
from test_bundle_exports import run_tasks
from test_bundle_imports import SOURCE, applied, bundle_of, upload
from test_inspection_exports import _text, download, start
from test_notebook_amendments import release
from test_notebook_entries import draft_path, prose, response
from test_notebook_entries import world as world
from test_signature_bundles import TRUSTED
from test_signatures import signed

from iki_server.bundles import amendments, reading
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.org.models import OrgRole, OrgRoleAssignment, Project, ProjectRole
from iki_server.signatures import offline
from iki_server.signatures import services as signing
from iki_server.signatures.models import Signature

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]


def addendum(world: World, source: dict[str, Any], revision: int) -> dict[str, Any]:
    api = Api(world.browser("editor"))
    return response(
        api.post(
            draft_path(source) + "/amendments",
            {"title": "Addendum", "reason": "Wrong calculation", "body": [prose("Corrected")]},
            headers=seen(revision),
        ),
        201,
    )


def test_bundle_of_the_original_keeps_both_signed_versions(
    world: World, tmp_path: Path, settings: Any
) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = TRUSTED
    OrgRoleAssignment.objects.create(user=world.users["admin"], role=OrgRole.ORG_ADMIN)
    ids: dict[str, str] = {}

    def signed_pair() -> list[Entity]:
        source, proof = release(world)
        changed = addendum(world, source, proof.revision + 1)
        signed(world, "editor", changed["id"], "signed", field="review")
        ids.update(source=source["id"], amended=changed["id"])
        return [Entity.objects.get(pk=source["id"])]

    path = bundle_of(world, tmp_path, signed_pair, source=SOURCE)
    bundle = reading.read(path, TRUSTED, limit=1024**3)
    lines = {line["id"]: line for line in bundle.records("entities.ndjson")}
    assert set(lines) == set(ids.values())
    assert lines[ids["source"]]["amendment_chain"]["current"]["id"] == ids["amended"]
    assert {result.record for result in offline.verify(bundle) if result.valid} == set(ids.values())
    with pytest.raises(reading.BundleError, match="needs its source notebook"):
        amendments.validate([lines[ids["amended"]]])

    admin = Api(world.browser("admin"))
    done = applied(admin, upload(admin, world.project, path))
    assert done["state"] == "applied", done
    chain = response(admin.get(f"/notebook-entries/{ids['source']}/amendments"))
    assert chain["current"]["id"] == ids["amended"]
    found = Signature.objects.filter(entity_id__in=ids.values())
    assert found.count() == 2
    assert all(check.ok for signature in found for check in signing.verify(signature))


def test_inspection_pack_freezes_amendment_status_before_release(
    world: World, tmp_path: Path
) -> None:
    from test_comments import open_thread

    source, proof = release(world)
    fixed = addendum(world, source, proof.revision + 1)
    # Discussion on the released revision travels beside the frozen chain.
    released = Entity.objects.get(pk=source["id"]).revision
    _, thread = open_thread(
        Api(world.browser("viewer")),
        {"id": source["id"], "revision": released},
        body="Which lot was the standard curve run with?",
    )
    api, href = start(world, [{"record": source["id"]}])
    signed(world, "editor", fixed["id"], "signed", field="review")
    pdf_api, pdf_href = start(world, [{"record": source["id"]}], "copy")
    # Complete the pack before the copy so the test exercises both output formats.
    assert run_tasks() == 2

    # The runner has already completed both. Fetch the exact retained artifacts.
    import requests

    def retained(client: Api, url: str) -> bytes:
        assert response(client.get(url))["state"] == "ready"
        link = response(client.get(url + "/content-url"))
        return requests.get(link["url"], timeout=30).content

    path = tmp_path / "pack.tar.gz"
    path.write_bytes(retained(api, href))
    bundle = reading.read(path, TRUSTED, limit=1024**3)
    copies = {copy["record"]: copy for copy in bundle.lines("inspection.ndjson")}
    assert copies[source["id"]]["amendment_chain"]["current"]["id"] == source["id"]
    assert copies[source["id"]]["amendment_chain"]["pending"]["id"] == fixed["id"]
    assert copies[source["id"]]["amendment_chain"]["amended_by"] is None
    assert fixed["id"] in copies
    discussed = copies[source["id"]]
    assert discussed["revision"] == released
    assert [(c["action"], c["thread"]) for c in discussed["comments"]] == [
        ("comment.opened", thread["id"])
    ]
    verification = offline.verify(bundle)
    assert verification and all(result.valid for result in verification)
    with tarfile.open(path) as tar:
        copy = tar.extractfile(copies[source["id"]]["path"])
        assert copy is not None
        shown = _text(copy.read())
    assert "Amendment in review" in shown and "Amended by" not in shown
    assert "Which lot was the standard curve run with?" in shown
    shown = _text(retained(pdf_api, pdf_href))
    assert "Amended by" in shown and "Current conclusion" in shown


def test_inspection_pack_omits_an_amendment_after_access_is_lost(
    world: World, tmp_path: Path
) -> None:
    source, proof = release(world)
    fixed = addendum(world, source, proof.revision + 1)
    admin = world.users["admin"]
    world.project.allow_sharing = True
    world.project.save(update_fields=["allow_sharing"])
    receiving = Project.objects.create(team=world.team, name="Inspection")
    receiving.memberships.create(user=admin, role=ProjectRole.ADMIN)
    assert services.link(admin, Entity.objects.get(pk=source["id"]), receiving)

    api = Api(world.browser("admin"))
    started = response(
        api.post(
            f"/projects/{receiving.pk}/inspection-exports",
            {"kind": "pack", "records": [{"record": source["id"]}], "reason": "Internal QA"},
        ),
        202,
    )
    world.project.memberships.filter(user=admin).delete()
    data, ready = download(api, f"/inspection-exports/{started['id']}")
    assert ready["result"]["withheld"] == 1
    assert ready["result"]["omissions"]["amendments_withheld"] == 1

    path = tmp_path / "pack.tar.gz"
    path.write_bytes(data)
    bundle = reading.read(path, TRUSTED, limit=1024**3)
    (copy,) = bundle.lines("inspection.ndjson")
    assert copy["record"] == source["id"]
    assert copy["amendment_chain"]["pending"] is None
    released = {"id": source["id"], "revision": proof.revision + 1}
    assert copy["amendment_chain"]["current"] == released
    verification = offline.verify(bundle)
    assert verification and all(result.valid for result in verification)
    with tarfile.open(path) as tar:
        pdf = tar.extractfile(copy["path"])
        assert pdf is not None
        shown = _text(pdf.read())
    assert fixed["id"] not in shown
    assert "Amendment links were withheld because access changed." in shown
