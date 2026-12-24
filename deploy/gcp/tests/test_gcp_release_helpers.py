"""The live release exercise's pieces (gcp_release_exercise.py), checked offline: they need
no project, so they run everywhere, CI included, while the exercise itself runs only in
the live recovery test."""

import datetime
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import gcp_release_exercise as release
import pytest
import yaml

ATTEMPT = "6f1d2c3b-4a5e-4f60-8a71-9b8c7d6e5f40"
CERTIFICATE = "0b9a8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d"


#: Stands in for iki-server: prints its environment, then its arguments, one a line.
SHOW = "sh -c 'env; echo ARGS; for a; do echo $a; done' iki-server"


def audit(event: str, audit_id: str, **extra: object) -> str:
    return json.dumps({"logger": "iki.audit", "event": event, "audit_id": audit_id, **extra})


def test_a_report_is_the_first_json_line_with_its_key_among_log_lines() -> None:
    output = "\n".join(
        [
            "Migrating...",
            '{"logger": "iki.audit", "event": "file.added"}',
            "{not json",
            '{"seeded": ["STK-1", "STK-2"]}',
            '{"seeded": ["later"]}',
        ]
    )
    assert release.json_report(output, "seeded") == {"seeded": ["STK-1", "STK-2"]}
    with pytest.raises(AssertionError, match='no report with "wrong"'):
        release.json_report(output, "wrong")


def test_times_go_to_cloud_sql_in_utc_with_z_and_milliseconds() -> None:
    assert release.rfc3339_z("2026-12-07T01:41:00.123456-08:00") == "2026-12-07T09:41:00.123Z"
    assert (
        release.rfc3339_z(datetime.datetime(2026, 12, 7, 9, 41, tzinfo=datetime.UTC))
        == "2026-12-07T09:41:00.000Z"
    )
    with pytest.raises(AssertionError, match="no offset"):
        release.rfc3339_z("2026-12-07T09:41:00")


def test_the_point_is_after_the_marker_even_if_the_databases_clock_is_ahead() -> None:
    prepared = "some log line\n" + ATTEMPT + " 2026-12-07T09:41:30.250000+00:00\n"
    behind = datetime.datetime(2026, 12, 7, 9, 41, 29, tzinfo=datetime.UTC)
    assert release.point_after(prepared, behind) == (ATTEMPT, "2026-12-07T09:41:31.250Z")
    ahead = datetime.datetime(2026, 12, 7, 9, 45, tzinfo=datetime.UTC)
    assert release.point_after(prepared, ahead) == (ATTEMPT, "2026-12-07T09:45:00.000Z")
    with pytest.raises(AssertionError):
        release.point_after("CommandError: no image\n", ahead)


def test_cloud_sqls_recovery_time_is_compared_as_a_time_not_text() -> None:
    # As text, ".123Z" sorts after ".123456Z".
    assert release.recoverable("2026-12-07T09:41:00.123456Z", "2026-12-07T09:41:00.123Z")
    assert not release.recoverable("2026-12-07T09:40:59.999Z", "2026-12-07T09:41:00.000Z")


def test_the_fixture_plugins_are_the_versions_asked_for(tmp_path: Path) -> None:
    one = release.compound_stocks_plugin(tmp_path / "a")
    two = release.compound_stocks_plugin(tmp_path / "b", "1.1.0")
    assert one.name == two.name == "compound_stocks"
    assert yaml.safe_load((one / "plugin.yaml").read_text())["version"] == "1.0.0"
    assert yaml.safe_load((two / "plugin.yaml").read_text())["version"] == "1.1.0"
    assert (two / "migrations" / "0002_molar_concentration.py").exists()
    assert (two / "migrations" / "0003_fill_molar_concentration.py").exists()
    assert release.upgraded_plugins({"acme/live_check": tmp_path, release.PLUGIN: one}, two) == {
        "acme/live_check": tmp_path,
        release.PLUGIN: two,
    }
    with pytest.raises(AssertionError, match="doesn't hold"):
        release.upgraded_plugins({"acme/live_check": tmp_path}, two)


WEB: dict[str, Any] = {
    "spec": {
        "template": {
            "metadata": {"labels": {"app.kubernetes.io/component": "web"}},
            "spec": {
                "serviceAccountName": "iki",
                "initContainers": [{"name": "wait"}],
                "containers": [
                    {
                        "name": "web",
                        "image": "registry/iki-server@sha256:" + "a" * 64,
                        "env": [{"name": "IKI_DATABASE_URL"}],
                        "ports": [{"containerPort": 8000}],
                        "readinessProbe": {},
                        "livenessProbe": {},
                        "startupProbe": {},
                        "lifecycle": {},
                    },
                    {"name": "sidecar", "image": "other"},
                ],
            },
        }
    }
}


def test_the_operator_pod_is_the_web_pods_identity_and_environment_with_no_labels_it_serves() -> (
    None
):
    pod = release.ops_pod(WEB, "ops", "registry/iki-server@sha256:" + "b" * 64, hours=5)
    spec = pod["spec"]
    (container,) = spec["containers"]
    assert spec["serviceAccountName"] == "iki" and "initContainers" not in spec
    assert spec["restartPolicy"] == "Never"
    assert container["image"].endswith("b" * 64) and container["env"] == [
        {"name": "IKI_DATABASE_URL"}
    ]
    assert container["command"] == ["sleep"] and container["args"] == ["18000"]
    assert not {"ports", "readinessProbe", "livenessProbe", "startupProbe", "lifecycle"} & set(
        container
    )
    assert "app.kubernetes.io/component" not in pod["metadata"]["labels"]
    # The Deployment's own template is left as it was.
    assert len(WEB["spec"]["template"]["spec"]["containers"]) == 2


def test_a_clones_endpoint_is_its_private_services_name_and_address() -> None:
    described = {
        "name": "iki-test-point",
        "dnsNames": [
            {
                "connectionType": "PRIVATE_SERVICES_ACCESS",
                "dnsScope": "INSTANCE",
                "name": "abc.def.us-central1.sql-psa.goog.",
            },
            {
                "connectionType": "PRIVATE_SERVICES_ACCESS",
                "dnsScope": "CLUSTER",
                "name": "x.global.sql-psa.goog.",
            },
        ],
        "ipAddresses": [{"type": "PRIVATE", "ipAddress": "10.40.240.7"}],
    }
    assert release.clone_endpoint(described) == (
        "abc.def.us-central1.sql-psa.goog.",
        "10.40.240.7",
    )
    with pytest.raises(AssertionError, match="no single private name"):
        release.clone_endpoint({"name": "x", "ipAddresses": []})


def test_a_command_against_a_clone_names_it_reaches_its_address_and_checks_its_certificate() -> (
    None
):
    argv = release.against(
        "abc.us-central1.sql-psa.goog",
        "10.40.240.7",
        "/tmp/ca.pem",  # noqa: S108 - a path in the pod
        "check_restore",
        "--hashes",
        program=SHOW,
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "IKI_DATABASE_URL": "postgres://iki_app:Ik1-00ff@iki-test.internal-db:5432/iki",
        "IKI_DB_SSLMODE": "verify-full",
        "IKI_DB_SSLROOTCERT": "/etc/iki/db-ca/ca.crt",
    }
    shown = subprocess.run(  # noqa: S603 - the command under test
        argv, env=env, capture_output=True, text=True, check=True
    ).stdout
    found = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
    assert found["IKI_DATABASE_URL"] == (
        "postgres://iki_app:Ik1-00ff@abc.us-central1.sql-psa.goog:5432/iki"
    )
    assert found["PGHOSTADDR"] == "10.40.240.7"
    assert found["IKI_DB_SSLMODE"] == "verify-full"
    assert found["IKI_DB_SSLROOTCERT"] == "/tmp/ca.pem"  # noqa: S108
    assert found["IKI_DB_POOL"] == "false"
    lines = shown.splitlines()
    assert lines[lines.index("ARGS") + 1 :] == ["check_restore", "--hashes"]
    with pytest.raises(AssertionError, match="not a plain value"):
        release.against("x; rm -rf /", "10.0.0.1", "/ca")


def test_the_lab_step_reads_its_script_from_stdin_with_its_step_and_argument() -> None:
    argv = release.lab_command("snapshot", "2026-12-07T09:41:00+00:00")
    env = {"PATH": "/usr/bin:/bin"}
    script = argv[2].replace("exec iki-server shell", "exec env")
    shown = subprocess.run(  # noqa: S603 - the command under test
        [argv[0], argv[1], script, *argv[3:]], env=env, capture_output=True, text=True, check=True
    ).stdout
    assert "IKI_RELEASE_STEP=snapshot" in shown
    assert "IKI_RELEASE_ARG=2026-12-07T09:41:00+00:00" in shown
    assert "IKI_DB_POOL=false" in shown


def test_key_versions_are_each_keyed_secrets_latest_version() -> None:
    names = {
        s: f"projects/123/secrets/iki-test-{s}/versions/{n}"
        for n, s in enumerate(release.KEYED_SECRETS, start=1)
    }
    assert release.release_values(release.key_versions(names)) == {
        "migrate": {"recovery": {"keyVersions": names}}
    }
    with pytest.raises(AssertionError, match="encryption-keys has no enabled version"):
        release.key_versions({**names, "encryption-keys": ""})


def test_the_v2_build_pushes_the_upgraded_image_from_the_base_tagged_for_the_cost_report() -> None:
    config = yaml.safe_load(release.v2_cloudbuild("ikic-12071530"))
    assert config["tags"] == ["ikic-12071530"]
    (server,) = (s for s in config["steps"] if s["id"] == "server")
    assert "IKI_SERVER_IMAGE=${_SERVER_BASE}" in server["args"]
    assert server["args"][-1] == "build/gcp-live/server" and "--push" in server["args"]


def test_the_rollback_is_a_clone_named_in_restored_database_and_drops_the_replica() -> None:
    variables = {"name": "ikic-12071530"}
    restored = release.restored_variables(
        variables, "ikic-12071530-r1", "2026-12-07T09:41:00.5+00:00", "ikic-12071530"
    )
    assert restored["restored_database"] == {
        "instance": "ikic-12071530-r1",
        "point_in_time": "2026-12-07T09:41:00.500Z",
        "source_instance": "ikic-12071530",
    }
    assert "restored_database" not in variables


def test_the_audit_stream_keeps_only_audit_events() -> None:
    lines = release.audit_lines(
        [
            "Deployment audit record x.\n" + audit("deployment.migration_started", ATTEMPT),
            json.dumps({"logger": "django.request", "event": "GET"}) + "\n{broken",
            "  " + audit("file.added", "f1", target_id=CERTIFICATE) + "  ",
        ]
    )
    assert [json.loads(line)["event"] for line in lines] == [
        "deployment.migration_started",
        "file.added",
    ]


def test_the_failed_upgrades_events_are_found_in_the_stream() -> None:
    stream = [
        audit("deployment.migration_started", ATTEMPT),
        audit("deployment.migration_finished", "e2", data={"started": ATTEMPT}),
        audit("file.added", "e3", target_id=CERTIFICATE),
        audit("file.added", "e4", target_id="another"),
    ]
    assert release.failed_upgrade_events(stream, ATTEMPT, CERTIFICATE) == [ATTEMPT, "e2", "e3"]
    with pytest.raises(AssertionError, match="lacks its finish"):
        release.failed_upgrade_events([stream[0], stream[2]], ATTEMPT, CERTIFICATE)


def test_the_defect_is_every_seeded_stock_a_thousand_times_too_low() -> None:
    wrong = {
        "STK-1": {"expected_mmol_per_l": 10.0, "recorded_mmol_per_l": 0.01},
        "STK-2": {"expected_mmol_per_l": 1.0, "recorded_mmol_per_l": 0.001},
    }
    release.check_defect(["STK-1", "STK-2"], wrong)
    with pytest.raises(AssertionError, match="STK-3's molar concentration was not found wrong"):
        release.check_defect(["STK-1", "STK-3"], wrong)
    with pytest.raises(AssertionError, match="off by 10"):
        release.check_defect(
            ["STK-1"], {"STK-1": {"expected_mmol_per_l": 10.0, "recorded_mmol_per_l": 1.0}}
        )


def test_the_streams_point_includes_the_database_event_time() -> None:
    point = {"attempt": ATTEMPT, "attempted_at": "2026-12-07T09:41:00Z", "recovery": {"x": 1}}
    assert release.same_point(point, dict(point))
    assert not release.same_point(point, {**point, "attempted_at": "2026-12-07T09:41:00.001Z"})
    assert not release.same_point(point, {**point, "recovery": {"x": 2}})


def test_unknown_outcomes_are_the_ones_accepted() -> None:
    status = {
        "active": True,
        "items": [
            {"id": "a", "outcome": "unresolved"},
            {"id": "b", "outcome": "done"},
            {"id": "c", "outcome": "unresolved"},
        ],
    }
    assert release.unresolved(status) == ["a", "c"]
    assert release.unresolved({"active": False}) == []


def test_a_uris_host() -> None:
    assert release.host_of("postgres://iki_app:Ik1-00@a.b.sql-psa.goog:5432/iki") == (
        "a.b.sql-psa.goog"
    )
    with pytest.raises(AssertionError):
        release.host_of("mysql://x")


def test_what_is_outside_the_state_is_listed_until_adopted(tmp_path: Path) -> None:
    path = tmp_path / "outside-state.json"
    assert release.kept_outside_state(path, "iki-point") == ["iki-point"]
    assert release.kept_outside_state(path, "iki-r1", "iki-point") == ["iki-point", "iki-r1"]
    assert release.kept_outside_state(path, "iki", "iki-dr", adopted=["iki-r1"]) == [
        "iki-point",
        "iki",
        "iki-dr",
    ]
    assert json.loads(path.read_text()) == {"sql instances": ["iki-point", "iki", "iki-dr"]}


class FenceCluster:
    """Stands in for the cluster the fence runs against: records each kubectl call and
    answers `get jobs` with what a GCP deployment holds mid-run (the chart's backup-health
    CronJob runs every two minutes and keeps its last finished Job, and that Job's pod)."""

    JOBS: ClassVar[dict[str, Any]] = {
        "items": [
            {
                "metadata": {
                    "name": "iki-backup-health-29943774",
                    "ownerReferences": [{"kind": "CronJob", "name": "iki-backup-health"}],
                }
            },
            {
                "metadata": {
                    "name": "iki-verify-records-123",
                    "ownerReferences": [{"kind": "CronJob", "name": "iki-verify-records"}],
                }
            },
            {
                "metadata": {
                    "name": "iki-maintenance-29943760",
                    "ownerReferences": [{"kind": "CronJob", "name": "iki-maintenance"}],
                }
            },
            {"metadata": {"name": "iki-migrate"}},
            {
                "metadata": {
                    "name": "other-29943774",
                    "ownerReferences": [{"kind": "CronJob", "name": "someone-elses"}],
                }
            },
        ]
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def exists(self, *args: str) -> bool:
        return True

    def kubectl(self, *args: str, **kwargs: Any) -> str:
        self.calls.append((*args, kwargs.get("input", "")))
        return json.dumps(self.JOBS) if args[-3:] == ("jobs", "-o", "json") else ""

    def run(self, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")


def test_the_fence_deletes_the_cronjobs_finished_jobs_before_waiting_for_pods_to_go() -> None:
    """A finished Job keeps its pod, which carries the release's instance label: left until
    after the wait for the release's pods to be deleted, it holds that wait until it times
    out."""
    cluster = FenceCluster()
    release.fence_deployment(cluster)  # type: ignore[arg-type]
    calls = [" ".join(c) for c in cluster.calls]

    def at(prefix: str) -> int:
        (index,) = [i for i, c in enumerate(calls) if c.startswith(prefix)]
        return index

    held = [
        i
        for i, c in enumerate(calls)
        if c.startswith(
            "-n iki apply --server-side --field-manager=iki-fence --force-conflicts -f - "
        )
    ]
    assert [json.loads(calls[i].split(" -f - ", 1)[1]) for i in held] == [
        json.loads(release.fence_hold(c, held=True)) for c in release.FENCED_CRONJOBS
    ]
    suspended = max(held)
    deleted = [
        at("-n iki delete job iki-backup-health-29943774 "),
        at("-n iki delete job iki-maintenance-29943760 "),
        at("-n iki delete job iki-verify-records-123 "),
    ]
    waited = at("-n iki wait --for=delete pod ")
    assert suspended < min(deleted) and max(deleted) < at("-n iki scale deploy --all") < waited
    assert at("-n iki delete job iki-migrate ") > waited
    assert not [c for c in calls if "other-29943774" in c]
    assert release.cronjob_jobs({"items": []}) == []


def test_the_fence_holds_the_cronjobs_suspended_and_its_lift_lets_them_go() -> None:
    """The runbook's hold, under the fence's own field manager, and its lift: the same apply
    without suspend, which releases the field rather than claiming it false (a claim Helm
    would conflict with when recovery mode next suspends it)."""
    assert json.loads(release.fence_hold("iki-maintenance", held=True)) == {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "iki-maintenance"},
        "spec": {"suspend": True},
    }
    assert json.loads(release.fence_hold("iki-maintenance", held=False))["spec"] == {}
    cluster = FenceCluster()
    release.hold_cronjobs(cluster, held=False)  # type: ignore[arg-type]
    assert [json.loads(c[-1])["spec"] for c in cluster.calls] == [{}, {}, {}]
    assert {c[:-1] for c in cluster.calls} == {
        ("-n", "iki", "apply", "--server-side", "--field-manager=iki-fence", "-f", "-")
    }


def test_a_secrets_newest_enabled_version_is_named_in_full() -> None:
    """gcloud's value(name) gives a version's number alone ("1"): live run ikic-12070343
    recorded that, and the release exercise stopped there."""
    base = "projects/123/secrets/iki-test-x-secret-key/versions"
    versions = [
        {"name": f"{base}/1", "state": "ENABLED", "createTime": "2026-12-07T03:50:00Z"},
        {"name": f"{base}/2", "state": "ENABLED", "createTime": "2026-12-07T04:10:00Z"},
        {"name": f"{base}/3", "state": "DISABLED", "createTime": "2026-12-07T04:20:00Z"},
    ]
    assert release.newest_enabled(versions) == f"{base}/2"
    assert release.newest_enabled([versions[2]]) == ""
    assert release.newest_enabled(None) == ""
    # Made in the same second, the later one's time can sort first as text.
    same_second = [
        {"name": f"{base}/10", "state": "ENABLED", "createTime": "2026-12-07T04:10:00.5Z"},
        {"name": f"{base}/9", "state": "ENABLED", "createTime": "2026-12-07T04:10:00.123456Z"},
    ]
    assert release.newest_enabled(same_second) == f"{base}/10"


class BusyInstance:
    """Cloud SQL as attempt 4 met it: a clone just ready is still running an operation, and
    a change meanwhile is refused (409); then it's idle."""

    MESSAGE = (
        "ERROR: (gcloud.sql.instances.patch) HTTPError 409: Operation failed because another "
        "operation was already in progress. Try your request after the current operation is "
        "complete."
    )

    def __init__(self) -> None:
        self.listed = 0
        self.refused = 1
        self.changes: list[tuple[str, ...]] = []

    def gcloud(self, *args: str) -> str:
        assert args[:3] == ("sql", "operations", "list"), args
        self.listed += 1
        return "op-backup\n" if self.listed == 1 else ""

    def run(self, *argv: str, check: bool = True) -> SimpleNamespace:
        assert not check
        if self.refused:
            self.refused -= 1
            return SimpleNamespace(returncode=1, stderr=self.MESSAGE)
        self.changes.append(argv[3:5])
        return SimpleNamespace(returncode=0, stderr="")


def test_an_instance_is_deleted_once_it_runs_no_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    exercise = object.__new__(release._Exercise)
    exercise.gcp = BusyInstance()  # type: ignore[assignment]
    exercise.s = SimpleNamespace(project="p")  # type: ignore[assignment]
    exercise.delete_instance("iki-test-point")
    assert exercise.gcp.changes == [  # type: ignore[attr-defined]
        ("patch", "iki-test-point"),
        ("delete", "iki-test-point"),
    ]
    assert exercise.gcp.listed >= 3  # type: ignore[attr-defined]
    assert release.busy(BusyInstance.MESSAGE)
    assert not release.busy("ERROR: (gcloud.sql.instances.patch) HTTPError 403: Forbidden")


SOURCE = {"version": "1.0.0", "build_revision": "b" * 40, "plugin_lockfile_sha256": "c" * 64}


def test_the_disk_free_is_cloud_sqls_size_less_what_monitoring_measured_in_use() -> None:
    described = {"settings": {"dataDiskSizeGb": "10"}}
    assert release.disk_available(described, 3 * 1024**3) == 7 * 1024**3
    with pytest.raises(AssertionError):
        release.disk_available(described, 11 * 1024**3)


def test_the_preflight_request_names_both_builds_and_allows_the_migration_its_growth() -> None:
    request = release.preflight_request(
        SOURCE, "sha256:" + "a" * 64, "e" * 64, "sha256:" + "d" * 64, 7, 3, "measured then"
    )
    assert request == {
        "source": {**SOURCE, "image_digest": "sha256:" + "a" * 64},
        "candidate_image_digest": "sha256:" + "d" * 64,
        "candidate_plugin_lockfile_sha256": "e" * 64,
        "capacity": {"available_bytes": 7, "extra_required_bytes": 3, "evidence": "measured then"},
    }


def test_the_build_identity_is_the_one_line_the_dev_drill_reads() -> None:
    for name in ("IKI_VERSION", "IKI_BUILD_REVISION", "lockfile_sha256"):
        assert name in release.BUILD_IDENTITY


def test_only_an_approved_preflight_goes_on_to_the_upgrade() -> None:
    approved = {"verdict": "approved", "approval": "f" * 64, "reasons": []}
    found = release.approved_report("Loading plugins...\n" + json.dumps(approved) + "\n")
    assert json.loads(found) == approved
    refused = {"verdict": "refused", "approval": None, "reasons": [{"code": "source_mismatch"}]}
    with pytest.raises(AssertionError, match="source_mismatch"):
        release.approved_report(json.dumps(refused))


def test_the_retained_route_waits_for_complete_windows() -> None:
    from uuid import uuid4

    from iki_server.audit import transport

    window = transport.Window(str(uuid4()), 1, str(uuid4()))
    ids = [uuid4() for _ in range(3)]
    attempt = str(ids[0])
    entries: list[dict[str, Any]] = []
    for item in (
        {"event": release.STARTED, "audit_id": attempt, "data": {"plan": "x" * 20000}},
        {"event": release.FINISHED, "audit_id": str(ids[1]), "data": {"started": attempt}},
        {"event": "file.added", "audit_id": str(ids[2]), "target_id": "certificate"},
        {"event": transport.CHECKPOINT, "count": 3, "ids_sha256": transport.digest(ids)},
    ):
        lines = transport.lines({**item, "occurred_at": "2026-12-23T10:00:00Z"}, window)
        entries.extend({"jsonPayload": json.loads(line)} for line in lines)
    assert not release.retained_windows(entries[1:], attempt, "certificate")
    assert not release.retained_windows(entries[:-1], attempt, "certificate")
    assert len(release.retained_windows(entries[::-1], attempt, "certificate")) == len(entries)
