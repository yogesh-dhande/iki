"""Registering files in place: one version of an object in an approved bucket, read for its hash."""

import contextlib
import hashlib
import uuid
from datetime import timedelta
from typing import Any

import pytest
import requests
from api_client import Api, problem
from django.utils import timezone
from org_world import World, build_world
from test_oauth import bearer, signed_in_token

from iki_server.audit.models import AuditEvent
from iki_server.files import services, storage
from iki_server.files.models import Blob, Registration
from iki_server.oauth import services as oauth
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db

LAB, PLAIN = "lab-data", "lab-plain"
CSV = b"well,od600\nA1,0.42\nA2,0.39\n"


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def lab(s3: Any, settings: Any) -> dict[str, Any]:
    """A versioned lab bucket and an unversioned one, both approved; keys of this test's own."""
    for name in (LAB, PLAIN):
        with contextlib.suppress(s3.exceptions.BucketAlreadyOwnedByYou):
            s3.create_bucket(Bucket=name)
    s3.put_bucket_versioning(Bucket=LAB, VersioningConfiguration={"Status": "Enabled"})
    settings.IKI_FILES_REGISTER_LOCATIONS = [
        {"uri": f"s3://{LAB}/runs/", "teams": ["structural-biology"]},
        {"uri": f"s3://{PLAIN}/", "teams": ["structural-biology"]},
    ]
    return {"s3": s3, "runs": f"runs/{uuid.uuid4().hex}"}


def put(lab: dict[str, Any], name: str, body: bytes, bucket: str = LAB) -> tuple[str, str]:
    """Stores an object; returns its URI and version."""
    key = f"{lab['runs']}/{name}"
    sent = lab["s3"].put_object(Bucket=bucket, Key=key, Body=body, ContentType="text/csv")
    return f"s3://{bucket}/{key}", sent.get("VersionId", "")


def api_as(world: World, principal: str = "editor") -> Api:
    return Api(world.browser(principal))


def register(api: Api, world: World, uri: str, **more: Any) -> Any:
    return api.post("/registrations", {"project": str(world.project.pk), "uri": uri, **more})


def run_tasks() -> int:
    return Runner(queues=["default"]).run_ready()


def test_a_registered_file_is_pinned_to_its_version(world: World, lab: dict[str, Any]) -> None:
    api = api_as(world)
    uri, first = put(lab, "plate-7.csv", CSV)
    started = register(api, world, uri)
    assert started.status_code == 202, started.content
    body = started.json()
    assert (body["state"], body["version"], body["size"]) == ("checking", first, len(CSV))
    assert (body["name"], body["media_type"]) == ("plate-7.csv", "text/csv")
    # The instrument writes the file again: the registered file is still the first version.
    put(lab, "plate-7.csv", b"overwritten\n")
    run_tasks()
    done = api.get(f"/registrations/{body['id']}").json()
    assert done["state"] == "ready", done
    file = done["file"]
    assert file["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert file["external"] is True
    blob = Blob.objects.get(pk=Blob.objects.get(files__pk=file["id"]).pk)
    assert (blob.storage_uri, blob.object_version) == (uri, first)
    response = api_as(world, "viewer").get(f"/files/{file['id']}/content")
    assert response.status_code == 302
    assert requests.get(response["Location"], timeout=30).content == CSV
    event = AuditEvent.objects.get(action="file.registered")
    assert event.data["uri"] == uri and event.data["version"] == first
    assert event.data["sha256"] == file["sha256"]


@pytest.mark.parametrize("policy, status", [("warn", 202), ("refuse", 422)])
def test_registration_checks_the_pinned_versions_remaining_retention(
    world: World,
    lab: dict[str, Any],
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    policy: str,
    status: int,
) -> None:
    settings.IKI_RECOVERY_WINDOW_DAYS = 30
    settings.IKI_FILES_REGISTRATION_POLICY = policy
    api = api_as(world)
    uri, pinned = put(lab, "plate.csv", CSV)
    bucket, key = storage.split_uri(uri)

    def remaining(found_bucket: str, found_key: str, found_version: str) -> Any:
        assert (found_bucket, found_key, found_version) == (bucket, key, pinned)
        return timezone.now() + timedelta(days=29)

    monkeypatch.setattr(storage, "locked_until", remaining)
    response = register(api, world, uri)
    assert response.status_code == status, response.content
    if policy == "warn":
        job = response.json()
        assert job["recovery"] == "warned" and "30 days" in job["recovery_warning"]
        run_tasks()
        file_id = api.get(f"/registrations/{job['id']}").json()["file"]["id"]
        assert api.get(f"/files/{file_id}").json()["origin"]["recovery"] == "warned"
    else:
        assert not Registration.objects.exists()
    monkeypatch.setattr(storage, "locked_until", lambda *_: timezone.now() + timedelta(days=31))
    assert register(api, world, uri).json()["recovery"] == "locked"


@pytest.mark.parametrize("bucket", [LAB, PLAIN])
def test_copy_keeps_its_own_bytes_and_original_provenance(
    world: World, lab: dict[str, Any], settings: Any, bucket: str
) -> None:
    settings.IKI_FILES_REGISTRATION_POLICY = "copy"
    settings.IKI_RECOVERY_WINDOW_DAYS = 30
    api = api_as(world)
    uri, pinned = put(lab, "plate.csv", CSV, bucket=bucket)
    job = register(api, world, uri).json()
    assert job["recovery"] == "copied"
    run_tasks()
    file = api.get(f"/registrations/{job['id']}").json()["file"]
    assert file["external"] is False
    assert file["sha256"] == hashlib.sha256(CSV).hexdigest()
    origin = api.get(f"/files/{file['id']}").json()["origin"]
    assert (origin["recovery"], origin["uri"], origin["version"]) == ("copied", uri, pinned)
    put(lab, "plate.csv", b"replaced\n", bucket=bucket)
    response = api.get(f"/files/{file['id']}/content")
    assert requests.get(response["Location"], timeout=30).content == CSV


def test_copy_refuses_an_unversioned_object_replaced_before_the_task(
    world: World, lab: dict[str, Any], settings: Any
) -> None:
    settings.IKI_FILES_REGISTRATION_POLICY = "copy"
    api = api_as(world)
    uri, _ = put(lab, "plate.csv", CSV, bucket=PLAIN)
    job = register(api, world, uri).json()
    put(lab, "plate.csv", b"x" * len(CSV), bucket=PLAIN)
    run_tasks()
    failed = api.get(f"/registrations/{job['id']}").json()
    assert failed["state"] == "failed"
    assert "changed or disappeared" in failed["error"]
    assert not Blob.objects.exists()


def test_a_version_can_be_named_and_registering_it_again_is_immediate(
    world: World, lab: dict[str, Any]
) -> None:
    api = api_as(world)
    uri, first = put(lab, "plate-8.csv", CSV)
    put(lab, "plate-8.csv", b"second\n")
    started = register(api, world, uri, version=first, name="Plate 8 (raw).csv")
    assert started.status_code == 202
    run_tasks()
    again = register(api, world, uri, version=first, media_type="text/csv; charset=utf-8")
    assert again.status_code == 201, again.content
    assert again.json()["state"] == "ready"
    assert again.json()["file"]["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert Blob.objects.filter(storage_uri=uri).count() == 1


def test_every_registration_checks_the_declared_type_against_its_pinned_bytes(
    world: World, lab: dict[str, Any]
) -> None:
    from test_file_acquired import realistic_ab1

    api = api_as(world)
    uri, version = put(lab, "instrument", realistic_ab1())
    bad = register(api, world, uri, media_type="text/csv").json()
    run_tasks()
    rejected = api.get(f"/registrations/{bad['id']}").json()
    assert rejected["state"] == "failed" and rejected["file"] is None
    assert "application/x-abi" in rejected["error"]
    assert not Blob.objects.filter(storage_uri=uri).exists()

    good = register(api, world, uri, version=version, media_type="application/octet-stream").json()
    run_tasks()
    done = api.get(f"/registrations/{good['id']}").json()
    assert done["media_type"] == done["file"]["media_type"] == "application/x-abi"
    assert done["file"]["acquired"]["source"] == "abif"
    # What it states is read from the pinned version, as its date is (ADR 0224).
    assert done["file"]["facts"]["instrument"] == {
        "value": "3730",
        "stated_in": "ABIF tag MODL 1 (model number)",
    }

    # The stored hash can be reused, but a second registration's claimed type is new.
    conflict = register(api, world, uri, version=version, media_type="image/jpeg")
    error = problem(conflict, 422, "validation_failed")["errors"][0]
    assert error["pointer"] == "#/media_type" and "application/x-abi" in error["detail"]
    assert Blob.objects.get(storage_uri=uri).files.count() == 1


def test_only_approved_versioned_objects_can_be_registered(
    world: World, lab: dict[str, Any]
) -> None:
    api = api_as(world)

    def refused(uri: str, **more: Any) -> str:
        body = problem(register(api, world, uri, **more), 422, "validation_failed")
        (error,) = body["errors"]
        return str(error["detail"])

    uri, _ = put(lab, "plate.csv", CSV)
    elsewhere = uri.replace("/runs/", "/private/")
    assert "locations your administrators approved for it (s3://lab-data/runs/" in refused(
        elsewhere
    )
    assert "approved" in refused(f"s3://{LAB}/runs/../private/plate.csv")
    assert "approved" in refused(f"s3://{LAB}-other/runs/plate.csv")
    assert "Name an object" in refused(f"s3://{LAB}/runs/")
    assert "Name an object" in refused("https://example.com/plate.csv")
    plain, _ = put(lab, "plate.csv", CSV, bucket=PLAIN)
    assert "doesn't keep versions" in refused(plain)
    assert refused(uri.replace("plate.csv", "nothing.csv")).startswith("There's no object")
    assert refused(uri, version="nope").startswith("There's no object at version nope")
    assert not Registration.objects.exists()


def test_objects_from_before_versioning_must_get_a_version_first(
    world: World, lab: dict[str, Any], settings: Any
) -> None:
    bucket = f"lab-{uuid.uuid4().hex[:12]}"
    lab["s3"].create_bucket(Bucket=bucket)
    old, _ = put(lab, "old.csv", CSV, bucket=bucket)
    lab["s3"].put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    settings.IKI_FILES_REGISTER_LOCATIONS = [{"uri": f"s3://{bucket}/", "teams": [world.team.slug]}]
    body = problem(register(api_as(world), world, old), 422, "validation_failed")
    assert "stored before the bucket kept versions" in body["errors"][0]["detail"]


def test_registering_takes_editor_and_registrations_are_their_makers(
    world: World, lab: dict[str, Any]
) -> None:
    uri, _ = put(lab, "plate.csv", CSV)
    problem(register(api_as(world, "viewer"), world, uri), 403, "forbidden")
    made = register(api_as(world), world, uri).json()
    assert api_as(world, "viewer").get(f"/registrations/{made['id']}").status_code == 404
    assert [r["id"] for r in api_as(world).get("/registrations").json()["items"]] == [made["id"]]
    assert api_as(world, "viewer").every("/registrations/locations") == [
        {"uri": f"s3://{LAB}/runs/"},
        {"uri": f"s3://{PLAIN}/"},
    ]


def rival(world: World) -> Project:
    """A project of another team, whose Editor is `outsider`, who has no role in world.project."""
    made = Project.objects.create(team=world.other_team, name="Fragment Screens")
    ProjectMembership.objects.create(
        project=made, user=world.users["outsider"], role=ProjectRole.EDITOR
    )
    return made


def test_a_location_serves_only_the_teams_and_projects_it_names(
    world: World, lab: dict[str, Any], settings: Any
) -> None:
    """Another team's Editor can't register, and so read, an object under this team's
    location: whether another project registered it, nobody did, or there's none."""
    owner = api_as(world)
    uri, _ = put(lab, "plate-7.csv", CSV)
    mine = register(owner, world, uri)
    assert mine.status_code == 202, mine.content
    run_tasks()
    assert owner.get(f"/registrations/{mine.json()['id']}").json()["state"] == "ready"

    other = rival(world)
    outsider = api_as(world, "outsider")
    unregistered, _ = put(lab, "plate-8.csv", CSV)
    answers = [
        outsider.post("/registrations", {"project": str(other.pk), "uri": tried})
        for tried in (uri, unregistered, uri.replace("plate-7", "plate-9"))
    ]
    details = {
        problem(answer, 422, "validation_failed")["errors"][0]["detail"] for answer in answers
    }
    assert details == {
        "Files can be registered in Fragment Screens only from the locations your "
        "administrators approved for it (none are set up). Upload this file instead, or ask "
        "them to add its location."
    }
    assert not Registration.objects.filter(project=other).exists()
    assert outsider.every("/registrations/locations") == []

    # Named, the project registers from the location; its team's other projects still can't.
    settings.IKI_FILES_REGISTER_LOCATIONS = [
        {"uri": f"s3://{LAB}/runs/", "teams": [world.team.slug], "projects": [other.slug]}
    ]
    theirs = outsider.post("/registrations", {"project": str(other.pk), "uri": unregistered})
    assert theirs.status_code == 202, theirs.content
    assert outsider.every("/registrations/locations") == [{"uri": f"s3://{LAB}/runs/"}]
    sibling = Project.objects.create(team=world.other_team, name="Covalent Hits")
    with pytest.raises(Refused, match="approved for it"):
        services.registration_location(unregistered, sibling)
    assert services.registration_location(unregistered, world.project)

    # A team some of whose projects are named gets only those.
    settings.IKI_FILES_REGISTER_LOCATIONS = [
        {"uri": f"s3://{LAB}/runs/", "teams": [world.team.slug], "projects": [world.archived.slug]}
    ]
    with pytest.raises(Refused, match="approved for it"):
        services.registration_location(unregistered, world.project)
    assert services.registration_location(unregistered, world.archived)


def test_iki_s_own_files_bucket_is_never_a_location(
    world: World, lab: dict[str, Any], settings: Any
) -> None:
    files_bucket = settings.IKI_FILES_BUCKET
    lab["s3"].put_object(Bucket=files_bucket, Key="runs/plate.csv", Body=CSV)
    team = [world.team.slug]
    for named, aliases in (
        (files_bucket, {}),
        ("iki-files-use1", {"iki-files-use1": files_bucket}),
    ):
        settings.IKI_FILES_BUCKET_ALIASES = aliases
        settings.IKI_FILES_REGISTER_LOCATIONS = [{"uri": f"s3://{named}/", "teams": team}]
        refused = register(api_as(world), world, f"s3://{named}/runs/plate.csv")
        assert (
            "approved for it" in problem(refused, 422, "validation_failed")["errors"][0]["detail"]
        )
    assert not Registration.objects.exists()


def test_registration_history_uses_the_tokens_current_projects(
    world: World, lab: dict[str, Any]
) -> None:
    api = api_as(world)
    uri, version = put(lab, "plate.csv", CSV)
    ready = register(api, world, uri).json()
    run_tasks()
    other_uri, _ = put(lab, "second.csv", CSV)
    failed = register(api, world, other_uri).json()
    Registration.objects.filter(pk=failed["id"]).update(state="failed", error="Could not read file")

    client, tokens = signed_in_token(world, scope="read")
    token = tokens["access_token"]
    ready_path = f"/registrations/{ready['id']}"
    before = bearer(token, "GET", ready_path).json()
    assert before["uri"] == uri and before["version"] == version
    assert before["file"]["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert "scan" not in before and before["file"]["scan"]["state"] == "clean"
    assert before["file"]["scan"]["decision_id"]
    oauth.grant(
        world.users["editor"],
        client,
        oauth.Grant(["read"], all_projects=False, projects=[world.archived]),
    )

    listed = {r["id"]: r for r in bearer(token, "GET", "/registrations").json()["items"]}
    for job, state in ((ready, "ready"), (failed, "failed")):
        status = bearer(token, "GET", f"/registrations/{job['id']}").json()
        assert (
            status
            == listed[job["id"]]
            == {
                "id": job["id"],
                "state": state,
                "created_at": job["created_at"],
                "file": None,
                "error": "",
            }
        )
    assert api.get(ready_path).json() == before

    ProjectMembership.objects.filter(user=world.users["editor"], project=world.project).delete()
    assert {r["id"]: r for r in api.get("/registrations").json()["items"]} == listed
    for job_id, redacted in listed.items():
        assert api.get(f"/registrations/{job_id}").json() == redacted


def test_registrations_still_checking_after_a_day_fail(world: World, lab: dict[str, Any]) -> None:
    uri, _ = put(lab, "plate.csv", CSV)
    made = register(api_as(world), world, uri).json()
    Registration.objects.filter(pk=made["id"]).update(
        expires_at=Registration.objects.get(pk=made["id"]).created_at - timedelta(seconds=1)
    )
    assert services.expire_registrations() == 1
    failed = Registration.objects.get(pk=made["id"])
    assert failed.state == "failed" and "in time" in failed.error
    # The queued check finds nothing to do.
    run_tasks()
    assert Registration.objects.get(pk=made["id"]).file is None


def test_buckets_elsewhere_are_signed_for_their_own_region(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.IKI_FILES_ENDPOINT_URL = ""
    settings.IKI_FILES_BUCKET = "iki"
    settings.IKI_FILES_REGION = "us-east-1"
    answers = {"old-bucket": None, "eu-bucket": "EU", "mumbai": "ap-south-1"}

    class Located:
        def get_bucket_location(self, Bucket: str) -> dict[str, Any]:  # noqa: N803 - boto3's
            return {"LocationConstraint": answers[Bucket]}

    storage.reset()
    monkeypatch.setattr(storage, "client", Located)
    assert storage.region_of("old-bucket") == "us-east-1"
    assert storage.region_of("eu-bucket") == "eu-west-1"
    assert storage.region_of("mumbai") == "ap-south-1"
    assert storage.region_of("iki") == "us-east-1"  # its own: never asked
    monkeypatch.undo()
    storage.reset()
    assert storage.signer_for("iki") is storage.signer()
