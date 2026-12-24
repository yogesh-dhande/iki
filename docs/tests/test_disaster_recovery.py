"""Production restores share the commands that stop maintenance and other writers."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_both_clouds_suspend_the_maintenance_cronjob_before_restoring() -> None:
    runbook = (ROOT / "docs/disaster-recovery.md").read_text()
    fencing = runbook.split("## Fence the deployment\n")[1].split("\n## ", 1)[0]
    # Held under the fence's own field manager, which Helm upgrades neither conflict with nor
    # lift (deploy/dev/fence-upgrade-test.sh runs these blocks around real upgrades).
    assert "for cronjob in iki-maintenance iki-verify-records iki-backup-health; do" in fencing
    assert '"spec":{"suspend":true}}' in fencing
    hold = "kubectl -n iki apply --server-side --field-manager=iki-fence --force-conflicts -f -"
    assert fencing.count(hold) == 1
    assert fencing.count("kubectl -n iki apply --server-side --field-manager=iki-fence -f -") == 1
    assert "patch cronjob" not in runbook
    assert "### Lift the fence\n" in fencing
    assert runbook.count("](#lift-the-fence)") >= 4
    assert (
        '.kind == "CronJob" and (.name == "iki-maintenance" or '
        '.name == "iki-verify-records" or .name == "iki-backup-health")' in fencing
    )
    assert runbook.count("](#fence-the-deployment)") == 2

    gcp = (ROOT / "deploy/gcp/production/README.md").read_text()
    assert gcp.count("](../../../docs/disaster-recovery.md#fence-the-deployment)") == 2
