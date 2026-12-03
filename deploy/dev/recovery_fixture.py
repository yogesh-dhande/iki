"""Run in a dev server pod by restore-test.sh; never installed as an operator command."""

import json
import os
import sys
import time
from collections import defaultdict
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from iki_server.core import crypto, recovery_mode
from iki_server.core.models import RecoveryKind, RecoveryOutcome
from iki_server.core.recovery_files import restore_s3
from iki_server.files import storage
from iki_server.runs import catalog, demand, queue, services
from iki_server.runs.models import ActionRun, Job, JobState, RunStatus, Worker
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner
from iki_server.webhooks.models import Delivery, DeliveryStatus, Webhook
from iki_server.webhooks.signing import new_secret
from iki_server.webhooks.tasks import deliver


def stage() -> None:
    source = ActionRun.objects.filter(
        action="iki/protein.compute_properties", status=RunStatus.SUCCEEDED
    ).latest("created_at")
    inputs: dict[str, list[UUID]] = defaultdict(list)
    for given in source.inputs.order_by("name", "position"):
        inputs[given.name].append(given.entity_id)
    held_until = timezone.now() + timedelta(days=1)
    with transaction.atomic():
        run = services.launch(
            source.requested_by,
            catalog.actions()[source.action],
            source.project,
            inputs,
            source.params,
            reason="Dev restore verification",
            reuse_results=False,
        )
        job = run.jobs.get()
        job.queued_at = held_until
        job.save(update_fields=["queued_at"])
        hook = Webhook.objects.create(
            url="http://webhook-receiver.iki.svc:8080/restore-drill",
            events=["project.updated"],
            secret=crypto.encrypt(new_secret()),
        )
        delivery = Delivery.objects.create(
            webhook=hook,
            message_id=f"restore_{uuid4().hex}",
            event="ping",
            payload={"type": "ping", "data": {}},
        )
        task = deliver.using(run_after=held_until).enqueue(str(delivery.pk))
    sys.stdout.write(
        json.dumps(
            {
                "job": str(job.pk),
                "delivery": str(delivery.pk),
                "task": str(task.id),
            }
        )
        + "\n"
    )


def release(fixture: dict[str, str]) -> None:
    with transaction.atomic():
        Job.objects.filter(pk=fixture["job"]).update(queued_at=timezone.now())
        TaskRecord.objects.filter(pk=fixture["task"]).update(run_after=timezone.now())
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        job = Job.objects.get(pk=fixture["job"])
        delivery = Delivery.objects.get(pk=fixture["delivery"])
        if job.state == JobState.SUCCEEDED and delivery.status == DeliveryStatus.SUCCEEDED:
            return
        time.sleep(2)
    raise RuntimeError(
        f"Post-backup fixture did not finish: job {job.state}, delivery {delivery.status}."
    )


def verify(fixture: dict[str, str]) -> None:
    session = recovery_mode.active()
    if session is None or not session.restored:
        raise RuntimeError("The database copy did not enter recovery mode.")
    job = session.items.get(kind=RecoveryKind.JOB, object_id=fixture["job"])
    delivery = session.items.get(kind=RecoveryKind.WEBHOOK, object_id=fixture["delivery"])
    if job.outcome != RecoveryOutcome.DONE or delivery.outcome != RecoveryOutcome.DONE:
        raise RuntimeError("The worker and receiver acknowledgements did not survive the restore.")
    attempt = Job.objects.select_related("run").get(pk=fixture["job"])
    attempt.queued_at = timezone.now()
    attempt.save(update_fields=["queued_at"])
    plugin, _, env = attempt.environment.partition(".")
    inventory = [{"name": plugin, "sha": attempt.run.plugin_sha, "environments": [env]}]
    pool = Worker(tier="backend", capacity=attempt.resources, plugins=inventory)
    if not queue.worker_candidates(pool).filter(pk=attempt.pk).exists():
        raise RuntimeError("The restored attempt should match the backend pool's inventory.")
    if demand.backend_demand(pool.capacity, pool.plugins):
        raise RuntimeError("The restored copy requested workers before recovery resumed.")
    Runner(queues=["default"]).run_ready()
    if TaskRecord.objects.get(pk=fixture["task"]).attempts:
        raise RuntimeError("The restored copy tried to run the paused delivery.")
    sys.stdout.write(
        json.dumps(
            [
                str(pk)
                for pk in session.items.filter(outcome=RecoveryOutcome.UNRESOLVED).values_list(
                    "pk", flat=True
                )
            ]
        )
        + "\n"
    )


def resumed(fixture: dict[str, str]) -> None:
    if recovery_mode.reason():
        raise RuntimeError("Recovery mode stayed on after resolving its items.")
    job = Job.objects.get(pk=fixture["job"])
    delivery = Delivery.objects.get(pk=fixture["delivery"])
    if job.state != JobState.REJECTED or delivery.status != DeliveryStatus.SUCCEEDED:
        raise RuntimeError("The restored copy did not suppress replay of acknowledged work.")
    # Release the restored task as well. The delivery already has a positive
    # acknowledgement and the actual delivery task must leave its attempts alone.
    TaskRecord.objects.filter(pk=fixture["task"]).update(run_after=timezone.now(), priority=32767)
    runner = Runner(queues=["default"])
    task = runner.claim()
    if task is None or str(task.pk) != fixture["task"]:
        raise RuntimeError("The task queue did not resume after recovery.")
    runner.run(task)
    delivery.refresh_from_db()
    if delivery.attempts:
        raise RuntimeError("The restored delivery tried to send again.")


def verify_file_cutoff() -> None:
    client = storage.client()
    tag = uuid4().hex
    archive, restored = f"archive-{tag}", f"restore-{tag}"
    client.create_bucket(Bucket=archive)
    client.create_bucket(Bucket=restored)
    try:
        client.put_bucket_versioning(Bucket=archive, VersioningConfiguration={"Status": "Enabled"})
        key = "blobs/retained-file"
        receipt = "recovery-receipts/job/ack"
        client.put_object(Bucket=archive, Key=key, Body=b"at the database cutoff")
        point = client.head_object(Bucket=archive, Key=key)["LastModified"]
        time.sleep(1.1)  # S3's LastModified timestamps have second resolution.
        client.put_object(Bucket=archive, Key=key, Body=b"later")
        client.put_object(Bucket=archive, Key=receipt, Body=b"later outside effect")
        restore_s3(client, archive, restored, point, "")
        for object_key, expected in [
            (key, b"at the database cutoff"),
            (receipt, b"later outside effect"),
        ]:
            if client.get_object(Bucket=restored, Key=object_key)["Body"].read() != expected:
                raise RuntimeError(f"The recovered bytes at {object_key} differ.")
    finally:
        for bucket in (restored, archive):
            versions = client.list_object_versions(Bucket=bucket).get("Versions", [])
            for version in versions:
                client.delete_object(
                    Bucket=bucket, Key=version["Key"], VersionId=version["VersionId"]
                )
            # SeaweedFS can omit unversioned objects from list-object-versions.
            for item in client.list_objects_v2(Bucket=bucket).get("Contents", []):
                client.delete_object(Bucket=bucket, Key=item["Key"])
            client.delete_bucket(Bucket=bucket)


step = os.environ["IKI_DEV_RECOVERY_STEP"]
if step == "stage":
    stage()
elif step == "file-cutoff":
    verify_file_cutoff()
else:
    fixture = json.loads(os.environ["IKI_DEV_RECOVERY_FIXTURE"])
    {"release": release, "verify": verify, "resumed": resumed}[step](fixture)
