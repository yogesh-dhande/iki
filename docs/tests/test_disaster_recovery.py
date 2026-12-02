"""Production restores share the commands that stop maintenance and other writers."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_both_clouds_suspend_the_maintenance_cronjob_before_restoring() -> None:
    runbook = (ROOT / "docs/disaster-recovery.md").read_text()
    fencing = runbook.split("## Fence the deployment\n")[1].split("\n## ", 1)[0]
    assert "kubectl -n iki patch cronjob iki-maintenance --type=merge" in fencing
    assert """-p '{"spec":{"suspend":true}}'""" in fencing
    assert "kubectl -n iki patch cronjob iki-backup-health --type=merge" in fencing
    assert (
        '.kind == "CronJob" and (.name == "iki-maintenance" or .name == "iki-backup-health")'
        in fencing
    )
    assert runbook.count("](#fence-the-deployment)") == 2

    gcp = (ROOT / "deploy/gcp/production/README.md").read_text()
    assert gcp.count("](../../../docs/disaster-recovery.md#fence-the-deployment)") == 2
