import os
import socket
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest
import pytest_django
from browser_evidence import _browser_evidence as _browser_evidence
from browser_evidence import report_browser_evidence
from check_test_prerequisites import app_assets, populated
from entity_lock_guard import locks_entities_for_update
from machine_diagnostics import CPUTimes, cpu_times, describe
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from iki_server.observability.telemetry import configure_telemetry

if TYPE_CHECKING:
    from django.test import Client
    from fake_gcs import FakeGcs
    from fake_idp import FakeIdP
    from fake_saml_idp import FakeSamlIdP
    from playwright.sync_api import Browser, BrowserContext

    from iki_spec.model import EntityType

# Same major version as production; pinned by digest so tests are reproducible.
POSTGRES_IMAGE = (
    "postgres:18.6-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42"
)
if os.environ.get("IKI_SCALE_POSTGRES") == "17":
    POSTGRES_IMAGE = (
        "postgres:17.12-trixie"
        "@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9"
    )

#: The development and CI object store (ADR 0022), pinned like deploy/dev/manifests/seaweedfs.yaml.
SEAWEEDFS_IMAGE = (
    "chrislusf/seaweedfs:4.57"
    "@sha256:ac75168c58bd25cb9a01ae7e41647373c53a20894ed5696f3aa2d17f12a29e6f"
)
S3_ACCESS_KEY = "ikitestaccesskey0001"
#: Each worker's unversioned bucket. Servers under test set its CORS rule.
S3_BUCKET = f"iki-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
S3_SECRET_KEY = "ikitest-only-secret-key-not-used-anywhere"

SPAN_EXPORTER = InMemorySpanExporter()


#: What the web app's build manifest names, for tests that don't need the real app.
FAKE_WEB_APP_MANIFEST = {
    "src/main.tsx": {
        "file": "assets/main-test.js",
        "src": "src/main.tsx",
        "isEntry": True,
        "imports": ["_vendor-test.js"],
    },
    "src/search-entry.tsx": {
        "file": "assets/search-entry-test.js",
        "src": "src/search-entry.tsx",
        "isEntry": True,
        "imports": ["_vendor-test.js"],
    },
    "_vendor-test.js": {"file": "assets/vendor-test.js"},
}

#: The structure viewer's frame's build (iki_server.web.viewers), for tests that don't
#: need the real Mol*.
FAKE_VIEWER_FILES = {
    "viewers/manifest.json": b'{"src/structure-frame/main.ts": {"file": "assets/main-test.js"}}',
    "viewers/assets/main-test.js": b"// Mol*, standing in.\n",
}


@pytest.fixture(scope="session")
def browser_app_assets() -> None:
    root = Path(__file__).resolve().parents[2]
    app_assets(root / "server/src/iki_server/web/static")
    populated(root / "node_modules/axe-core/axe.min.js", "pnpm install --frozen-lockfile")


@pytest.fixture(autouse=True)
def _web_app_manifest(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages load a stand-in app, so the tests don't depend on a ``pnpm build``.

    Mark a test ``built_web_app`` to load the real one (browser tests).
    """
    if request.node.get_closest_marker("built_web_app"):
        return
    from iki_server.web import frontend, viewers

    monkeypatch.setattr(frontend, "manifest", lambda: FAKE_WEB_APP_MANIFEST)

    def viewer_file(name: str) -> bytes:
        if name not in FAKE_VIEWER_FILES:
            raise viewers.ViewersNotBuilt(f"{name} is missing. Build the web app: make web")
        return FAKE_VIEWER_FILES[name]

    monkeypatch.setattr(viewers, "_file", viewer_file)


@pytest.fixture(autouse=True)
def _watch_browser_click_stability(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if "browser" not in request.fixturenames or request.node.get_closest_marker("allows_drag"):
        yield
        return

    from click_stability import finish, install

    # Each test gets a collector, even when several tests share one browser process.
    browser: Browser = request.getfixturevalue("browser")
    new_context = browser.new_context
    records: list[dict[str, Any]] = []

    def watched_context(**options: Any) -> "BrowserContext":
        context = new_context(**options)
        install(context, records, monkeypatch)
        return context

    monkeypatch.setattr(browser, "new_context", watched_context)
    yield
    finish(request.config.rootpath, request.node.nodeid, browser.browser_type.name, records)


#: Firefox before 163 writes through a null pointer, crashing the page's content process, when
#: an element's reflected ARIA element property (`ariaLabelledByElements`, say) is read in one
#: JavaScript world after another has read it unchanged (Mozilla bug 2090055). Playwright's
#: locators and expectations read it in their own world; axe, run by `page.evaluate`, reads it
#: in the page's. So the page's world goes without it, as in a browser that doesn't reflect
#: them: axe then reads the attributes, which the app sets (it never sets these properties).
ONE_WORLD_READS_ARIA_ELEMENTS = """
for (const name of [
  "ariaLabelledByElements", "ariaDescribedByElements", "ariaOwnsElements",
  "ariaControlsElements", "ariaFlowToElements", "ariaDetailsElements",
  "ariaErrorMessageElements",
]) {
  delete Element.prototype[name];
}
"""


@pytest.fixture(autouse=True)
def _firefox_reads_aria_elements_in_one_world(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if "browser" not in request.fixturenames:
        return
    browser: Browser = request.getfixturevalue("browser")
    if browser.browser_type.name != "firefox":
        return
    new_context = browser.new_context

    def one_world(**options: Any) -> "BrowserContext":
        context = new_context(**options)
        context.add_init_script(ONE_WORLD_READS_ARIA_ELEMENTS)
        return context

    monkeypatch.setattr(browser, "new_context", one_world)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--performance", action="store_true", help="Run the shared large performance checks."
    )
    parser.addoption(
        "--scale",
        action="store_true",
        help="Run the load tests (marked scale), such as importing 10M entities: "
        "`make check-scale`.",
    )
    parser.addoption(
        "--slurm",
        action="store_true",
        help="Run the tests against a Slurm cluster in a container (marked slurm_e2e): "
        "`make check-slurm`, which builds it.",
    )
    parser.addoption(
        "--verapdf",
        action="store_true",
        help="Validate inspection copies with veraPDF (marked verapdf): `make check-pdfa`. "
        "scripts/ci/install-tools.sh verapdf installs it.",
    )


#: The machine's CPU time as a timing test's body began.
CPU_AT_CALL = pytest.StashKey[CPUTimes | None]()


def remember_cpu(item: pytest.Item) -> None:
    if item.get_closest_marker("timing"):
        item.stash[CPU_AT_CALL] = cpu_times()


def report_machine(item: pytest.Item, report: pytest.TestReport) -> None:
    """A timing test that failed says what the machine was: its processor, cores, load
    and the CPU time the hypervisor took while the test ran, so a slow runner can be
    told from a regression (ADR 0379)."""
    if report.when == "call" and report.failed and item.get_closest_marker("timing"):
        report.sections.append(("Machine", describe(item.stash.get(CPU_AT_CALL, None))))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Any:
    remember_cpu(item)
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    """Keeps each phase's report on the test (``rep_setup``, ``rep_call``), so a fixture's
    teardown can say more when the test failed. The outer wrapper sees the gate's final
    outcome, including an unexpected skip that now counts as a failure."""
    report = yield
    setattr(item, f"rep_{report.when}", report)
    report_browser_evidence(item, report)
    report_machine(item, report)
    return report


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.getoption("--performance"):
        deselected = [item for item in items if item.get_closest_marker("performance")]
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if not item.get_closest_marker("performance")]
    opted = {
        "scale": (
            config.getoption("--scale"),
            "a load test: run it with --scale (make check-scale)",
        ),
        "slurm_e2e": (
            config.getoption("--slurm"),
            "needs the Slurm cluster in a container: run it with --slurm (make check-slurm)",
        ),
        "verapdf": (
            config.getoption("--verapdf"),
            "validates PDF/A with veraPDF: run it with --verapdf (make check-pdfa)",
        ),
    }
    for marker, (run, reason) in opted.items():
        if run:
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)


#: The servers the controller started for its workers, stopped when the run ends.
_SHARED = ExitStack()


def _runs_workers(config: pytest.Config) -> bool:
    """Whether this is pytest-xdist's controller, about to start workers (``-n``)."""
    return (
        "PYTEST_XDIST_WORKER" not in os.environ
        and bool(getattr(config.option, "numprocesses", None))
        and getattr(config.option, "dist", "no") != "no"
    )


def pytest_configure(config: pytest.Config) -> None:
    from django.conf import settings

    configure_telemetry(
        service_version=settings.IKI_VERSION,
        environment=settings.IKI_ENVIRONMENT,
        span_processor=SimpleSpanProcessor(SPAN_EXPORTER),
    )
    from django.db.models.signals import post_migrate

    post_migrate.connect(_seed_after_flush, dispatch_uid="iki-tests-seed-after-flush")
    if _runs_workers(config):
        # Workers share one Postgres and one object store, each test database and key
        # prefix its own, rather than start a server each. They inherit these.
        if "IKI_TEST_DATABASE_URL" not in os.environ:
            os.environ["IKI_TEST_DATABASE_URL"] = _SHARED.enter_context(_postgres_server(config))
        if "IKI_TEST_S3_URL" not in os.environ:
            os.environ["IKI_TEST_S3_URL"] = _SHARED.enter_context(_seaweedfs_server())


#: Data migrations that make rows every deployment has: the first-party OAuth client.
SEEDING_MIGRATIONS = ("iki_server.oauth.migrations.0002_iki_cli",)


def _seed_after_flush(sender: Any, app_config: Any, **kwargs: Any) -> None:
    """Recreates the rows data migrations made, once a transactional test's flush has
    emptied every table: flush sends post_migrate after it. Run one at a time,
    pytest-django puts those tests last. In parallel, a file's tests run together, so
    other files' tests follow them on the same worker. The plugins' baseline, which a
    sync keeps, is kept again too: a plugin's preflight compares against it (ADR 0181),
    and so is what each type was last checked by, so a deploy's recheck finds nothing new.

    So is the usage journal's one row, which holds this deployment's ID (ADR 0380): without
    it, reading the ID refuses, as it does in a deployment that hasn't migrated."""
    if app_config.label == "iki_plugins":
        from iki_server.entities import breaches
        from iki_server.plugins import baseline

        baseline.keep()
        # What each type's rules and computed values were last checked by, as the sync at
        # the start wrote it: with no records yet, it checks nothing and records no event.
        breaches.recheck()
        return
    if app_config.label == "iki_core":
        from iki_server.core.models import UsageJournal

        UsageJournal.objects.using(kwargs["using"]).get_or_create(pk=1)
        return
    if app_config.label != "iki_oauth":
        return
    import importlib

    from django.apps import apps

    for name in SEEDING_MIGRATIONS:
        importlib.import_module(name).create(apps, None)


def pytest_unconfigure(config: pytest.Config) -> None:
    _SHARED.close()


#: Postgres's settings for the tests' own server. Sized as a deployment's database is, not
#: Postgres's defaults: the load tests write gigabytes (make check-scale). Each parallel
#: worker has a database of its own, and its servers and runners connect to it too.
POSTGRES_SETTINGS = (
    "-c shared_buffers=512MB -c max_wal_size=4GB -c work_mem=64MB -c max_connections=500"
)


@contextmanager
def _test_service(
    url_variable: str, image: str, container: AbstractContextManager[str]
) -> Iterator[str]:
    if url := os.environ.get(url_variable):
        yield url
        return
    with ExitStack() as stack:
        try:
            url = stack.enter_context(container)
        except Exception as exc:
            exc.add_note(
                f"Start Docker and check the pinned image with `docker pull {image}`, "
                f"or set {url_variable} to a running test service."
            )
            raise
        yield url


def _postgres_server(config: pytest.Config) -> AbstractContextManager[str]:
    # Dropping a scratch database forces a checkpoint across the whole server.
    # Keep durable writes for measured runs and the two-server recovery exercise.
    settings = POSTGRES_SETTINGS
    if not (
        config.getoption("--scale")
        or config.getoption("--performance")
        or os.environ.get("IKI_TEST_RECOVERY_DATABASE_URL")
    ):
        settings += " -c fsync=off -c full_page_writes=off"
    return _test_service("IKI_TEST_DATABASE_URL", POSTGRES_IMAGE, _postgres_container(settings))


@contextmanager
def _postgres_container(settings: str) -> Iterator[str]:
    """A throwaway Postgres container, removed afterwards."""
    from host_containers import HostContainer, free_ports
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    (port,) = free_ports(1)
    # The server that initialises the database listens on its socket only: the one on the
    # port is the one the tests use.
    ready = LogMessageWaitStrategy(
        rf'(?s)listening on IPv4 address "127\.0\.0\.1", port {port}\b'
        ".*database system is ready to accept connections"
    )
    container = HostContainer(
        POSTGRES_IMAGE,
        command=f"-c listen_addresses=127.0.0.1 -c port={port} {settings}",
        env={"POSTGRES_USER": "iki", "POSTGRES_PASSWORD": "iki", "POSTGRES_DB": "iki"},
        _wait_strategy=ready.with_startup_timeout(120),
        # Parallel queries share memory through /dev/shm, which Docker gives 64MB by default:
        # too little for a search over millions of rows. A deployment's database has more.
        shm_size="1g",
    )
    with container:
        yield f"postgresql://iki:iki@127.0.0.1:{port}/iki"


@pytest.fixture(scope="session")
def _postgres_url(pytestconfig: pytest.Config) -> Iterator[str]:
    """A Postgres server for the test run.

    CI provides one through ``IKI_TEST_DATABASE_URL``, and so does the controller of a
    parallel run (``-n``) for its workers. Otherwise a throwaway container is started
    with Docker and removed at the end of the session.
    """
    with _postgres_server(pytestconfig) as url:
        yield url


@pytest.fixture(scope="session")
def django_db_modify_db_settings(_postgres_url: str, request: pytest.FixtureRequest) -> None:
    from django.conf import settings

    parts = urlsplit(_postgres_url)
    # Update in place: Django's connection handler holds this same dict.
    settings.DATABASES["default"].update(
        HOST=parts.hostname,
        PORT=parts.port,
        USER=parts.username,
        PASSWORD=parts.password,
        NAME=parts.path.lstrip("/"),
    )
    # Then each parallel worker's test database is named after it (test_iki_gw0, ...),
    # as pytest-django's own fixture, which this replaces, would.
    request.getfixturevalue("django_db_modify_db_settings_parallel_suffix")


@pytest.fixture(scope="module")
def release_migration_memory() -> Iterator[None]:
    """Return freed migration states to the OS after a module that reverses the graph."""
    yield
    import ctypes

    # Django builds all the historical states before it starts reversing.
    # Some allocators keep that space in the worker for the rest of the suite.
    trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
    if trim is not None:
        trim(ctypes.c_size_t(0))


def allow_test_flush() -> None:
    """Lets pytest-django empty the audit table between transactional tests.

    The audit log refuses TRUNCATE from everyone; only the throwaway test
    database turns that one trigger off. ``test_audit`` checks it in place.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE iki_audit_event DISABLE TRIGGER iki_audit_event_no_truncate")
        cursor.execute("ALTER TABLE iki_audit_agent DISABLE TRIGGER iki_audit_agent_no_truncate")
        # Revisions and plugin history refuse TRUNCATE the same way.
        cursor.execute(
            "SELECT tgrelid::regclass::text FROM pg_trigger"
            " WHERE tgname = 'iki_history_no_truncate'"
        )
        for (table,) in cursor.fetchall():
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER iki_history_no_truncate")


@pytest.fixture(scope="session")
def migrated_guards() -> set[tuple[str, int, str]]:
    """Enabled guards as migrated, before allow_test_flush disables truncate triggers."""
    return set()


@pytest.fixture(scope="session")
def django_db_setup(
    django_db_setup: None,
    django_db_blocker: pytest_django.DjangoDbBlocker,
    migrated_guards: set[tuple[str, int, str]],
) -> Iterator[None]:
    """Ends stray connections before pytest-django drops the test database.

    Async tests run database checks in asgiref's worker thread. The test
    client keeps those connections open, which would block ``DROP DATABASE``.
    """
    with django_db_blocker.unblock():
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.relname, t.tgtype, p.proname
                FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_proc p ON p.oid = t.tgfoid
                WHERE c.relnamespace = current_schema()::regnamespace
                  AND p.pronamespace = c.relnamespace
                  AND t.tgenabled IN ('O', 'A') AND NOT t.tgisinternal
                  AND t.tgqual IS NULL AND t.tgattr = ''::int2vector
                """
            )
            migrated_guards.update(cursor.fetchall())
        allow_test_flush()
        from iki_server.plugins import sync

        sync.sync()  # HRID sequences and word indexes for the fixture plugins
    yield
    from django.db import connection

    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )


@pytest.fixture(scope="module", autouse=True)
def _vacuums_after_bulk_rows(request: pytest.FixtureRequest) -> Iterator[None]:
    """Vacuums the database after a module whose tests load rows in bulk (``bulk_rows``).

    Rolled back, those rows aren't gone: each stays in its table and indexes as a dead row
    until vacuumed, and the row counts its ANALYZE wrote aren't rolled back at all. Until
    autovacuum gets to them, the worker's next tests read through them: a search across
    every type (ADR 0176) then ran out of its time and found nothing. Vacuumed here, after
    the module's last test has rolled back, the next module starts on what it would alone.
    """
    if request.node.get_closest_marker("bulk_rows") is None:
        yield
        return
    blocker: pytest_django.DjangoDbBlocker = request.getfixturevalue("django_db_blocker")
    request.getfixturevalue("django_db_setup")
    yield
    from django.db import connection

    with blocker.unblock(), connection.cursor() as cursor:
        cursor.execute("VACUUM (ANALYZE)")


@pytest.fixture(scope="session", autouse=True)
def _empties_past_late_requests() -> Iterator[None]:
    """Empties the database after a transactional test once the real servers and runners
    it started have finished what they were doing (`real_server.quiet`): a page closed, or
    a worker killed, leaves its last requests running on the server, and one still in a
    transaction when the TRUNCATE starts deadlocks with it.

    A runner polls by itself, so a request can still start between the two. Postgres then
    ends one side of the deadlock: if it's the flush, it waits for quiet again and goes
    again, which is safe, since what was rolled back made no change. Without it, the next
    test starts on this one's rows."""
    from django.db import OperationalError
    from django.test.testcases import TransactionTestCase
    from real_server import quiet

    flush = vars(TransactionTestCase)["_fixture_teardown"]

    def after_quiet(self: TransactionTestCase) -> None:
        for attempt in range(1, 6):
            quiet()
            try:
                flush(self)
            except Exception as error:
                cause = error.__cause__ or error
                deadlocked = isinstance(cause, OperationalError) and "deadlock" in str(cause)
                if not deadlocked or attempt == 5:
                    raise
            else:
                return

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TransactionTestCase, "_fixture_teardown", after_quiet)
        yield


def synced_objects() -> dict[str, list[str]]:
    """What ``sync_plugins`` made beyond migrations that a migration can take away: rules'
    triggers (ADR 0127), unique fields' among them (ADR 0082), vendor barcodes' checks,
    locked records' guards (ADR 0125), references' edges' triggers (ADR 0123), requests'
    guards (ADR 0132), references' types' triggers (ADR 0136), analysts' views, and word
    indexes with the comment that marks them as its own."""
    from django.db import connection

    from iki_server.entities import constraints, requests, states, targets, unique
    from iki_server.graph import edges
    from iki_server.plugins import physical, sync

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname || ' ' || t.tgname FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE NOT t.tgisinternal AND t.tgname LIKE ANY(%s) "
            "ORDER BY 1",
            [
                [
                    p.replace("_", r"\_") + "%"
                    for p in (
                        constraints.TRIGGER_PREFIX,
                        constraints.UNIQUE_INSERT_PREFIX,
                        unique.BARCODE_TRIGGER_PREFIX,
                        states.TRIGGER_PREFIX,
                        edges.TRIGGER_PREFIX,
                        requests.TRIGGER_PREFIX,
                        targets.TRIGGER_PREFIX,
                    )
                ]
            ],
        )
        triggers = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT viewname FROM pg_views WHERE schemaname = %s ORDER BY 1", [sync.VIEWS_SCHEMA]
        )
        views = [row[0] for row in cursor.fetchall()]
        # An index rebuilt without its comment is one a deploy would adopt, not one it made.
        cursor.execute(
            "SELECT idx.relname || ' ' || coalesce(obj_description(idx.oid, 'pg_class'), '-') "
            "FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid "
            "JOIN pg_namespace ns ON ns.oid = idx.relnamespace "
            "WHERE ns.nspname = %s AND (strpos(idx.relname, '_fts_') > 0 "
            "OR obj_description(idx.oid, 'pg_class') IN (%s, %s)) ORDER BY 1",
            [physical.SCHEMA, physical.OWNER, physical.SIDE_OWNER],
        )
        word_indexes = [row[0] for row in cursor.fetchall()]
    return {"triggers": triggers, "views": views, "word_indexes": word_indexes}


def _procedures_installed() -> bool:
    from iki_server.reviews.models import Procedure

    return Procedure.objects.exists()


@pytest.fixture(autouse=True)
def _keeps_what_sync_made(
    request: pytest.FixtureRequest, django_db_blocker: pytest_django.DjangoDbBlocker
) -> Iterator[None]:
    """A test that commits leaves the triggers and views ``sync_plugins`` made as it found
    them. Its flush empties tables but makes nothing again, so a test that migrates back and
    forth without syncing would leave every later test on the worker without them: unique
    fields unguarded and lookups by them finding nothing. Other tests' changes roll back."""
    marker = request.node.get_closest_marker("django_db")
    commits = (marker is not None and marker.kwargs.get("transaction", False)) or bool(
        {"transactional_db", "live_server"} & set(request.fixturenames)
    )
    if marker is not None or {"db", "transactional_db", "live_server"} & set(request.fixturenames):
        # A transactional test's flush empties the installed review procedures, which only
        # a deploy installs (ADR 0302): put them back for the tests after it.
        request.getfixturevalue("django_db_setup")
        with django_db_blocker.unblock():
            from iki_server.reviews import sync as reviews

            if not _procedures_installed():
                reviews.install_procedures()
    if not commits:
        yield
        return
    request.getfixturevalue("django_db_setup")  # the test database, synced
    with django_db_blocker.unblock():
        before = synced_objects()
    yield
    with django_db_blocker.unblock():
        after = synced_objects()
    lost = {k: sorted(set(before[k]) - set(after[k])) for k in before}
    added = {k: sorted(set(after[k]) - set(before[k])) for k in before}
    assert before == after, (
        f"The test left the database without what sync_plugins made ({lost}) or with more "
        f"({added}). Run iki_server.plugins.sync.sync() after migrating, as the deploy does."
    )


@pytest.fixture
def redeclare(monkeypatch: pytest.MonkeyPatch) -> "Callable[[str, EntityType], None]":
    """Declare an installed type differently for one test: its declaration, and the
    effective declarations (ADR 0282) of it and its subtypes, which the build would have
    written into the manifests, resolved again from the declarations as they now are."""
    from iki_server.entities import registry
    from iki_spec import effective

    def redeclare(name: str, declared: "EntityType") -> None:
        monkeypatch.setitem(registry.types(), name, declared)
        resolved = effective.resolve(registry.types())

        def effective_of(qualified: str) -> effective.Effective:
            if qualified not in resolved:
                raise KeyError(qualified)
            return resolved[qualified]

        monkeypatch.setattr(registry, "effective", effective_of)

    return redeclare


@pytest.fixture(scope="session")
def session_span_exporter() -> InMemorySpanExporter:
    """Expose the exporter configured by pytest without clearing its contents."""
    return SPAN_EXPORTER


@pytest.fixture(autouse=True)
def spans() -> Iterator[InMemorySpanExporter]:
    """Each test owns its traces, including tests that never read them."""
    SPAN_EXPORTER.clear()
    yield SPAN_EXPORTER
    SPAN_EXPORTER.clear()


@pytest.fixture
def fake_idp(settings: Any) -> Iterator["FakeIdP"]:
    """A running fake OpenID Connect provider, reachable over plain HTTP.

    Iki only accepts http:// providers when IKI_HTTPS is off, so this
    fixture turns that check off (requests still use the https scheme).
    """
    from fake_idp import FakeIdP, serve

    from iki_server.web import csp

    settings.HTTPS = False
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    idp = FakeIdP(port=port)
    server, thread = serve(idp)
    csp.clear_cache()
    yield idp
    server.shutdown()
    server.server_close()
    thread.join()
    csp.clear_cache()


@pytest.fixture
def saml_idp(settings: Any) -> Iterator["FakeSamlIdP"]:
    """A running fake SAML identity provider serving its metadata over plain HTTP."""
    from fake_saml_idp import FakeSamlIdP, serve

    from iki_server.web import csp

    settings.HTTPS = False
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    idp = FakeSamlIdP(port=port)
    server, thread = serve(idp)
    csp.clear_cache()
    yield idp
    server.shutdown()
    server.server_close()
    thread.join()
    csp.clear_cache()


@pytest.fixture(scope="session")
def _s3_endpoint() -> Iterator[str]:
    """An S3-compatible store for the test run: a throwaway SeaweedFS, started on first use.

    ``IKI_TEST_S3_URL`` names one instead, which must accept the test keys above. The
    controller of a parallel run (``-n``) starts one for its workers.
    """
    with _seaweedfs_server() as url:
        yield url


@pytest.fixture(scope="session")
def _s3_bucket(_s3_endpoint: str) -> str:
    """The worker's bucket in the test store (S3_BUCKET), made if it isn't there."""
    import boto3

    s3 = boto3.client(
        "s3",
        endpoint_url=_s3_endpoint,
        region_name="us-east-1",
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
    )
    with suppress(s3.exceptions.BucketAlreadyOwnedByYou, s3.exceptions.BucketAlreadyExists):
        s3.create_bucket(Bucket=S3_BUCKET)
    return S3_BUCKET


def _seaweedfs_server() -> AbstractContextManager[str]:
    return _test_service("IKI_TEST_S3_URL", SEAWEEDFS_IMAGE, _seaweedfs_container())


@contextmanager
def _seaweedfs_container() -> Iterator[str]:
    """A throwaway SeaweedFS container, removed afterwards."""
    import time
    import urllib.request

    from host_containers import HostContainer, free_ports

    # Each of its servers on a port of its own, and the ones the tests don't use off.
    servers = ("master", "volume", "filer", "s3", "admin")
    picked = iter(free_ports(len(servers) * 2))
    ports = {name: (next(picked), next(picked)) for name in servers}
    command = [
        "mini", "-dir=/data", "-ip=127.0.0.1", "-ip.bind=127.0.0.1", "-bucket=iki",
        "-admin.ui=false", "-master.telemetry=false", "-webdav=false", "-mq.broker=false",
        "-vector=false", "-s3.port.iceberg=0", "-s3.port.lance=0", "-admin.port.legacy=0",
        "-debug.port=0", "-s3.debug.port=0",
        *(f"-{name}.port={http}" for name, (http, _) in ports.items()),
        *(f"-{name}.port.grpc={grpc}" for name, (_, grpc) in ports.items()),
    ]  # fmt: skip
    container = (
        HostContainer(SEAWEEDFS_IMAGE)
        .with_command(command)
        .with_env("AWS_ACCESS_KEY_ID", S3_ACCESS_KEY)
        .with_env("AWS_SECRET_ACCESS_KEY", S3_SECRET_KEY)
    )
    with container:
        url = f"http://127.0.0.1:{ports['s3'][0]}"
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(f"{url}/healthz", timeout=2):  # noqa: S310 - our own
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        # The store makes the bucket a moment after it starts answering.
        import boto3

        s3 = boto3.client(
            "s3",
            endpoint_url=url,
            region_name="us-east-1",
            aws_access_key_id=S3_ACCESS_KEY,
            aws_secret_access_key=S3_SECRET_KEY,
        )
        while True:
            try:
                s3.head_bucket(Bucket="iki")
                break
            except s3.exceptions.ClientError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        yield url


@pytest.fixture
def s3(
    _s3_endpoint: str, _s3_bucket: str, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    """File storage, configured: Iki's settings point at the test store, under a prefix of
    the test's own. Yields a client for looking at what's stored."""
    import uuid

    from iki_server.files import storage

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", S3_ACCESS_KEY)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", S3_SECRET_KEY)
    settings.IKI_FILES_BUCKET = _s3_bucket
    settings.IKI_FILES_PREFIX = f"test-{uuid.uuid4().hex}"
    settings.IKI_FILES_ENDPOINT_URL = _s3_endpoint
    settings.IKI_FILES_PUBLIC_ENDPOINT_URL = _s3_endpoint
    storage.reset()
    yield storage.client()
    storage.reset()


def _delete_test_bucket(s3: Any, name: str) -> None:
    # An interrupted test can leave parts, old versions and delete markers behind.
    # The test may also have deleted the bucket itself.
    with suppress(s3.exceptions.NoSuchBucket):
        for page in s3.get_paginator("list_multipart_uploads").paginate(Bucket=name):
            for upload in page.get("Uploads", []):
                s3.abort_multipart_upload(
                    Bucket=name, Key=upload["Key"], UploadId=upload["UploadId"]
                )
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=name):
            for entry in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
                s3.delete_object(Bucket=name, Key=entry["Key"], VersionId=entry["VersionId"])
        s3.delete_bucket(Bucket=name)


@pytest.fixture
def new_s3_bucket(s3: Any, request: pytest.FixtureRequest) -> Callable[[], str]:
    """A bucket per call. Deleting it releases its SeaweedFS volume for the next test."""
    import uuid

    def create() -> str:
        name = f"iki-test-{uuid.uuid4().hex}"
        s3.create_bucket(Bucket=name)
        # Keep the original name even if the test changes settings. Pytest reports
        # each teardown error separately from a failure in the test itself.
        request.addfinalizer(lambda: _delete_test_bucket(s3, name))
        return name

    return create


@pytest.fixture
def versioned_s3(s3: Any, settings: Any, new_s3_bucket: Callable[[], str]) -> Any:
    """A fresh bucket for tests that need versions or change bucket settings.
    Suspending versioning can't return a bucket to its original unversioned state."""
    name = new_s3_bucket()
    s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    settings.IKI_FILES_BUCKET = name
    return s3


@pytest.fixture(scope="session")
def _fake_gcs() -> Iterator["FakeGcs"]:
    """Google Cloud Storage, faked in this process (fake_gcs), for the test run."""
    from fake_gcs import FakeGcs

    fake = FakeGcs().start()
    yield fake
    fake.stop()


@pytest.fixture
def gcs(
    _fake_gcs: "FakeGcs", settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator["FakeGcs"]:
    """File storage on Cloud Storage (IKI_FILES_BACKEND=gcs), in the fake, under a prefix of
    the test's own. The server's credentials are as on GKE: a service account's token,
    with no key, so URLs are signed by the fake's IAM. Yields the fake."""
    import uuid

    from fake_gcs import EMAIL
    from google.auth import credentials

    from iki_server.files import gcs as backend
    from iki_server.files import storage

    class Workload(credentials.Credentials):
        """Like Workload Identity's: its account's email is known once it has a token."""

        def __init__(self) -> None:
            super().__init__()  # type: ignore[no-untyped-call]
            self.service_account_email = "default"

        def refresh(self, request: Any) -> None:
            self.token = _fake_gcs.token
            self.service_account_email = EMAIL

    settings.IKI_FILES_BACKEND = "gcs"
    settings.IKI_FILES_BUCKET = f"iki-gcs-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
    settings.IKI_FILES_PREFIX = f"test-{uuid.uuid4().hex}"
    settings.IKI_FILES_ENDPOINT_URL = _fake_gcs.url
    settings.IKI_FILES_PUBLIC_ENDPOINT_URL = _fake_gcs.url
    settings.IKI_FILES_WORKER_ENDPOINT_URL = ""
    _fake_gcs.bucket(settings.IKI_FILES_BUCKET)
    monkeypatch.setattr(backend, "find_credentials", Workload)
    monkeypatch.setattr(backend, "IAM_CREDENTIALS", _fake_gcs.url)
    storage.reset()
    yield _fake_gcs
    storage.reset()


@pytest.fixture
def client() -> "Client":
    """A test client that behaves like a browser: https, and CSRF checks enforced."""
    from browser import Browser

    return Browser()


@pytest.fixture(autouse=True)
def _one_rate_limit_window(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep each test's rate-limited requests in a single one-minute window.

    Limits count in fixed windows. A test that makes `limit` requests and
    expects the next one refused would otherwise pass or fail depending on
    whether a minute boundary fell between them. Tests of the windows
    themselves opt out with `@pytest.mark.real_rate_limit_clock`.
    """
    if request.node.get_closest_marker("real_rate_limit_clock"):
        return
    from django.utils import timezone

    from iki_server.web import ratelimit

    pinned = timezone.now().replace(second=30, microsecond=0)

    class _Clock:
        @staticmethod
        def now() -> datetime:
            return pinned

    monkeypatch.setattr(ratelimit, "timezone", _Clock)


@pytest.fixture(autouse=True)
def _close_worker_thread_connections() -> Iterator[None]:
    """Closes database connections that requests opened outside the main thread.

    Django's test clients don't close connections when a request finishes
    (that would close the test's own). Async requests run database code in
    asgiref's worker threads, so their connections would stay open, outside
    the test transaction, until garbage collection.
    """
    import threading

    from django.db.backends.signals import connection_created

    opened: list[Any] = []

    def record(sender: object, connection: Any, **kwargs: object) -> None:
        if threading.current_thread() is not threading.main_thread():
            opened.append(connection)

    connection_created.connect(record, weak=False)
    yield
    connection_created.disconnect(record)
    for wrapper in opened:
        wrapper.inc_thread_sharing()
        try:
            wrapper.close()
        finally:
            wrapper.dec_thread_sharing()


@pytest.fixture(autouse=True)
def _entity_locks_take_no_key() -> Iterator[None]:
    """Refuses a statement locking entity rows ``FOR UPDATE``, on every connection a test
    uses, its threads' too (ADR 0334): it would wait for, and deadlock with, a transaction
    whose new records refer to them. Each such statement fails the test, though the code
    running it catches the error."""
    from django.db import connections
    from django.db.backends.signals import connection_created

    found: list[str] = []

    def guard(execute: Any, sql: Any, params: Any, many: bool, context: Any) -> Any:
        if isinstance(sql, str) and locks_entities_for_update(sql):
            found.append(sql)
            raise AssertionError(
                f"Lock entities with select_for_update(no_key=True) (ADR 0334): {sql[:300]}"
            )
        return execute(sql, params, many, context)

    guard.entity_lock_guard = True  # type: ignore[attr-defined]

    def watch(sender: object, connection: Any, **kwargs: object) -> None:
        # A thread's connection a past test watched keeps that test's guard: this one's.
        connection.execute_wrappers[:] = [
            w for w in connection.execute_wrappers if not hasattr(w, "entity_lock_guard")
        ] + [guard]

    watched = list(connections.all(initialized_only=True))
    for wrapper in watched:
        watch(None, wrapper)
    connection_created.connect(watch, weak=False)
    yield
    connection_created.disconnect(watch)
    for wrapper in {*watched, *connections.all(initialized_only=True)}:
        if guard in wrapper.execute_wrappers:
            wrapper.execute_wrappers.remove(guard)
    assert not found, f"Entities locked FOR UPDATE (ADR 0334): {found}"
