"""A standby drain protects its publication even when a request reaches the database."""

import csv
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from subprocess import CompletedProcess
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from activity_csv import exported_csv
from api_client import Api, problem
from browser import Browser, Response, complete_saml_setup, complete_setup, path_of, sign_in_at_idp
from deploy.dev.virtual_passkey import VirtualPasskey
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connection, connections, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.tasks import TaskResultStatus
from django.test import Client, override_settings
from django.urls import path
from django.utils import timezone
from fake_idp import FakeIdP
from fake_saml_idp import FakeSamlIdP
from live_scim import live_token
from org_world import build_world, post
from preauthorisation_fixtures import PATH as BUDGETS
from preauthorisation_fixtures import budget, priced_vm
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from standby_promotion_evidence import owner_drain
from standby_run import Stage, execute
from task_fixtures import write_cutoff_row
from test_accounts import ADMIN
from test_api_entities import api_as
from test_bundle_exports import made
from test_delegation import Bot, delegate
from test_oauth import bearer, form_post, signed_in_token
from test_passkeys import ORIGIN, PersonalBrowser, enroll
from test_passkeys import invitation as invitation
from test_run_preauthorisations import start as start_budgeted
from test_runs import PREDICT, protein
from test_saml import ADA, start_sign_in
from test_scim import Scim
from test_states import sample
from test_triggers import NIGHTLY, robot, run_tasks, scheduled_on
from test_triggers import due as scheduled_trigger
from test_workers import queued, worker

from iki_server.accounts.models import IdentityProvider
from iki_server.accounts.session_policy import LAST_SEEN
from iki_server.audit.models import AuditEvent
from iki_server.bundles.models import BundleExport, ExportState
from iki_server.core import (
    cutover_data,
    db_roles,
    read_only,
    recovery_authority,
    recovery_mode,
    recovery_reconcile,
    standby_drain,
    standby_publisher,
    standby_seed,
    standby_transport,
)
from iki_server.core.models import DeploymentMode
from iki_server.core.standby_verify import _relations
from iki_server.entities import states
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.oauth import services as grants
from iki_server.oauth.models import Consent, GrantRestriction
from iki_server.plugins.models import PluginMigration
from iki_server.runs import catalog, endings, triggers
from iki_server.runs.models import ActionRun, Job, TriggerFiring, Worker, WorkerProof
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db(transaction=True)
PUBLICATION = "iki_test_standby_drain"
OPERATOR = "Recovery test"
EXPLANATION = "Verify the recovery cutoff"


@contextmanager
def _application() -> Iterator[None]:
    owner = connections[DEFAULT_DB_ALIAS]
    login = conninfo_to_dict(os.environ["IKI_APP_DATABASE_URL"])
    runtime = owner.copy(alias=DEFAULT_DB_ALIAS)
    runtime.settings_dict.update(USER=login["user"], PASSWORD=login["password"])
    connections[DEFAULT_DB_ALIAS] = runtime
    try:
        yield
    finally:
        runtime.close()
        connections[DEFAULT_DB_ALIAS] = owner


@pytest.fixture(autouse=True)
def operation_log(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.core import standby_operations

    monkeypatch.setattr(standby_operations, "operation", lambda *_: ExitStack())


@pytest.fixture(autouse=True)
def application_login(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    username = f"app_drain_{uuid4().hex}"
    role = sql.Identifier(username)
    password = token_urlsafe(32)
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(password))
        )
    try:
        db_roles.grant(username)
        database = connections[DEFAULT_DB_ALIAS].get_connection_params()
        address = {key: database[key] for key in ("host", "port", "dbname") if key in database}
        monkeypatch.setenv(
            "IKI_APP_DATABASE_URL", make_conninfo(user=username, password=password, **address)
        )
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("DROP OWNED BY {}").format(role))
            cursor.execute(sql.SQL("DROP ROLE {}").format(role))


@pytest.fixture(autouse=True)
def publication(application_login: None) -> Iterator[None]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT session_user")
        owner = cursor.fetchone()[0]
    standby_publisher.configure_publication(PUBLICATION, owner)
    try:
        yield
    finally:
        if session := recovery_mode.active():
            if session.restored and session.evidence_checked_at is None:
                session.evidence_checked_at = timezone.now()
                session.save(update_fields=["evidence_checked_at"])
            recovery_mode.disable(operator=OPERATOR, explanation="End test recovery")
        read_only.set_mode(enabled=False, operator=OPERATOR, explanation="End test maintenance")
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("DROP PUBLICATION {}").format(sql.Identifier(PUBLICATION)))


@pytest.mark.parametrize("login", ["owner", "member", "missing"])
def test_the_drain_refuses_an_unproven_or_privileged_app_login(
    login: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = os.environ["IKI_APP_DATABASE_URL"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT session_user")
        owner = cursor.fetchone()[0]
        if login == "member":
            cursor.execute(
                sql.SQL("GRANT {} TO {} WITH INHERIT FALSE").format(
                    sql.Identifier(owner), sql.Identifier(str(conninfo_to_dict(app)["user"]))
                )
            )
    if login == "owner":
        database = connections[DEFAULT_DB_ALIAS].get_connection_params()
        monkeypatch.setenv(
            "IKI_APP_DATABASE_URL",
            make_conninfo(app, user=owner, password=database.get("password", "")),
        )
    if login == "missing":
        monkeypatch.delenv("IKI_APP_DATABASE_URL")
    monkeypatch.setattr(standby_transport, "require_operator", lambda _: None)
    message = "Supply the deployment's app" if login == "missing" else "must be separate"
    with pytest.raises(CommandError, match=message):
        call_command("standby_drain", "begin", operator=OPERATOR, reason=EXPLANATION)
    with pytest.raises(ValueError, match=message), standby_drain.window(EXPLANATION):
        pytest.fail("The guard armed without a separate verified app login.")
    assert standby_drain.current() is None
    assert not read_only.reason() and recovery_mode.active() is None


def _published_rows() -> dict[str, cutover_data.TableEvidence]:
    with cutover_data.read_snapshot(120):
        tables, binary_cast = _relations(DEFAULT_DB_ALIAS, PUBLICATION)
        assert {
            Worker._meta.db_table,
            WorkerProof._meta.db_table,
            "iki_activity_batch",
            "iki_inspection_batch",
        } <= tables.keys()
        result = {}
        for name, oid in sorted(tables.items()):
            result[name] = cutover_data.table_evidence(name, oid, binary_text_cast=binary_cast)
        return result


def _refused(call: Callable[[], Response], *, recovery: bool = False) -> None:
    if recovery:
        recovery_mode.enable(operator=OPERATOR, explanation=EXPLANATION)
    else:
        read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    before = _published_rows()
    with _application():
        result = call()
    expected = "deployment_recovery_mode" if recovery else "deployment_read_only"
    problem(result, 409, expected)
    assert _published_rows() == before


@pytest.mark.parametrize("mode", ["read-only", "recovery"])
@pytest.mark.parametrize("path_kind", ["lease", "heartbeat"])
def test_worker_requests_keep_the_cutoff(mode: str, path_kind: str) -> None:
    world = build_world()
    queued(world)
    client = worker(world)
    lease = client.lease()
    assert lease.status_code == 200
    Worker.objects.filter(pk=client.credential).update(
        last_seen_at=timezone.now() - timedelta(minutes=1)
    )
    if path_kind == "lease":
        _refused(client.lease, recovery=mode == "recovery")
    else:
        _refused(
            lambda: client.report(lease.json(), "heartbeat", state="running"),
            recovery=mode == "recovery",
        )


@pytest.mark.parametrize("kind", ["identity", "token", "watch", "job-watch", "plugin-list"])
def test_worker_reads_cannot_change_the_cutoff(kind: str) -> None:
    world = build_world()
    queued(world)
    client = worker(world)
    lease = client.lease()
    assert lease.status_code == 200
    job = lease.json()["job"]
    if kind == "identity":
        _refused(lambda: client.call("GET", "/me"))
    elif kind == "token":
        _refused(client.exchange)
    elif kind == "watch":
        _refused(lambda: client.post("/watch?wait=0", {"jobs": {job["id"]: job["lease_token"]}}))
    elif kind == "job-watch":
        _refused(lambda: client.report(lease.json(), "watch?wait=0"))
    else:
        _refused(lambda: client.call("GET", "/plugins"))


@pytest.mark.parametrize("kind", ["activity", "exit"])
def test_browser_sessions_cannot_change_the_cutoff(kind: str) -> None:
    browser = build_world().browser("editor")
    session = browser.session
    session[LAST_SEEN] = time.time() - 120
    session.save()
    if kind == "activity":
        _refused(lambda: browser.get("/"))
    else:
        page = "/account/notifications/"
        assert browser.get(page).status_code == 200
        csrf = browser.cookies[settings.CSRF_COOKIE_NAME].value
        _refused(lambda: browser.post("/logout/", {"csrfmiddlewaretoken": csrf}))


def test_scim_reads_cannot_change_the_cutoff() -> None:
    world = build_world()
    client = Scim(live_token(world.users["org_admin"]))
    _refused(
        lambda: client.client.get(
            "/scim/v2/Users", secure=True, HTTP_AUTHORIZATION=f"Bearer {client.token}"
        )
    )


@pytest.mark.parametrize("kind", ["refresh", "revoke"])
def test_token_transactions_cannot_change_the_cutoff(kind: str) -> None:
    client, tokens = signed_in_token(build_world())
    if kind == "refresh":
        _refused(
            lambda: form_post(
                "/oauth/token/",
                {
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client.client_id,
                },
            )
        )
    else:
        _refused(
            lambda: form_post(
                "/oauth/revoke/",
                {"token": tokens["access_token"], "client_id": client.client_id},
            )
        )


@pytest.mark.usefixtures("s3")
@pytest.mark.parametrize(
    "kind", ["bundle", "inspection", "entity", "search", "revision-trail", "activity"]
)
def test_exports_cannot_change_the_cutoff(kind: str) -> None:
    world = build_world()
    record = made(world, {"sequence": "MKT", "name": "ABL1"})
    api = Api(world.browser("admin"))
    project = f"/projects/{world.project.pk}"
    if kind == "bundle":
        _refused(
            lambda: api.post(
                f"{project}/bundles",
                {
                    "entities": [record.hrid],
                    "reason": "Maintenance inspection",
                },
            )
        )
    elif kind == "inspection":
        _refused(
            lambda: api.post(
                f"{project}/inspection-exports",
                {
                    "kind": "pack",
                    "entities": [{"entity": str(record.pk), "revision": 1}],
                    "reason": "Maintenance inspection",
                    "linked": False,
                },
            )
        )
    elif kind == "entity":
        _refused(
            lambda: api.post(
                "/entity-exports",
                {
                    "format": "protein-fasta",
                    "entities": [record.hrid],
                },
            )
        )
    elif kind == "activity":
        auditor = world.browser("auditor")
        _refused(lambda: post(auditor, "/admin/audit/export.csv"))
    elif kind == "search":
        _refused(lambda: api.get("/entities/search.csv", project=str(world.project.pk)))
    else:
        _refused(lambda: api.get(f"/entities/{record.pk}/revisions.csv"))


def test_callback_cannot_change_the_cutoff(fake_idp: FakeIdP) -> None:
    assert path_of(complete_setup(Browser(), fake_idp, ADMIN)) == "/setup/done/"
    browser = Browser()
    page = browser.get("/login/")
    action = re.search(r'<form method="post" action="([^"]+)"', page.content.decode())
    assert action
    start = browser.submit("/login/", {"next": "/"}, action=action.group(1))
    _refused(lambda: sign_in_at_idp(browser, fake_idp, start, ADMIN))


def test_federation_finish_cannot_change_the_cutoff(saml_idp: FakeSamlIdP) -> None:
    assert path_of(complete_saml_setup(Browser(), saml_idp, "ada-1", ADA)) == "/setup/done/"
    browser, authn = start_sign_in(Browser())
    acs = browser.post(
        "/accounts/saml/sso/acs/",
        {
            "SAMLResponse": saml_idp.respond(authn, name_id="ada-1", attributes=ADA),
            "RelayState": authn.relay_state,
        },
        HTTP_ORIGIN="https://idp.example.com",
    )
    assert acs.status_code == 302
    _refused(lambda: browser.get(path_of(acs)))


def test_personal_sign_in_cannot_change_the_cutoff(invitation: str) -> None:
    key = VirtualPasskey(ORIGIN)
    enroll(PersonalBrowser(), invitation, key)
    browser = PersonalBrowser()
    assert browser.get("/login/").status_code == 200
    options = browser.challenge("login", {})
    proof = key.assert_key(options["publicKey"])
    _refused(lambda: browser.answer("authenticate", options, proof))


def test_runner_renewal_cannot_change_the_cutoff() -> None:
    runner = Runner(queues=["default"])
    task = TaskRecord.objects.create(
        task_path="iki_server.bundles.exports.write_export", queue_name="default"
    )
    claimed = runner.claim()
    assert claimed is not None and claimed.pk == task.pk and claimed.lease_token
    runner.running.add((task.pk, claimed.lease_token))
    read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    before = _published_rows()
    with _application():
        runner.renew_leases()
        assert runner.recover_expired() == 0
    assert _published_rows() == before


@pytest.mark.parametrize("when", ["task write", "recording outcome"])
def test_a_guarded_job_finishes_once_after_the_drain(
    when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = Runner(queues=["default"])
    marker = uuid4()
    entered, proceed, wrote = Event(), Event(), Event()
    insert = standby_seed.write_marker

    def write_marker(marker_id: UUID) -> int:
        if entered.is_set():
            return insert(marker_id)
        if when == "recording outcome":
            xid = insert(marker_id)
            entered.set()
            assert proceed.wait(10)
            wrote.set()
            return xid
        entered.set()
        assert proceed.wait(10)
        try:
            return insert(marker_id)
        except DatabaseError as error:
            assert standby_drain.refusal(error) == standby_drain.Refusal(EXPLANATION)
            raise
        finally:
            wrote.set()

    def run() -> None:
        with _application():
            assert runner.run_ready() == (2 if when == "task write" else 1)

    monkeypatch.setattr(standby_seed, "write_marker", write_marker)
    result = write_cutoff_row.enqueue(str(marker))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            assert entered.wait(10)
            with standby_drain.window(EXPLANATION):
                proceed.set()
                assert wrote.wait(10)
                result.refresh()
                assert result.status == TaskResultStatus.RUNNING and result.attempts == 1
        finally:
            proceed.set()
        future.result(timeout=15)

    finished = TaskRecord.objects.get(pk=result.id)
    assert finished.status == TaskResultStatus.SUCCESSFUL and finished.attempts == 1
    assert not finished.errors
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM iki_recovery_seed_marker WHERE id = %s", [marker])
        assert cursor.fetchone() == (1,)


@override_settings(IKI_EGRESS_PROXY_URL="http://egress-proxy:3128")
def test_a_due_schedule_runs_once_after_the_drain() -> None:
    world = build_world()
    account = robot(world)
    with _blocked_by_guard():
        triggers.enable(world.users["admin"], world.project, NIGHTLY, run_as=account)
    scheduled_on(world, account)
    row = scheduled_trigger(world)
    assert row.enablement and row.enablement.actor == world.users["admin"]
    at = row.next_run_at
    assert at is not None
    with standby_drain.window(EXPLANATION), _application():
        assert triggers.tick(at) == 0
        assert scheduled_trigger(world).next_run_at == at
        assert not TriggerFiring.objects.exists()
    with _application():
        assert triggers.tick(at) == 1
        assert triggers.tick(at) == 0
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.scheduled_for == at
    assert firing.run_id is not None and firing.enablement_id == row.enablement_id


@pytest.mark.parametrize("local", [True, False], ids=["local", "physical-copy"])
def test_only_a_local_drain_pauses_the_lease_clock(local: bool) -> None:
    world = build_world()
    queued(world)
    client = worker(world)
    lease = client.lease().json()
    runner = Runner(queues=["default"])
    result = write_cutoff_row.enqueue(str(uuid4()))
    assert runner.claim() is not None
    now = timezone.now()
    deadline = now - timedelta(seconds=30)
    Job.objects.update(lease_expires_at=deadline)
    TaskRecord.objects.filter(pk=result.id).update(lease_expires_at=deadline)
    with standby_drain.window(EXPLANATION):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT obj_description(to_regprocedure(%s), 'pg_proc')", [standby_drain.FUNCTION]
            )
            state = json.loads(cursor.fetchone()[0])
            # Move the guard's clock back past the lease deadline without sleeping.
            state["armed_at"] = (now - timedelta(minutes=1)).isoformat()
            if not local:
                state["postmaster_started_at"] = state["armed_at"]
            cursor.execute(
                sql.SQL("COMMENT ON FUNCTION public.iki_standby_write_guard() IS {}").format(
                    sql.Literal(json.dumps(state))
                )
            )
        assert TaskRecord.objects.get(pk=result.id).lease_expires_at == deadline
    claimed = TaskRecord.objects.get(pk=result.id)
    assert claimed.status == TaskResultStatus.RUNNING
    assert claimed.attempts == 1 and not claimed.errors
    job = Job.objects.get()
    if local:
        assert job.lease_expires_at is not None and job.lease_expires_at > now
        assert client.report(lease, "fail", reason="failed").status_code == 200
        assert claimed.lease_expires_at is not None and claimed.lease_expires_at > now
        with _application():
            assert runner.recover_expired() == 0
    else:
        assert claimed.lease_expires_at == deadline
        assert job.lease_expires_at == deadline
        problem(client.report(lease, "fail", reason="failed"), 409, "stale_lease")


@pytest.mark.usefixtures("s3")
def test_a_deferred_bundle_export_resumes_its_existing_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    record = made(world, {"name": "ABL1", "sequence": "MKT"})
    request = Api(world.browser("admin")).post(
        f"/projects/{world.project.pk}/bundles",
        {"entities": [record.hrid], "reason": "Keep this dataset"},
    )
    assert request.status_code == 202, request.content
    export = BundleExport.objects.get(pk=request.json()["id"])
    uploaded, proceed, deferred = Event(), Event(), Event()
    runner = Runner(queues=["default"])
    upload = storage.upload_file
    defer = runner._defer

    def upload_file(path: Path, key: str, media_type: str) -> None:
        upload(path, key, media_type)
        if not uploaded.is_set():
            uploaded.set()
            assert proceed.wait(10)

    def defer_export(task: TaskRecord) -> str:
        deferred.set()
        return defer(task)

    def run() -> None:
        with _application():
            assert runner.run_ready() == 2

    monkeypatch.setattr(storage, "upload_file", upload_file)
    monkeypatch.setattr(runner, "_defer", defer_export)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            assert uploaded.wait(10)
            with standby_drain.window(EXPLANATION):
                proceed.set()
                assert deferred.wait(10)
                export.refresh_from_db()
                assert export.state == ExportState.WRITING
                assert not AuditEvent.objects.filter(action="bundle.exported").exists()
        finally:
            proceed.set()
        future.result(timeout=15)
    export.refresh_from_db()
    assert export.state == ExportState.READY
    assert AuditEvent.objects.filter(action="bundle.exported").count() == 1


@contextmanager
def _blocked_by_guard() -> Iterator[None]:
    before = _published_rows()
    with standby_drain.window(EXPLANATION), _application(), pytest.raises(DatabaseError) as raised:
        yield
    assert standby_drain.refusal(raised.value) == standby_drain.Refusal(EXPLANATION)
    assert _published_rows() == before


@pytest.mark.parametrize("change", ["narrow", "revoke", "end-delegations"])
def test_grant_restrictions_wait_for_writes(change: str) -> None:
    world = build_world()
    editor = world.users["editor"]
    if change == "end-delegations":
        bot = Bot(world)
        consent = delegate(world, bot)
    else:
        client, _ = signed_in_token(world, scope="read write run")
        consent = Consent.objects.get(client=client)
    grant = consent.grant

    def restrict() -> None:
        if change == "end-delegations":
            grants.set_acts_for_people(bot.client, False, by=world.users["org_admin"])
        elif change == "revoke":
            grants.revoke_consent(Consent.objects.get(grant=grant), by=editor)
        else:
            grants.grant(editor, client, grants.Grant(["read"], True, []))

    with _blocked_by_guard():
        restrict()
    with _application():
        restrict()
    assert GrantRestriction.objects.get(grant=grant).narrowed == (change == "narrow")


def test_budget_changes_and_launch_reservations_wait_for_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = build_world()
    priced_vm(monkeypatch, tmp_path)
    try:
        runner = api_as(world, "runner")
        record = protein(runner, world.project)["id"]
        _, tokens = signed_in_token(world, "runner", scope="read write run")
        [item] = [c for c in runner.every(BUDGETS) if c["kind"] == "token"]
        path = f"{BUDGETS}/{item['credential']}"

        def refused(call: Callable[[], Response]) -> None:
            with standby_drain.window(EXPLANATION):
                before = _published_rows()
                with _application():
                    problem(call(), 409, "deployment_read_only")
                assert _published_rows() == before

        refused(lambda: runner.put(path, {"amount": "1", "kinds": ["vm"]}))
        given = budget(runner, "token")
        refused(lambda: runner.put(path, {"amount": "2", "kinds": ["vm"]}))
        refused(lambda: runner.delete(path))
        refused(
            lambda: bearer(
                tokens["access_token"],
                "POST",
                f"/actions/{PREDICT}/runs",
                {
                    "project": str(world.project.pk),
                    "inputs": {"protein": record},
                    "reuse": False,
                },
            )
        )
        launched = start_budgeted(world, tokens["access_token"], record)
        assert launched["preauthorisation"] == given["id"]
        assert ActionRun.objects.get(pk=launched["id"]).reserved_cost == 1
    finally:
        catalog.compute.cache_clear()


def test_worker_outcome_and_its_evidence_wait_for_writes() -> None:
    world = build_world()
    run = ActionRun.objects.get(pk=queued(world)["id"])
    client = worker(world)
    job = client.lease().json()
    with standby_drain.window(EXPLANATION):
        before = _published_rows()
        with _application():
            problem(client.report(job, "fail", reason="failed"), 409, "deployment_read_only")
        assert _published_rows() == before
    with _application():
        assert client.report(job, "fail", reason="failed").status_code == 200
    run.refresh_from_db()
    assert run.finished
    assert AuditEvent.objects.filter(action="run.ended", target_id=str(run.pk)).count() == 1
    with _blocked_by_guard():
        endings.disposition(run)


def test_provider_change_and_its_attribution_wait_for_writes(fake_idp: FakeIdP) -> None:
    assert path_of(complete_setup(Browser(), fake_idp, ADMIN)) == "/setup/done/"
    provider = IdentityProvider.objects.get()
    provider.display_name = "Updated issuer"
    with _blocked_by_guard():
        provider.save(setup_operation="setup test")
    with _application():
        provider.save(setup_operation="setup test")
    assert AuditEvent.objects.filter(
        action="identity_provider.changed",
        target_id=str(provider.pk),
        data__setup_operation="setup test",
    ).exists()


@pytest.mark.parametrize(
    ("disposition", "drained"), [("unreachable", False), ("unreachable", True), ("drained", True)]
)
@pytest.mark.usefixtures("s3")
def test_the_promotion_trail_survives_the_cutoff(
    disposition: str, drained: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world()
    monkeypatch.setattr(standby_transport, "require_operator", lambda _: None)
    if drained:
        owner_drain("begin", operator=OPERATOR, reason="Drain for promotion")
        drain = AuditEvent.objects.get(action="deployment.recovery_mode_enabled")
        assert drain.actor_label == OPERATOR
        # The deployment mode is local. The recovery session and its audit row replicate.
        DeploymentMode.objects.filter(pk=1).update(reason="")
    marker = uuid4()
    standby_seed.write_marker(marker)
    with connection.cursor() as cursor:
        cursor.execute("SELECT recorded_at FROM iki_recovery_seed_marker WHERE id=%s", [marker])
        at = cursor.fetchone()[0]
    old = recovery_authority.Authority(
        generation="source",
        deposed=set(),
        selected=recovery_authority.RecoveryPoint(
            generation="source",
            marker=str(marker),
            cutoff_at=at,
            build="test",
        ),
    )
    authority = recovery_authority.begin_promotion(
        old, expected_generation="source", incoming="new", disposition=disposition, operator="Lead"
    )
    monkeypatch.setattr(recovery_authority, "read_version", lambda _: (authority, "2"))
    monkeypatch.setattr(recovery_reconcile, "since", lambda *_: ())
    with override_settings(
        IKI_BACKUP_HEALTH={"provider": "gcp", "authority": {"generation": "new"}}
    ):
        for _ in range(2):
            call_command(
                "standby_drain", "promote", "--operator", "Responder", "--reason", EXPLANATION
            )
        recovery_reconcile.reconcile(operator=OPERATOR, explanation="Confirm outside receipts")
        owner_drain("end", operator=OPERATOR, reason="Reconciled")
    event = AuditEvent.objects.get(action="deployment.recovery_mode_enabled", data__restored=True)
    assert event.actor_label == "Responder"
    assert authority.promotion
    expected = {
        "promoted_by": "Lead",
        "promoted_at": authority.promotion.promoted_at.isoformat().replace("+00:00", "Z"),
        "data_until": at.isoformat().replace("+00:00", "Z"),
        "cutoff_marker": str(marker),
        "previous_database": disposition,
        "previous_generation": "source",
        "new_generation": "new",
        "drain_recorded": drained,
    }
    assert event.data.items() >= expected.items()
    auditor = world.browser("auditor")
    params = {"action": event.action, "actor": event.actor_label}
    page = auditor.get("/admin/audit/", params).content.decode()
    for key, value in expected.items():
        assert key.replace("_", " ").capitalize() in page
        assert str(value if key != "drain_recorded" else ("Yes" if drained else "No")) in page
    exported = exported_csv(auditor, params)
    [row] = csv.DictReader(StringIO(exported.decode()))
    assert row["Actor"] == "Responder"
    assert json.loads(row["Details"]) == event.data


def test_only_owner_control_changes_continue_with_named_evidence() -> None:
    app = str(conninfo_to_dict(os.environ["IKI_APP_DATABASE_URL"])["user"])
    with standby_drain.window(EXPLANATION):
        # A recovery administrator prepares the serving login before opening writes.
        with pytest.raises(CommandError, match="--operator"):
            call_command("grant_app_privileges", "--role", app)
        call_command(
            "grant_app_privileges", "--role", app, "--operator", OPERATOR, stdout=StringIO()
        )
        event = AuditEvent.objects.get(action="deployment.privileges_granted", data__role=app)
        assert event.actor_label == OPERATOR
        with _application(), pytest.raises(DatabaseError) as raised:
            standby_seed.write_marker(uuid4())
        assert standby_drain.refusal(raised.value) == standby_drain.Refusal(EXPLANATION)


def test_the_drain_covers_owner_executed_lock_transitions() -> None:
    record = Entity.objects.get(pk=sample(build_world())["id"])
    with standby_drain.window(EXPLANATION), _application(), pytest.raises(DatabaseError) as raised:
        states.transition_lock(record.pk, [], ["status"], remember=True)
    assert standby_drain.refusal(raised.value) == standby_drain.Refusal(EXPLANATION)
    record.refresh_from_db()
    assert not record.locked_by and not record.has_been_locked


def test_drain_refresh_and_removal_preserve_append_only_migration_history() -> None:
    with standby_drain.window(EXPLANATION):
        archived = PluginMigration.objects.create(
            app="example", name="0001_initial", sha256="a" * 64, source=""
        )
        with transaction.atomic():
            standby_drain.refresh()
        with pytest.raises(DatabaseError, match="history is append-only"):
            PluginMigration.objects.filter(pk=archived.pk).update(source="replacement")
    with pytest.raises(DatabaseError, match="history is append-only"):
        PluginMigration.objects.filter(pk=archived.pk).delete()
    assert PluginMigration.objects.get(pk=archived.pk).source == ""


def test_a_new_publication_member_is_guarded_at_schema_commit() -> None:
    read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            standby_drain.lock_control()
            cursor.execute("CREATE TABLE release_records (id integer PRIMARY KEY)")
            login = conninfo_to_dict(os.environ["IKI_APP_DATABASE_URL"])["user"]
            cursor.execute(
                sql.SQL("GRANT INSERT ON release_records TO {}").format(sql.Identifier(str(login)))
            )
            cursor.execute(
                sql.SQL("ALTER PUBLICATION {} ADD TABLE release_records").format(
                    sql.Identifier(PUBLICATION)
                )
            )
            standby_drain.refresh()
        with _application(), pytest.raises(DatabaseError) as raised, connection.cursor() as cursor:
            cursor.execute("INSERT INTO release_records VALUES (1)")
        assert standby_drain.refusal(raised.value) == standby_drain.Refusal(EXPLANATION)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM release_records")
            assert cursor.fetchone() == (0,)
    finally:
        read_only.set_mode(enabled=False, operator=OPERATOR, explanation="Release complete")
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS release_records")


def write_from_new_path(request: HttpRequest) -> HttpResponse:
    TaskRecord.objects.create(task_path="new_write", queue_name="default")
    return JsonResponse({"accepted": True})


def read_from_new_path(request: HttpRequest) -> HttpResponse:
    return JsonResponse({"count": TaskRecord.objects.count()})


urlpatterns = [
    path("api/v1/new-write/", write_from_new_path),
    path("api/v1/new-read/", read_from_new_path),
]


@override_settings(ROOT_URLCONF=__name__)
def test_the_database_refuses_a_new_write_path_during_the_short_drain() -> None:
    client = Client()
    before = _published_rows()
    with ExitStack() as pinned:
        with standby_drain.window(EXPLANATION):
            standby_seed.write_marker(uuid4())
            inside = _published_rows()
            with _application():
                assert client.get("/api/v1/new-read/", secure=True).status_code == 200
                problem(client.get("/api/v1/new-write/", secure=True), 409, "deployment_read_only")
            assert _published_rows() == inside
            pinned.enter_context(cutover_data.read_snapshot(120))
        assert _published_rows() == inside
    assert inside["iki_recovery_seed_marker"].rows == before["iki_recovery_seed_marker"].rows + 1
    assert {name: item.definition for name, item in before.items()} == {
        name: item.definition for name, item in inside.items()
    }
    with _application():
        assert client.get("/api/v1/new-write/", secure=True).status_code == 200


@override_settings(ROOT_URLCONF=__name__)
@pytest.mark.parametrize("ending", ["abort", "promotion"])
def test_writes_return_when_the_owner_ends_the_drain(
    ending: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standby_transport, "require_operator", lambda _: None)
    client = Client()
    if ending == "abort":
        call_command("standby_drain", "begin", operator=OPERATOR, reason=EXPLANATION)
    else:
        recovery_mode.enable(operator=OPERATOR, explanation=EXPLANATION, restored_at=timezone.now())
        monkeypatch.setattr(recovery_reconcile, "since", lambda *_: ())
        recovery_reconcile.reconcile(operator=OPERATOR, explanation="Confirm outside receipts")

    code = "deployment_read_only" if ending == "abort" else "deployment_recovery_mode"
    with _application():
        problem(client.get("/api/v1/new-write/", secure=True), 409, code)
    action = "abort" if ending == "abort" else "end"
    call_command("standby_drain", action, operator=OPERATOR, reason=f"Finish {ending}")
    assert standby_drain.current() is None
    with _application():
        assert client.get("/api/v1/new-write/", secure=True).status_code == 200


@override_settings(ROOT_URLCONF=__name__)
def test_deposed_source_stays_guarded_when_authority_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        recovery_authority,
        "_read",
        lambda _: recovery_authority.Authority(generation="incoming", deposed={"source"}),
    )
    monkeypatch.setattr(standby_transport, "require_operator", lambda _: None)
    try:
        recovery_authority.poll({"generation": "source"})
        before = _published_rows()
        with pytest.raises(CommandError, match="deposed source"):
            call_command("standby_drain", "abort", operator=OPERATOR, reason="Attempted abort")
        with _application():
            result = Client().get("/api/v1/new-write/", secure=True)
            problem(result, 409, "deployment_read_only")
        assert _published_rows() == before
    finally:
        DeploymentMode.objects.filter(pk=1).update(deposed_generation="")


@pytest.mark.skipif(
    not os.environ.get("IKI_TEST_STANDBY_CONTEXT"), reason="Needs the kind standby rehearsal"
)
@pytest.mark.parametrize("provider", ["aws", "gcp"])
@override_settings(ROOT_URLCONF=__name__)
def test_kind_driver_controls_the_owner_guard(
    provider: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fake provider drives the same owner commands against the kind publisher."""
    client = Client()
    stages = (
        Stage(
            "promotion-fence",
            (
                (provider, "begin"),
                (provider, "check-cutoff"),
            ),
        ),
        Stage("promotion-abort", ((provider, "abort"),), needs=("promotion-fence",)),
        Stage("promotion-end", ((provider, "end"),), needs=("promotion-abort",)),
    )

    def run(*args: str, timeout: float) -> CompletedProcess[str]:
        cloud, operation = args
        assert cloud == provider and timeout > 0
        if operation == "check-cutoff":
            assert standby_drain.current() == standby_drain.Refusal(EXPLANATION)
            with _application():
                problem(client.get("/api/v1/new-write/", secure=True), 409, "deployment_read_only")
        elif operation == "begin":
            owner_drain("begin", operator=OPERATOR, reason=EXPLANATION)
        elif operation == "abort":
            owner_drain("abort", operator=OPERATOR, reason=EXPLANATION)
            with _application():
                assert client.get("/api/v1/new-write/", secure=True).status_code == 200
        else:
            assert operation == "end"
            recovery_mode.enable(
                operator=OPERATOR, explanation=EXPLANATION, restored_at=timezone.now()
            )
            monkeypatch.setattr(recovery_reconcile, "since", lambda *_: ())
            recovery_reconcile.reconcile(operator=OPERATOR, explanation="Confirm outside receipts")
            with _application():
                problem(
                    client.get("/api/v1/new-write/", secure=True), 409, "deployment_recovery_mode"
                )
            owner_drain("end", operator=OPERATOR, reason=EXPLANATION)
        return CompletedProcess(args, 0, "", "")

    results = execute(
        stages, receipt=tmp_path / "promotion.json", run=run, account=lambda _: None, timeout=30
    )
    assert {stage.result for stage in results.values()} == {"passed"}
    assert standby_drain.current() is None
    with _application():
        assert client.get("/api/v1/new-write/", secure=True).status_code == 200


def test_the_app_can_only_analyze_writable_public_tables_owned_by_the_migrator() -> None:
    login = sql.Identifier(str(conninfo_to_dict(os.environ["IKI_APP_DATABASE_URL"])["user"]))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE TABLE public.import_probe (n integer)")
        cursor.execute("INSERT INTO public.import_probe SELECT generate_series(1, 57)")
        cursor.execute("CREATE VIEW public.import_view AS SELECT n FROM public.import_probe")
        cursor.execute("CREATE TEMP TABLE import_temp (n integer)")
        cursor.execute("CREATE SCHEMA import_elsewhere")
        cursor.execute("CREATE TABLE import_elsewhere.records (n integer)")
        cursor.execute("CREATE TABLE public.import_other_owner (n integer)")
        cursor.execute(sql.SQL("ALTER TABLE public.import_other_owner OWNER TO {}").format(login))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA import_elsewhere TO {}").format(login))
        cursor.execute(
            sql.SQL(
                "GRANT INSERT ON public.import_probe, public.import_view, import_temp, "
                "import_elsewhere.records TO {}"
            ).format(login)
        )
        cursor.execute(
            "SELECT proowner = current_user::regrole, prosecdef,"
            " has_function_privilege('public', oid, 'EXECUTE')"
            " FROM pg_proc WHERE oid = 'public.iki_analyze_import(regclass)'::regprocedure"
        )
        assert cursor.fetchone() == (True, True, False)
        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(login))
        cursor.execute("SELECT has_table_privilege('public.import_probe', 'MAINTAIN')")
        assert not cursor.fetchone()[0]
        cursor.execute("SELECT public.iki_analyze_import('public.import_probe')")
        cursor.execute("SELECT reltuples FROM pg_class WHERE oid = 'public.import_probe'::regclass")
        assert cursor.fetchone()[0] == 57
        for table in (
            "public.django_migrations",
            "public.import_view",
            "pg_temp.import_temp",
            "import_elsewhere.records",
            "public.import_other_owner",
        ):
            with pytest.raises(DatabaseError, match="writable import tables"), transaction.atomic():
                cursor.execute("SELECT public.iki_analyze_import(%s::regclass)", [table])
        transaction.set_rollback(True)


def test_import_statistics_observe_the_drain_and_both_write_fences() -> None:
    from iki_server.core import import_statistics

    with connection.cursor() as cursor:
        cursor.execute("SELECT 'public.iki_entity'::regclass::oid")
        oid = cursor.fetchone()[0]
    calls = []

    def watch(execute: Any, statement: str, params: Any, many: bool, context: Any) -> Any:
        if "iki_analyze_import" in str(statement):
            calls.append(params)
        return execute(statement, params, many, context)

    def refresh() -> None:
        with _application(), connection.execute_wrapper(watch):
            import_statistics._refresh([oid], [])

    with standby_drain.window(EXPLANATION):
        refresh()
    with override_settings(IKI_RECOVERY_MODE_REASON=EXPLANATION):
        refresh()
    read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    refresh()
    read_only.set_mode(enabled=False, operator=OPERATOR, explanation=EXPLANATION)
    with connection.cursor() as cursor:
        # A logical standby has a subscription even though PostgreSQL itself
        # accepts writes there. This fixture never connects to a publisher.
        cursor.execute(
            "CREATE SUBSCRIPTION import_replica CONNECTION 'dbname=unused' "
            "PUBLICATION unused WITH (connect=false, slot_name=NONE)"
        )
        try:
            refresh()
        finally:
            cursor.execute("DROP SUBSCRIPTION import_replica")
    assert not calls
    refresh()
    assert calls == [[oid]]
