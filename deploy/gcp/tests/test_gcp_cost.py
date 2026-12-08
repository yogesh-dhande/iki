"""gcp_cost.py prices a run from its audit log entries: checked offline, with a fake
project and a catalog of a few SKUs, so it needs no credentials and runs everywhere."""

import datetime
import json
import re
from pathlib import Path
from typing import Any

import gcp_cost
import pytest

START = datetime.datetime(2026, 11, 17, 10, 0, tzinfo=datetime.UTC)
END = START + datetime.timedelta(hours=3)


def sku(
    sku_id: str,
    description: str,
    unit: str,
    usd: float,
    *,
    free: bool = False,
    regions: tuple[str, ...] = ("us-central1",),
) -> Any:
    units, nanos = int(usd), round((usd - int(usd)) * 1e9)
    tiers = [{"startUsageAmount": 0, "unitPrice": {"units": str(units), "nanos": nanos}}]
    if free:
        tiers.insert(0, {"startUsageAmount": 0, "unitPrice": {"units": "0", "nanos": 0}})
        tiers[1]["startUsageAmount"] = 50
    return {
        "skuId": sku_id,
        "description": description,
        "category": {"usageType": "OnDemand"},
        "serviceRegions": list(regions),
        "pricingInfo": [{"pricingExpression": {"usageUnit": unit, "tieredRates": tiers}}],
    }


def entry(minutes: float, method: str, resource: str, request: Any = None) -> Any:
    when = START + datetime.timedelta(minutes=minutes)
    return {
        "timestamp": when.isoformat().replace("+00:00", "Z"),
        "protoPayload": {"methodName": method, "resourceName": resource, "request": request},
    }


class FakeProject:
    def __init__(self, entries: list[Any]) -> None:
        self.entries = entries

    def gcloud_json(self, *args: str) -> Any:
        if args[:2] == ("logging", "read"):
            return self.entries
        if args[:2] == ("builds", "list"):
            return [
                {
                    "id": "b1234567890",
                    "startTime": "2026-11-17T10:05:00Z",
                    "finishTime": "2026-11-17T10:35:00Z",
                }
            ]
        raise AssertionError(args)

    def access_token(self) -> str:
        return "not-a-token"


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    services = {name: name for name, _ in gcp_cost.SKUS.values()}
    (tmp_path / "services.json").write_text(json.dumps(services))
    skus = {
        "Kubernetes Engine": [sku("GKE", "Regional Kubernetes Clusters", "h", 0.1)],
        "Compute Engine": [
            sku("CORE", "E2 Instance Core running in Americas", "h", 0.02),
            sku("RAM", "E2 Instance Ram running in Americas", "GiBy.h", 0.003),
            sku("PD", "Balanced PD Capacity", "GiBy.mo", 0.1),
            sku("IMG", "Storage Image", "GiBy.mo", 0.05),
        ],
        "Cloud SQL": [
            sku(
                "CPU",
                "Cloud SQL for PostgreSQL: Regional - Enterprise Plus N vCPU in Iowa",
                "h",
                0.1,
            ),
            sku(
                "MEM",
                "Cloud SQL for PostgreSQL: Regional - Enterprise Plus N RAM in Iowa",
                "GiBy.h",
                0.02,
            ),
            sku(
                "SSD",
                "Cloud SQL for PostgreSQL: Regional - Enterprise Plus Standard Storage in Iowa",
                "GiBy.mo",
                0.34,
            ),
            sku(
                "ZCPU",
                "Cloud SQL for PostgreSQL: Zonal - Enterprise Plus N vCPU in Carolina",
                "h",
                0.05,
                regions=("us-east1",),
            ),
            sku(
                "ZMEM",
                "Cloud SQL for PostgreSQL: Zonal - Enterprise Plus N RAM in Carolina",
                "GiBy.h",
                0.01,
                regions=("us-east1",),
            ),
            sku(
                "ZSSD",
                "Cloud SQL for PostgreSQL: Zonal - Enterprise Plus Standard Storage in Carolina",
                "GiBy.mo",
                0.17,
                regions=("us-east1",),
            ),
        ],
        "Cloud Logging": [sku("LOG", "Log Storage cost", "GiBy", 0.5, free=True)],
        "Networking": [
            sku(
                "ILB",
                "Regional Internal Application Load Balancer Proxy Instance Charge for Iowa",
                "h",
                0.025,
            ),
            sku("NAT", "Networking Cloud Nat Gateway Uptime", "h", 0.0014),
            sku("NATIP", "Networking Cloud NAT IP Usage", "h", 0.005),
        ],
        "Cloud DNS": [sku("DNS", "ManagedZone", "mo", 0.2)],
        "Cloud Key Management Service (KMS)": [
            sku("KMS", "Active software symmetric key versions", "mo", 0.06)
        ],
        "Artifact Registry": [sku("AR", "Artifact Registry Storage", "GiBy.mo", 0.1)],
        "Backup and DR Service": [
            sku(
                "BDR",
                "BackupDR: Management - In GCP - Cloud SQL -  in us-central1",
                "GiBy.mo",
                0.05,
            ),
            sku(
                "BDRS",
                "BackupDR: Storage - In GCP - Long-Term - Standard - in us-central1",
                "GiBy.mo",
                0.045,
            ),
        ],
        "Cloud Storage": [
            sku("GCS", "Standard Storage US Regional", "GiBy.mo", 0.02, regions=("us-central1",))
        ],
        "Cloud Run": [
            sku("RUNCPU", "Jobs CPU in us-central1", "s", 0.000018),
            sku("RUNMEM", "Jobs Memory in us-central1", "GiBy.s", 0.000002),
        ],
        "Cloud Scheduler": [sku("SCHED", "Jobs", "count", 0.1 / 31, regions=("global",))],
        "Cloud Build": [
            sku("CB-CPU", "E2 cpu utilization per minute in us-central1", "min", 0.0001),
            sku("CB-RAM", "E2 ram utilization per minute in us-central1", "GiBy.min", 0.00001),
        ],
    }
    for service, found in skus.items():
        (tmp_path / gcp_cost.cache_name(service)).write_text(json.dumps(found))
    return tmp_path


def test_each_resource_is_priced_for_its_life_in_the_audit_log(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gcp_cost, "_log_bytes", lambda cloud, window: 2 * gcp_cost.GIB)
    monkeypatch.setattr(gcp_cost, "billing_export", lambda cloud, window: "none")
    cluster = "projects/p/locations/us-central1/clusters/iki-test"
    node = "projects/p/zones/us-central1-b/instances/gke-iki-test-system-abc-1234"
    sql = "projects/p/instances/iki-test"
    project = FakeProject(
        [
            entry(0, "google.container.v1.ClusterManager.CreateCluster", cluster),
            entry(9, "google.container.v1.ClusterManager.CreateCluster", cluster),
            entry(10, "v1.compute.instances.insert", node),
            entry(
                30,
                "cloudsql.instances.create",
                sql,
                {"body": {"settings": {"tier": "db-perf-optimized-N-2", "dataDiskSizeGb": "100"}}},
            ),
            entry(130, "v1.compute.instances.delete", node),
            entry(150, "cloudsql.instances.delete", sql),
            entry(170, "google.container.v1.ClusterManager.DeleteCluster", cluster),
            entry(180, "google.container.v1.ClusterManager.DeleteCluster", cluster),
        ]
    )
    window = gcp_cost.Window("p", "iki-test", "us-central1", START, END)
    variables = {"node_pools": {"system": {"machine_type": "e2-standard-4", "disk_size_gib": 50}}}
    result = gcp_cost.report(project, window, variables, {}, catalog)
    lines = {line.resource: line for line in result.lines}

    # From the first create entry to the last delete: 3 hours.
    assert lines["GKE cluster iki-test"].cost == pytest.approx(0.3)
    node_lines = [line for name, line in lines.items() if name.startswith("VM gke-iki-test")]
    # Two hours of an e2-standard-4: 4 cores, 16 GiB, and its 50 GiB boot disk.
    assert sum(line.cost for line in node_lines) == pytest.approx(
        2 * 4 * 0.02 + 2 * 16 * 0.003 + 2 * 50 * 0.1 / 730
    )
    sql_cost = sum(line.cost for name, line in lines.items() if name.startswith("Cloud SQL"))
    assert sql_cost == pytest.approx(2 * 2 * 0.1 + 2 * 16 * 0.02 + 2 * 100 * 0.34 / 730)
    # E2_HIGHCPU_8 for 30 minutes: 8 vCPUs' and 8 GiB's minutes.
    build = lines["Cloud Build b1234567 vCPUs"].cost + lines["Cloud Build b1234567 memory"].cost
    assert build == pytest.approx(8 * 30 * 0.0001 + 8 * 30 * 0.00001)
    # Logs at the rate beyond the free tier: the run can't know what else used it.
    assert lines["logs ingested (cluster and database)"].cost == pytest.approx(1.0)
    assert result.total == pytest.approx(sum(line.cost for line in result.lines))
    assert "total" in result.text()


def test_the_vm_tiers_machines_and_images_are_priced_as_their_requests_made_them(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's e2-small, with the disks its request made (a boot disk and one from a setup
    build's image), and the image, by the archive size noted before tearing down."""
    monkeypatch.setattr(gcp_cost, "_log_bytes", lambda cloud, window: 0.0)
    monkeypatch.setattr(gcp_cost, "billing_export", lambda cloud, window: "none")
    machine = "projects/p/zones/us-central1-a/instances/iki-test-run-0a1b"
    image = "projects/p/global/images/iki-test-setup-000001-v1"
    request = {
        "machineType": "zones/us-central1-a/machineTypes/e2-small",
        "disks": [
            {"boot": True, "initializeParams": {"diskSizeGb": "20"}},
            {"initializeParams": {"diskSizeGb": "1", "sourceImage": image}},
        ],
    }
    project = FakeProject(
        [
            entry(20, "v1.compute.images.insert", image),
            entry(60, "v1.compute.instances.insert", machine, request),
            entry(90, "v1.compute.instances.delete", machine),
            entry(140, "v1.compute.images.delete", image),
        ]
    )
    window = gcp_cost.Window("p", "iki-test", "us-central1", START, END)
    facts = {"image_bytes": {"iki-test-setup-000001-v1": 2 * gcp_cost.GIB}}
    result = gcp_cost.report(project, window, {}, facts, catalog)
    lines = {line.resource: line for line in result.lines}
    # Half an hour of half a core, 2 GiB, and 21 GiB of disks.
    vm = [line for name, line in lines.items() if name.startswith("VM iki-test-run-0a1b")]
    assert sum(line.cost for line in vm) == pytest.approx(
        0.5 * 0.5 * 0.02 + 0.5 * 2 * 0.003 + 0.5 * 21 * 0.1 / 730
    )
    assert "2 as its request made them" in lines["VM iki-test-run-0a1b disks"].note
    # Two hours of a 2 GiB image.
    assert lines["image iki-test-setup-000001-v1"].cost == pytest.approx(2 * 2 * 0.05 / 730)
    # And the NAT gateway's per-VM charge for its half hour.
    assert lines["Cloud NAT gateway (per VM)"].lifetime_hours == pytest.approx(0.5)


def test_a_resource_without_a_price_is_shown_not_dropped(catalog: Path) -> None:
    window = gcp_cost.Window("p", "iki-test", "us-central1", START, END)
    project = FakeProject(
        [
            entry(
                0,
                "v1.compute.instances.insert",
                "projects/p/zones/z/instances/gke-iki-test-gpu-x",
                {"machineType": "zones/z/machineTypes/g2-standard-8"},
            ),
        ]
    )
    lives = gcp_cost.lifetimes(project, window)
    (life,) = lives.values()
    assert life.end is None and life.hours(window) == pytest.approx(3)
    assert gcp_cost._machine("g2-standard-8") is None


#: What only the recovery run makes.
RECOVERY_LINES = ("G1+:", "release exercise:", "recovery:", "recovery copies:", "Cloud Build (the")


def test_an_estimate_prices_the_standard_run_usually_and_at_its_cap(catalog: Path) -> None:
    usual = gcp_cost.estimate(catalog_of(catalog), "us-central1", "us-east1", gcp_cost.Plan(1.0))
    capped = gcp_cost.estimate(catalog_of(catalog), "us-central1", "us-east1", gcp_cost.Plan(3.0))
    for found in (usual, capped):
        unpriced = [line.resource for line in found.lines if line.sku == "?"]
        assert not unpriced, unpriced
        assert not [line for line in found.lines if line.resource.startswith(RECOVERY_LINES)]
        assert found.total == pytest.approx(sum(line.cost for line in found.lines))
    assert 0 < usual.total < capped.total
    lines = {line.resource: line for line in usual.lines}
    # The cluster from ten minutes in: 50 minutes of the regional fee.
    assert lines["source: GKE regional cluster"].cost == pytest.approx(0.1 * 5 / 6)
    # The database from twenty minutes in: 2 vCPUs, 16 GiB and 100 GiB for 40 minutes.
    sql = sum(c.cost for n, c in lines.items() if n.startswith("source: Cloud SQL"))
    assert sql == pytest.approx((2 * 0.1 + 16 * 0.02 + 100 * 0.34 / 730) * 2 / 3)
    assert "Estimate of the standard run (G0)" in usual.text()


def test_an_estimate_of_the_recovery_run_adds_what_only_it_makes(catalog: Path) -> None:
    plan = gcp_cost.Plan(4.5, 1.75)
    found = gcp_cost.estimate(catalog_of(catalog), "us-central1", "us-east1", plan)
    capped = gcp_cost.estimate(
        catalog_of(catalog), "us-central1", "us-east1", gcp_cost.Plan(6.5, 3.0)
    )
    unpriced = [line.resource for line in found.lines if line.sku == "?"]
    assert not unpriced, unpriced
    lines = {line.resource: line for line in found.lines}
    for prefix in RECOVERY_LINES:
        assert any(name.startswith(prefix) for name in lines), prefix
    # The replica is priced in the DR region, as a zonal instance.
    replica = [c for n, c in lines.items() if n.startswith("G1+:")]
    assert {c.sku for c in replica} == {"ZCPU", "ZMEM", "ZSSD"}
    hours = 4.5 - 1 / 3
    assert sum(c.cost for c in replica) == pytest.approx(
        hours * (2 * 0.05 + 16 * 0.01 + 100 * 0.17 / 730)
    )
    # Backup and DR's fee and the vault's storage, for 2 GiB kept eight days.
    assert lines["recovery copies: vault's Cloud SQL protection"].cost == pytest.approx(
        2 * 0.05 * 192 / 730
    )
    assert lines["recovery copies: vault storage"].cost == pytest.approx(2 * 0.045 * 192 / 730)
    # The recovery project's deployment for its own hours, not the source's.
    assert lines["recovery: GKE regional cluster"].lifetime_hours == pytest.approx(1.75 - 1 / 6)
    standard = gcp_cost.estimate(catalog_of(catalog), "us-central1", "us-east1", gcp_cost.Plan(4.5))
    assert found.total > standard.total
    assert found.total < capped.total
    assert found.total == pytest.approx(sum(line.cost for line in found.lines))


def test_estimate_writes_its_two_reports_without_a_deployment(
    catalog: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--estimate needs only a token for the Catalog: no deployment, settings or project."""
    real = gcp_cost.Catalog
    monkeypatch.setattr(gcp_cost, "Catalog", lambda token, cache: real(token, catalog))
    monkeypatch.setattr(gcp_cost, "_token", lambda command: lambda: "not-a-token")
    monkeypatch.setattr(gcp_cost, "build_dir", lambda: tmp_path)
    monkeypatch.delenv("IKI_GCP_PROJECT", raising=False)
    gcp_cost.main(["--estimate", "--recovery"])
    text = (tmp_path / "estimate-g1.txt").read_text()
    assert "A usual run:" in text and "At the cap:" in text
    assert (tmp_path / "estimate-g1-cap.txt").exists()


def catalog_of(cache: Path) -> gcp_cost.Catalog:
    return gcp_cost.Catalog(lambda: "not-a-token", cache)


class NoCloudBuild(FakeProject):
    """A project with Cloud Build off, as the recovery project is; or one that refuses."""

    def __init__(self, entries: list[Any], error: str) -> None:
        super().__init__(entries)
        self.error = error

    def gcloud_json(self, *args: str) -> Any:
        if args[:2] == ("builds", "list"):
            raise AssertionError(f"gcloud builds list ... exited 1:\n[]\n\n{self.error}")
        return super().gcloud_json(*args)


def test_a_project_without_cloud_build_has_no_builds_to_price() -> None:
    off = (
        "ERROR: (gcloud.builds.list) PERMISSION_DENIED: Cloud Build API has not been used in "
        "project 123 before or it is disabled. reason: SERVICE_DISABLED"
    )
    window = gcp_cost.Window("p", "iki-test-x", "us-central1", START, START)
    assert gcp_cost._builds(NoCloudBuild([], off), window) == []


def test_builds_that_cant_be_listed_otherwise_fail_the_report() -> None:
    denied = "ERROR: (gcloud.builds.list) PERMISSION_DENIED: cloudbuild.builds.list denied"
    window = gcp_cost.Window("p", "iki-test-x", "us-central1", START, START)
    with pytest.raises(AssertionError, match=r"cloudbuild\.builds\.list"):
        gcp_cost._builds(NoCloudBuild([], denied), window)


def test_every_cloud_sql_instance_the_run_made_or_restored_is_priced_from_its_making(
    catalog: Path,
) -> None:
    """Cloud SQL logs a create against the project, naming the instance in its request; a
    rollback's clone against its source, naming the clone; and a restore from the vault as
    a clone of the new instance, with a point-in-time restore's request. Live run
    ikic-12072111's report priced its instances from the window's start and missed the
    restored one, which no apply adopted and nothing deleted until after the report."""
    tier = {"tier": "db-perf-optimized-N-2", "dataDiskSizeGb": "100"}
    insert = "type.googleapis.com/google.cloud.sql.v1beta4.SqlInstancesInsertRequest"
    clone = "type.googleapis.com/google.cloud.sql.v1beta4.SqlInstancesCloneRequest"
    pitr = "type.googleapis.com/google.cloud.sql.v1beta4.SqlInstancesPointInTimeRestoreRequest"
    source, rollback = "projects/p/instances/iki-test", "projects/p/instances/iki-test-r1"
    restored = "projects/p/instances/iki-test-r"
    project = FakeProject(
        [
            entry(
                30,
                "cloudsql.instances.create",
                "projects/p",
                {"@type": insert, "body": {"name": "iki-test", "settings": tier}},
            ),
            entry(31, "cloudsql.instances.create", "projects/p", None),  # the operation's end
            entry(
                40,
                "cloudsql.instances.create",
                "projects/p",
                {"@type": insert, "body": {"name": "other-lab", "settings": tier}},
            ),
            entry(
                60,
                "cloudsql.instances.clone",
                source,
                {
                    "@type": clone,
                    "body": {"cloneContext": {"destinationInstanceName": "iki-test-r1"}},
                },
            ),
            entry(65, "cloudsql.instances.clone", source, None),
            entry(
                120,
                "cloudsql.instances.clone",
                restored,
                {
                    "@type": pitr,
                    "context": {
                        "targetInstance": "iki-test-r",
                        "targetInstanceSettings": {"settings": tier},
                    },
                },
            ),
            # The restore's check on the source it was cloned from makes nothing.
            entry(120, "cloudsql.instances.clone", rollback, None),
            entry(150, "cloudsql.instances.delete", source),
            entry(170, "cloudsql.instances.delete", rollback),
        ]
    )
    window = gcp_cost.Window("p", "iki-test", "us-central1", START, END)
    lives = {life.name: life for life in gcp_cost.lifetimes(project, window).values()}
    assert set(lives) == {"iki-test", "iki-test-r1", "iki-test-r"}
    hours = {name: life.hours(window) for name, life in lives.items()}
    assert hours == pytest.approx({"iki-test": 2.0, "iki-test-r1": 110 / 60, "iki-test-r": 1.0})
    assert lives["iki-test-r"].end is None  # open: priced until the window's end
    result = gcp_cost.report(
        project, window, {"database_tier": "db-perf-optimized-N-2"}, {}, catalog
    )
    # And the log query asks for those entries: the fake answers whatever it's asked.
    for method in ("create", "clone", "pointInTimeRestore", "restoreBackup", "delete"):
        assert re.search(gcp_cost.METHODS, f"cloudsql.instances.{method}")
    priced = {line.resource for line in result.lines if line.resource.startswith("Cloud SQL")}
    assert {r.split(" ")[2] for r in priced} == {"iki-test", "iki-test-r1", "iki-test-r"}
