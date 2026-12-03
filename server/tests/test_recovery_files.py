from datetime import UTC, datetime, timedelta

from fake_gcs import FakeGcs

from iki_server.core import recovery_files
from iki_server.files import gcs as backend


def test_each_generation_is_saved_and_a_restore_uses_the_database_cutoff(gcs: FakeGcs) -> None:
    key = "lab/blobs/contents"
    receipt = "lab/recovery-receipts/job/ok"
    gcs.bucket("source")
    gcs.bucket("archive")
    gcs.bucket("restore")
    cutoff = datetime(2026, 12, 3, 12, tzinfo=UTC)
    before = gcs.write("source", key, b"before", "text/plain")
    before.updated = (cutoff - timedelta(minutes=1)).isoformat()
    after = gcs.write("source", key, b"after", "text/plain")
    after.updated = (cutoff + timedelta(minutes=1)).isoformat()
    ack = gcs.write("source", receipt, b"late receipt", "application/json")
    ack.updated = (cutoff + timedelta(minutes=2)).isoformat()
    gcs.write("source", "lab/uploads/staged", b"temporary", "text/plain")
    client = backend.clients().client

    assert recovery_files.replicate_gcs(client, "source", "archive", "lab") == 3
    assert recovery_files.replicate_gcs(client, "source", "archive", "lab") == 0
    assert recovery_files.restore_gcs(client, "archive", "restore", cutoff, "lab") == 2
    file_version = gcs.live("restore", key)
    receipt_version = gcs.live("restore", receipt)
    assert file_version is not None and file_version.data == b"before"
    assert receipt_version is not None and receipt_version.data == b"late receipt"
    assert gcs.live("restore", "lab/uploads/staged") is None
