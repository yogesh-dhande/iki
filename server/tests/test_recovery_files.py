from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, call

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

    def when(offset_minutes: int) -> str:
        return (cutoff + timedelta(minutes=offset_minutes)).isoformat().replace("+00:00", "Z")

    before = gcs.write("source", key, b"before", "text/plain")
    before.updated = when(-1)
    after = gcs.write("source", key, b"after", "text/plain")
    after.updated = when(1)
    ack = gcs.write("source", receipt, b"late receipt", "application/json")
    ack.updated = when(2)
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


def test_s3_recovery_reads_the_original_encrypted_version_and_exact_receipt() -> None:
    s3 = Mock()
    cutoff = datetime(2026, 12, 3, 12, tzinfo=UTC)
    key = "lab/blobs/contents"
    receipt = "lab/recovery-receipts/job/ok"
    s3.get_paginator.return_value.paginate.return_value = [
        {
            "Versions": [
                {
                    "Key": key,
                    "LastModified": cutoff - timedelta(minutes=1),
                    "VersionId": "old-key-version",
                },
                {
                    "Key": key,
                    "LastModified": cutoff + timedelta(minutes=1),
                    "VersionId": "new-key-version",
                },
                {
                    "Key": receipt,
                    "LastModified": cutoff + timedelta(minutes=2),
                    "VersionId": "receipt-version",
                },
            ]
        }
    ]
    s3.list_objects_v2.return_value = {"KeyCount": 0}

    assert recovery_files.restore_s3(s3, "locked-archive", "recovered-files", cutoff, "lab") == 2

    s3.copy.assert_has_calls(
        [
            call(
                {"Bucket": "locked-archive", "Key": key, "VersionId": "old-key-version"},
                "recovered-files",
                key,
            ),
            call(
                {"Bucket": "locked-archive", "Key": receipt, "VersionId": "receipt-version"},
                "recovered-files",
                receipt,
            ),
        ],
        any_order=True,
    )
