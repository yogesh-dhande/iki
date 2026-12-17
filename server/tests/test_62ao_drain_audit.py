"""A standby drain protects its publication even when a request reaches the database."""

import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from subprocess import CompletedProcess
from uuid import uuid4

import pytest
from api_client import Api, problem
from browser import Browser, Response, complete_saml_setup, complete_setup, path_of, sign_in_at_idp
from deploy.dev.virtual_passkey import VirtualPasskey
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connection, connections, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.test import Client, override_settings
from django.urls import path
from django.utils import timezone
from fake_idp import FakeIdP
from fake_saml_idp import FakeSamlIdP
from org_world import build_world
from psycopg import sql
from standby_promotion_evidence import owner_drain
from standby_run import Stage, execute
from test_accounts import ADMIN
from test_bundle_exports import made
from test_oauth import form_post, signed_in_token
from test_passkeys import ORIGIN, PersonalBrowser, enroll
from test_passkeys import invitation as invitation
from test_saml import ADA, start_sign_in
from test_scim import Scim
from test_workers import queued, worker

from iki_server.accounts.session_policy import LAST_SEEN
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
from iki_server.runs.models import Worker, WorkerProof
from iki_server.scim import tokens as scim_tokens
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db(transaction=True)
PUBLICATION = "iki_test_standby_drain"
OPERATOR = "Recovery test"
EXPLANATION = "Verify the recovery cutoff"


@contextmanager
def _application() -> Iterator[None]:
    owner = connections[DEFAULT_DB_ALIAS]
    username = f"app_drain_{uuid4().hex}"
    role = sql.Identifier(username)
    password = token_urlsafe(32)
    with owner.cursor() as cursor:
        cursor.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(password))
        )
    try:
        db_roles.grant(username)
        runtime = owner.copy(alias=DEFAULT_DB_ALIAS)
        runtime.settings_dict.update(USER=username, PASSWORD=password)
        connections[DEFAULT_DB_ALIAS] = runtime
        try:
            yield
        finally:
            runtime.close()
            connections[DEFAULT_DB_ALIAS] = owner
    finally:
        with owner.cursor() as cursor:
            cursor.execute(sql.SQL("DROP OWNED BY {}").format(role))
            cursor.execute(sql.SQL("DROP ROLE {}").format(role))


@pytest.fixture(autouse=True)
def publication() -> Iterator[None]:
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


def _published_rows() -> dict[str, cutover_data.TableEvidence]:
    with cutover_data.read_snapshot(120):
        tables, binary_cast = _relations(DEFAULT_DB_ALIAS, PUBLICATION)
        assert {Worker._meta.db_table, WorkerProof._meta.db_table} <= tables.keys()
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
    client = Scim(scim_tokens.create(by=world.users["org_admin"]))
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
@pytest.mark.parametrize("kind", ["bundle", "inspection", "entity", "search", "revision-trail"])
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
                    "records": [{"record": str(record.pk), "revision": 1}],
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
    runner.running[task.pk] = claimed.lease_token
    read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    before = _published_rows()
    with _application(), pytest.raises(DatabaseError) as raised:
        runner.renew_leases()
    assert standby_drain.refusal(raised.value) == standby_drain.Refusal(EXPLANATION)
    assert _published_rows() == before


def test_a_new_publication_member_is_guarded_at_schema_commit() -> None:
    read_only.set_mode(enabled=True, operator=OPERATOR, explanation=EXPLANATION)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            standby_drain.lock_control()
            cursor.execute("CREATE TABLE release_records (id integer PRIMARY KEY)")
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
