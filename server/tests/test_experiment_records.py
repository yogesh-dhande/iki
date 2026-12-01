"""A witness signs the experiment's captured evidence, including the actual lot withdrawal,
under the review procedure its project chose when it was created (ADR 0302)."""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone
from first_party_dependencies import PLUGINS, build_order
from org_world import World, build_world
from scan_fixtures import clean_blob
from test_plugin_migrations import database, django, iki, migrate, sync
from test_signatures import begin, ready, second_factor_provider, signed
from test_signatures import evidence as authenticated

from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount, Movement
from iki_server.entities import protocols, services, states
from iki_server.entities.models import Entity, Revision
from iki_server.files.models import File
from iki_server.graph.models import Edge
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.reviews import choices
from iki_server.reviews.models import Choice
from iki_server.runs import catalog, queue, results
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, Job, RunEffect
from iki_server.signatures.models import Signature, Status
from iki_server.signatures.services import finish, verify
from iki_spec.compute import Binding

__all__ = ["database"]

EXPERIMENTS = PLUGINS / "experiments"
LOTS = PLUGINS / "lots"
PREFIX = "iki/experiments."
PROCEDURE = "iki/experiments.experiment_review@1"
#: The experiment review starter's binding: its own roles play the procedure's parts.
BINDING = {"author": PREFIX + "author", "reviewer": PREFIX + "reviewer", "qa": PREFIX + "qa"}
OBSERVED_AT = "2026-01-08T10:15:00Z"


def test_witnesses_sign_the_experiment_at_its_recorded_versions(
    tmp_path: Path, database: str
) -> None:
    build = tmp_path / "build"
    plugins = build_order(EXPERIMENTS, LOTS, PLUGINS / "protein")
    built = iki("plugin", "build", *plugins, "--output", build, cwd=PLUGINS)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    for flow in ("author_signed", "research", "regulated_qc"):
        exercised = django(
            build,
            database,
            "-c",
            "import django; django.setup(); from test_experiment_records import exercise; "
            f"exercise({flow!r})",
        )
        assert exercised.returncode == 0, exercised.stdout + exercised.stderr


def choose(world: World, flow: str, project: Project | None = None) -> Choice:
    """The project's Admin chooses how its new experiments are signed."""
    return choices.choose(
        world.users["admin"],
        project=project or world.project,
        type_name=PREFIX + "Experiment",
        procedure=PROCEDURE,
        flow=flow,
        binding=BINDING,
    )


def pinned(experiment: Entity) -> tuple[str, str]:
    values = services.current_values(services.specific(experiment))
    return values["review_procedure"], values["review_flow"]


def capture(world: World, experiment: Entity, result: Entity | None, *, reason: str = "") -> None:
    """Launch the installed capture action, give its command the worker payload and commit it."""
    action = catalog.action(PREFIX + "capture_results")
    assert action is not None
    env = f"{action.plugin}.{action.environment}"
    catalog.compute().bindings[env] = Binding(environment=env, templates=(("backend-small", 0),))
    run = runs.launch(
        world.users["editor"],
        action,
        world.project,
        {"experiment": [experiment.pk], "results": [result.pk] if result else []},
        {},
        reason=reason,
        reuse_results=False,
    )
    job = Job.objects.get(run=run)
    job.lease_token = uuid4()
    job.lease_expires_at = timezone.now() + queue.LEASE_TTL
    payload = queue.payload(job, run)
    with TemporaryDirectory() as staging:
        input_file, output_file = Path(staging) / "input.json", Path(staging) / "output.json"
        input_file.write_text(json.dumps(payload))
        command = subprocess.run(  # noqa: S603 - the installed plugin command
            [sys.executable, *action.command[1:]],
            cwd=EXPERIMENTS,
            env={**os.environ, "IKI_INPUT": str(input_file), "IKI_OUTPUT": str(output_file)},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert command.returncode == 0, command.stdout + command.stderr
        output = json.loads(output_file.read_text())
        update = output["updates"]["experiment"][0]
        update["reason"] = "An explanation invented by the action"
        with pytest.raises(results.InvalidOutput) as invented:
            results.checked(run, output)
        assert invented.value.errors[0]["pointer"] == "#/updates/experiment/0/reason"
        if reason:
            update["reason"] = reason
            results.checked(run, output)
        del update["reason"]  # the installed action leaves attribution to core
        with transaction.atomic():
            locked = ActionRun.objects.select_for_update().get(pk=run.pk)
            results.commit(locked, output)
    experiment.refresh_from_db()
    effect = RunEffect.objects.get(run=run, entity=experiment)
    assert effect.revision is not None
    revision = Revision.objects.get(entity=experiment, number=effect.revision)
    assert (revision.reason, revision.user, revision.via) == (reason, world.users["editor"], "run")


def sign(world: World, experiment: Entity, who: str, state: str, reason: str = "") -> Signature:
    signature = signed(
        world, who, str(experiment.pk), state, field="review", reason=reason
    ).signature
    assert signature is not None
    assert all(check.ok for check in verify(signature))
    experiment.refresh_from_db()
    assert states.values_of(experiment)["review"] == state
    return signature


def denied_draws(world: World, lot: Entity, given: amounts.Given) -> None:
    """Both ends need access, and private source IDs cannot be copied into another project."""
    other = Project.objects.create(team=world.other_team, name="Private experiment")
    visitor = world.users["outsider"]
    editor = world.users["editor"]
    ProjectMembership.objects.create(user=visitor, project=other, role=ProjectRole.EDITOR)
    # Until its Admin chooses how they're signed, the project can't create experiments.
    with pytest.raises(Refused, match="has no review procedure in Private experiment"):
        services.create(visitor, PREFIX + "Experiment", other, {"title": "Private run"})
    admin = world.users["admin"]
    ProjectMembership.objects.create(user=admin, project=other, role=ProjectRole.ADMIN)
    choose(world, "research", other)
    target = Entity.objects.get(
        pk=services.create(
            visitor, PREFIX + "Experiment", other, {"title": "Private run"}
        ).entity.pk
    )
    with pytest.raises(PermissionDenied):
        amounts.draw(visitor, lot, given, used_in=target)
    with pytest.raises(PermissionDenied):
        amounts.draw(editor, lot, given, used_in=target)
    # This operator can now edit both projects, but the source project's sharing policy
    # still applies to an experiment receipt that everyone in the destination could read.
    ProjectMembership.objects.create(user=editor, project=other, role=ProjectRole.EDITOR)
    world.project.allow_sharing = False
    world.project.save(update_fields=["allow_sharing"])
    with pytest.raises(PermissionDenied):
        amounts.draw(editor, lot, given, used_in=target)
    target.refresh_from_db()
    assert target.revision == 1
    assert not Movement.objects.filter(used_in=target).exists()
    assert not Edge.objects.filter(node=target, on=lot, kind="used").exists()
    assert Amount.objects.get(entity=lot).value == 2


def concurrent_draws(world: World, sample: Entity) -> None:
    """Two independent lots can reach one experiment without losing a receipt."""
    operator = world.users["admin"]
    target = Entity.objects.get(
        pk=services.create(
            operator, PREFIX + "Experiment", world.project, {"title": "Simultaneous draws"}
        ).entity.pk
    )
    lots = [
        Entity.objects.get(
            pk=services.create(
                operator,
                "iki/lots.GenericLot",
                world.project,
                {"of": str(sample.pk), "unit": "mg", "source": "bought"},
                amount={"value": 1, "unit": "mg"},
            ).entity.pk
        )
        for _ in range(2)
    ]
    start = Barrier(2, timeout=10)

    def withdraw(lot: Entity) -> str:
        try:
            start.wait()
            movement = amounts.draw(
                operator,
                lot,
                amounts.Given(Decimal("0.125"), "mg"),
                purpose="qa_sampling",
                used_in=target,
            )
            return str(movement.pk)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        movements = set(pool.map(withdraw, lots))
    target.refresh_from_db()
    receipts = services.current_values_of([target])[target.pk]["material_draws"]
    assert target.revision == 3
    assert {receipt["movement"] for receipt in receipts} == movements
    assert {receipt["record"] for receipt in receipts} == {str(lot.pk) for lot in lots}
    assert [Amount.objects.get(entity=lot).value for lot in lots] == [Decimal("0.875")] * 2


def duplicate_observations(world: World) -> None:
    author = Api(world.browser("editor"))
    colleague = Api(world.browser("admin"))
    note = {"observed_at": OBSERVED_AT, "note": "Duplicate observation"}
    made = author.post(
        "/entities",
        {
            "type": PREFIX + "Experiment",
            "project": str(world.project.pk),
            "values": {"title": "Two independent observations", "observations": [note]},
        },
    )
    assert made.status_code == 201, made.content
    ref = f"/entities/{made.json()['id']}"
    (first,) = made.json()["values"]["observations"]
    appended = colleague.patch(
        ref,
        {"values": {"observations": [first, note]}},
        headers={"If-Match": made["ETag"]},
    )
    assert appended.status_code == 200, appended.content
    old, duplicate = appended.json()["values"]["observations"]
    assert old["observation_id"] == first["observation_id"] != duplicate["observation_id"]
    assert old["note"] == duplicate["note"] and old["observed_at"] == duplicate["observed_at"]

    # An older client cannot silently choose between the two indistinguishable rows.
    ambiguous = problem(
        author.patch(
            ref, {"values": {"observations": [note]}}, headers={"If-Match": appended["ETag"]}
        ),
        422,
        "validation_failed",
    )
    assert ambiguous["errors"][0]["pointer"] == "#/values/observations/0/observation_id"

    removed = author.patch(
        ref,
        {"values": {"observations": [duplicate]}},
        headers={"If-Match": appended["ETag"]},
    )
    assert removed.status_code == 200, removed.content
    assert removed.json()["values"]["observations"] == [duplicate]
    one = author.get(f"{ref}/revisions/1").json()
    two = author.get(f"{ref}/revisions/2").json()
    three = author.get(f"{ref}/revisions/3").json()
    assert one["values"]["observations"] == [first]
    assert two["values"]["observations"] == [first, duplicate]
    assert three["changes"]["observations"] == {"before": [first, duplicate], "after": [duplicate]}
    assert [revision["user"]["id"] for revision in (one, two, three)] == [
        str(world.users[who].pk) for who in ("editor", "admin", "editor")
    ]


def uncited(world: World, result: Entity) -> None:
    """An author signs a record without a notebook entry or protocol, but a cited one names
    its revision."""
    editor = world.users["editor"]
    gel = Entity.objects.get(
        pk=services.create(
            editor,
            PREFIX + "Experiment",
            world.project,
            {
                "title": "Synthetic gel image",
                "eln_url": "https://eln.example.org/entry/43",
                "observations": [{"observed_at": OBSERVED_AT, "note": "Synthetic band"}],
            },
        ).entity.pk
    )
    capture(world, gel, result)
    ref = str(gel.pk)
    with pytest.raises(Refused, match="revision of the notebook entry"):
        begin(world, "editor", ref, "signed", field="review")
    services.update(editor, gel, {"eln_url": None}, expected_revision=gel.revision)
    gel.refresh_from_db()
    capture(world, gel, result)
    signature = sign(world, gel, "editor", "signed")
    evidence = json.loads(signature.content)["values"]
    assert evidence.get("eln_url") is None and evidence.get("protocol_id") is None
    assert evidence["review_flow"] == "author_signed"

    native = Entity.objects.get(
        pk=services.create(
            editor,
            PREFIX + "Experiment",
            world.project,
            {
                "title": "Notebook-only experiment",
                "body": [{"kind": "prose", "prose": [{"text": "The gel ran as expected."}]}],
            },
        ).entity.pk
    )
    capture(world, native, None)
    body = json.loads(sign(world, native, "editor", "signed").content)["values"]["body"]
    assert body[0]["prose"] == [{"text": "The gel ran as expected."}]


def native_notebook(world: World, source_experiment: Entity) -> None:
    """A witness can sign a native citation, and a new experiment keeps no evidence."""
    user = world.users["editor"]
    api = Api(world.browser("editor"))
    choose(world, "research")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name="iki/core.NotebookEntry",
        procedure="iki/core.notebook_review@1",
        flow="research",
        binding=BINDING,
    )
    source = Entity.objects.get(
        pk=services.create(
            user,
            "iki/core.NotebookEntry",
            world.project,
            {
                "title": "Native evidence",
                "body": [
                    {"kind": "prose", "prose": [{"text": "A dated record of the work"}]},
                ],
            },
        ).entity.pk
    )
    values: dict[str, Any] = {
        "title": "Experiment citing native evidence",
        "protocol_id": "SOP-8",
        "protocol_revision": "1",
        "native_notebook": [{"record_id": str(source.pk), "record_revision": 2}],
    }
    create = {"type": PREFIX + "Experiment", "project": str(world.project.pk)}
    problem(api.post("/entities", {**create, "values": values}), 422, "validation_failed")
    values["native_notebook"][0]["record_revision"] = 1
    made = api.post("/entities", {**create, "values": values})
    assert made.status_code == 201, made.content
    experiment = Entity.objects.get(pk=made.json()["id"])
    services.update(user, source, {"title": "Later title"}, expected_revision=1)
    capture(world, experiment, None)
    signature = sign(world, experiment, "admin", "witnessed")
    signed_values = json.loads(signature.content)["values"]
    assert signed_values["native_notebook"] == values["native_notebook"]
    api_record = api.get(f"/entities/{experiment.pk}").json()
    assert api_record["pinned"][0]["title"] == "Native evidence"
    assert api_record["pinned"][0]["revision"] == 1
    assert signed_values.get("eln_id") is None

    original = services.current_values(services.specific(source_experiment))
    assert original["result_pins"] and original["material_draws"]
    duplicate = api.post(
        f"/notebook-entries/{source_experiment.pk}/revisions/{source_experiment.revision}/start-from",
        {**create, "title": "A fresh run", "section_date": "2026-12-01"},
    )
    assert duplicate.status_code == 201, duplicate.content
    new = duplicate.json()
    assert new["type"] == PREFIX + "Experiment"
    assert new["values"]["result_pins"] == []
    assert not new["values"]["material_draws"]
    assert new["values"]["observations"] == []
    assert new["values"].get("eln_id") is None
    assert new["values"]["review"] == "recorded"
    assert new["values"]["started_from"] == [
        {"record_id": str(source_experiment.pk), "record_revision": source_experiment.revision}
    ]
    assert not Signature.objects.filter(entity_id=new["id"]).exists()

    # A native method pin satisfies the same procedure without external citation strings.
    from test_notebook_protocols import (
        APPROVER,
        PUBLISHER,
        date_in,
        draft,
        family,
        start_with,
        step,
    )

    for who, role in (
        ("editor", "iki/core.notebook_author"),
        ("admin", APPROVER),
        ("admin", PUBLISHER),
    ):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]), role=role
        )
        permissions.forget(world.users[who])
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": "iki/core.notebook_author", "approver": APPROVER},
    )
    version = draft(world, family(world), "1", body=[step("Confirm the display status.")])
    signed(world, "editor", version, "submitted", field="review")
    signed(world, "admin", version, "approved", field="review")
    number = Entity.objects.get(pk=version).revision
    states.set_state(
        world.users["admin"],
        Entity.objects.get(pk=version),
        protocols.PUBLICATION,
        "published",
        expected_revision=number,
    )
    started = start_with(world, version, type=PREFIX + "Experiment", section_date=date_in())
    assert started.status_code == 201, started.content
    experiment = Entity.objects.get(pk=started.json()["id"])
    path = f"/notebook-entries/{experiment.pk}/protocol-run"
    run = api.get(path).json()
    block = run["steps"][0]["block_id"]
    done = api.put(f"{path}/steps/{block}", {"status": "done"}, headers=seen(run["revision"]))
    assert done.status_code == 200, done.content
    capture(world, experiment, None)
    proof = json.loads(sign(world, experiment, "admin", "witnessed").content)["values"]
    assert proof["protocol_version"] == [
        {"record_id": version, "record_revision": number, "selection": "current_effective"}
    ]
    assert proof["protocol_steps"][0]["status"] == "done"
    assert proof.get("protocol_id") is None


def exercise(flow: str) -> None:
    world = build_world(flow + "-")
    ready(world, second_factor_provider())
    editor = world.users["editor"]
    choose(world, flow)
    for who, held in {
        "editor": ("author", "reviewer", "qa"),
        "admin": ("reviewer", "qa"),
        "runner": ("reviewer", "qa"),
        "viewer": ("qa",),
    }.items():
        membership = world.project.memberships.get(user=world.users[who])
        for role in held:
            LabRoleGrant.objects.create(membership=membership, role=PREFIX + role)
    if flow == "author_signed":
        # A colleague who also writes experiments, but not this one.
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users["runner"]),
            role=PREFIX + "author",
        )
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["admin"]), role="iki/lots.qa"
    )
    body = b"Synthetic observations for " + flow.encode()
    digest = hashlib.sha256(body).hexdigest()
    blob = clean_blob(
        sha256=digest,
        size=len(body),
        storage_uri=f"s3://test/{digest}",
    )
    attachment = File.objects.create(
        blob=blob, project=world.project, name="observations.csv", media_type="text/csv"
    )
    result = Entity.objects.get(
        pk=services.create(
            editor,
            "iki/protein.Protein",
            world.project,
            {
                "name": "Synthetic sequence result",
                # Each flow's run registers its own sequence: registry facts are shared.
                "sequence": {"author_signed": "GSAG", "research": "GSGA"}.get(flow, "GAGS"),
            },
        ).entity.pk
    )
    lot = Entity.objects.get(
        pk=services.create(
            editor,
            "iki/lots.GenericLot",
            world.project,
            {
                "of": str(result.pk),
                "unit": "mg",
                "source": "bought",
                "certificates": [str(attachment.pk)],
            },
            amount={"value": 2, "unit": "mg"},
        ).entity.pk
    )
    experiment = Entity.objects.get(
        pk=services.create(
            editor,
            PREFIX + "Experiment",
            world.project,
            {
                "title": "Synthetic run",
                "eln_id": "ELN-42",
                "eln_url": "https://eln.example.org/entry/42",
                "eln_revision": "entry-v3",
                "protocol_id": "SOP-7",
                "protocol_revision": "2",
                "observations": [{"observed_at": OBSERVED_AT, "note": "Synthetic run completed"}],
                "attachments": [str(attachment.pk)],
                "samples": [str(lot.pk)],
            },
        ).entity.pk
    )
    given = amounts.Given(Decimal("0.25"), "mg")
    with pytest.raises(amounts.Wrong, match="quarantined"):
        amounts.draw(editor, lot, given, used_in=experiment)
    assert Amount.objects.get(entity=lot).value == 2
    assert not Movement.objects.filter(used_in=experiment).exists()
    signed(world, "admin", str(lot.pk), "released", field="disposition")
    lot.refresh_from_db()
    if flow == "research":
        duplicate_observations(world)
        concurrent_draws(world, result)
        denied_draws(world, lot, given)
    capture(world, experiment, result)
    signer, opening = {
        "author_signed": ("editor", "signed"),
        "research": ("admin", "witnessed"),
        "regulated_qc": ("editor", "submitted"),
    }[flow]
    signing = begin(world, signer, str(experiment.pk), opening, field="review")
    # The author records another withdrawal while the signer is reauthenticating.
    before = experiment.revision
    movement = amounts.draw(editor, lot, given, used_in=experiment)
    experiment.refresh_from_db()
    assert experiment.revision == before + 1
    interrupted = finish(signing, authenticated(world, signer))
    assert interrupted.status == Status.FAILED and interrupted.signature_id is None
    assert "changed while you were signing in" in interrupted.message
    assert Edge.objects.filter(node=experiment, on=lot, kind="used").exists()
    assert movement.entity_id == lot.pk and movement.used_in_id == experiment.pk
    assert movement.change == Decimal("-0.25") and movement.balance == Decimal("1.75")

    # Corrections to the material evidence must come from a movement of the ledger.
    for by_run in (False, True):
        with pytest.raises(services.Invalid):
            services.update(
                editor,
                experiment,
                {"material_draws": []},
                expected_revision=experiment.revision,
                by_run=by_run,
            )
    # A later withdrawal changes the evidence the author closed. A new capture
    # reaffirms the result pins and includes the latest lot use.
    ref = str(experiment.pk)
    with pytest.raises(Refused):
        begin(world, signer, ref, opening, field="review")
    capture(world, experiment, result)
    if flow == "author_signed":
        for other in ("witnessed", "submitted"):
            with pytest.raises(Refused):
                begin(
                    world, "admin" if other == "witnessed" else "editor", ref, other, field="review"
                )
        with pytest.raises(PermissionDenied):
            begin(world, "viewer", ref, "signed", field="review")
        # Authorship is the author's own: a colleague with the role can't sign it for them.
        with pytest.raises(Refused):
            begin(world, "runner", ref, "signed", field="review")
        signature = sign(world, experiment, "editor", "signed")
        assert Signature.objects.filter(entity=experiment).count() == 1
        uncited(world, result)
    elif flow == "research":
        # The project moves to author sign-off meanwhile. The record keeps the procedure it
        # was created under, however often its evidence is captured again (ADR 0302): it
        # still needs a witness, and its author can't close it alone.
        choose(world, "author_signed")
        capture(world, experiment, result)
        assert pinned(experiment) == (PROCEDURE, "research")
        with pytest.raises(Refused):
            begin(world, "editor", ref, "signed", field="review")
        with pytest.raises(PermissionDenied):
            begin(world, "viewer", ref, "witnessed", field="review")
        with pytest.raises(Refused):
            begin(world, "editor", ref, "witnessed", field="review")
        with pytest.raises(Refused):
            begin(world, "editor", ref, "submitted", field="review")
        signature = sign(world, experiment, "admin", "witnessed")
        assert Signature.objects.filter(entity=experiment).count() == 1
    else:
        method_development(world)
        with pytest.raises(Refused):
            begin(world, "admin", ref, "witnessed", field="review")
        sign(world, experiment, "editor", "submitted")
        with pytest.raises(Refused):
            begin(world, "editor", ref, "reviewed", field="review")
        first_review = sign(world, experiment, "admin", "reviewed")
        sign(world, experiment, "admin", "recorded", "Reopen to correct the SOP revision")
        services.update(
            editor,
            experiment,
            {"protocol_revision": "2.1"},
            expected_revision=experiment.revision,
            reason="Corrected the SOP revision",
            allow_correction=True,
        )
        experiment.refresh_from_db()
        assert states.values_of(experiment)["review"] == "recorded"
        assert json.loads(first_review.content)["values"]["protocol_revision"] == "2"
        with pytest.raises(Refused):
            begin(world, "viewer", ref, "released", field="review")
        with pytest.raises(Refused):
            begin(world, "editor", ref, "submitted", field="review")
        no_reason = Api(world.browser("editor")).post(
            f"/actions/{PREFIX}capture_results/runs",
            {
                "project": str(world.project.pk),
                "inputs": {"experiment": ref, "results": [str(result.pk)]},
            },
        )
        assert no_reason.status_code == 422, no_reason.content
        assert "after its lock was lifted" in no_reason.content.decode()
        # The project moves to author sign-off meanwhile: a submission returned for
        # correction still finishes Regulated QC review (ADR 0302), never by its author alone.
        choose(world, "author_signed")
        capture(
            world, experiment, result, reason="Recapture the evidence against corrected SOP 2.1"
        )
        assert pinned(experiment) == (PROCEDURE, "regulated_qc")
        for other, who in (("signed", "editor"), ("witnessed", "admin")):
            with pytest.raises(Refused):
                begin(world, who, ref, other, field="review")
        sign(world, experiment, "editor", "submitted")
        sign(world, experiment, "admin", "reviewed", "Review the corrected SOP revision")
        with pytest.raises(Refused):
            begin(world, "admin", ref, "released", field="review")
        signature = sign(world, experiment, "viewer", "released")

    if flow == "research":
        native_notebook(world, experiment)

    signed_content = json.loads(signature.content)
    evidence: dict[str, Any] = signed_content["values"]
    assert (evidence["eln_id"], evidence["eln_url"], evidence["eln_revision"]) == (
        "ELN-42",
        "https://eln.example.org/entry/42",
        "entry-v3",
    )
    assert evidence["protocol_id"] == "SOP-7"
    assert evidence["protocol_revision"] == ("2.1" if flow == "regulated_qc" else "2")
    assert evidence["review_flow"] == flow
    assert evidence["samples"] == [str(lot.pk)]
    (observation,) = evidence["observations"]
    assert datetime.fromisoformat(observation["observed_at"]) == datetime.fromisoformat(OBSERVED_AT)
    assert observation["note"] == "Synthetic run completed"
    assert signed_content["files"] == {str(attachment.pk): digest}
    (draw,) = evidence["material_draws"]
    assert draw["record"] == str(lot.pk) and draw["record_revision"] == lot.revision
    assert (draw["movement"], draw["by"]) == (str(movement.pk), str(editor.pk))
    assert Decimal(draw["amount"]) == Decimal("0.25") and draw["unit"] == "mg"
    (pin,) = evidence["result_pins"]
    assert (pin["record_id"], pin["record_revision"]) == (str(result.pk), result.revision)
    assert (pin["entry_id"], pin["entry_revision"]) == (
        str(result.entry_id),
        services.entry_revision(result),
    )

    # Change a shared sequence fact and its project record independently after sign-off.
    services.update(editor, result, {"length": 4}, expected_revision=result.revision, by_run=True)
    services.update(
        editor, result, {"name": "Corrected result caption"}, expected_revision=result.revision
    )
    result.refresh_from_db()
    assert result.revision > pin["record_revision"]
    assert services.entry_revision(result) != pin["entry_revision"]
    historical = services.values_at(result, pin["record_revision"], pin["entry_revision"])
    assert historical["name"] == "Synthetic sequence result" and historical["length"] is None
    assert all(check.ok for check in verify(signature))
    # Its signer, reloading it, reads the result as it was captured, and what it's called
    # now apart.
    reader = Api(world.browser("viewer"))
    read = reader.get(f"/entities/{experiment.pk}").json()
    assert read["refs"][pin["result"]]["title"] == "Corrected result caption"
    assert read["pinned"] == [
        {
            "id": str(result.pk),
            "revision": pin["record_revision"],
            "entry_revision": pin["entry_revision"],
            "hrid": result.hrid,
            "title": "Synthetic sequence result",
        }
    ]
    at = reader.get(f"/entities/{experiment.pk}/revisions/{experiment.revision}").json()
    assert at["pinned"] == read["pinned"]
    # A page of records leaves it out.
    listed = reader.get("/entities", type=PREFIX + "Experiment").json()["items"]
    assert all(item["pinned"] == [] for item in listed)

    closed = experiment.revision
    with pytest.raises(amounts.Wrong, match="lock"):
        amounts.draw(editor, lot, given, used_in=experiment)
    experiment.refresh_from_db()
    assert experiment.revision == closed
    assert Movement.objects.filter(used_in=experiment).count() == 1
    assert Amount.objects.get(entity=lot).value == Decimal("1.75")


def method_development(world: World) -> None:
    from test_notebook_entries import prose, section

    author = world.users["editor"]
    method = "Compare the two display settings."
    reason = "We are developing the method for this instrument."
    record = Entity.objects.get(
        pk=services.create(
            author,
            PREFIX + "Experiment",
            world.project,
            {"title": "Develop a method", "body": [section("Method")]},
        ).entity.pk
    )
    path = str(record.pk)
    capture(world, record, None)
    with pytest.raises(Refused, match="no established method"):
        begin(world, "editor", path, "submitted", field="review")
    with pytest.raises(services.Invalid):
        services.update(
            author,
            record,
            {"no_established_method_reason": "  "},
            expected_revision=record.revision,
        )
    services.update(
        author, record, {"no_established_method_reason": reason}, expected_revision=record.revision
    )
    record.refresh_from_db()
    capture(world, record, None)
    with pytest.raises(Refused, match="write it in this entry"):
        begin(world, "editor", path, "submitted", field="review")
    with pytest.raises(services.Invalid):
        services.update(
            author, record, {"protocol_id": "SOP-42"}, expected_revision=record.revision
        )
    services.update(
        author,
        record,
        {"body": [prose(method)]},
        expected_revision=record.revision,
    )
    record.refresh_from_db()
    capture(world, record, None)
    shown = Api(world.browser("viewer")).get(f"/notebook-entries/{path}/protocol-run")
    assert shown.status_code == 200, shown.content
    assert shown.json()["no_established_method_reason"] == reason
    for who, state in (("editor", "submitted"), ("admin", "reviewed"), ("viewer", "released")):
        proof = sign(world, record, who, state)
        values = json.loads(proof.content)["values"]
        assert values["no_established_method_reason"] == reason
        assert values["body"][0]["prose"][0]["text"] == method
