"""``setup_storage``: the bucket's CORS and lifecycle rules, and its versioning, checked."""

from io import StringIO
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from iki_server.files import storage
from iki_server.files.management.commands import setup_storage


@pytest.fixture
def bucket(versioned_s3: Any, settings: Any) -> Any:
    settings.IKI_PUBLIC_URL = "https://iki.example.com"
    settings.IKI_WEB_DEV_SERVER = False
    return versioned_s3


def run(*args: str) -> tuple[str, str]:
    out, err = StringIO(), StringIO()
    call_command("setup_storage", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def test_it_sets_browser_uploads_and_cleanup_rules_and_keeps_others(bucket: Any) -> None:
    theirs = {
        "ID": "analytics",
        "AllowedOrigins": ["https://bi.example.com"],
        "AllowedMethods": ["GET"],
    }
    bucket.put_bucket_cors(Bucket=storage.bucket(), CORSConfiguration={"CORSRules": [theirs]})
    missing = "missing: CORS for browsers' uploads and reads; lifecycle rules"
    with pytest.raises(CommandError, match=missing):
        run("--check")
    out, _ = run()
    assert "CORS for browsers' uploads and reads, lifecycle rules for abandoned uploads" in out
    rules = {r.get("ID"): r for r in bucket.get_bucket_cors(Bucket=storage.bucket())["CORSRules"]}
    assert set(rules) == {"analytics", "iki-browser-uploads"}
    assert rules["iki-browser-uploads"]["AllowedOrigins"] == ["https://iki.example.com"]
    assert rules["iki-browser-uploads"]["AllowedMethods"] == ["GET", "PUT"]
    # Previews read large files in ranges, and check which bytes came back (ADR 0227).
    assert sorted(rules["iki-browser-uploads"]["AllowedHeaders"]) == ["content-type", "range"]
    assert rules["iki-browser-uploads"]["ExposeHeaders"] == ["content-range"]
    lifecycle = bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"]
    (rule,) = [r for r in lifecycle if "Expiration" in r]
    assert rule["Expiration"] == {"Days": 2}
    assert {
        r["Filter"]["Prefix"]
        for r in lifecycle
        if "Expiration" not in r
        and r["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 7}
    } == set(storage.multipart_prefixes())
    assert rule["Filter"]["Prefix"].endswith("/uploads/")
    assert rule["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 2}
    assert run("--check")[0].startswith(f"Bucket {storage.bucket()} is ready")
    assert run()[0].startswith(f"Bucket {storage.bucket()} is ready")


def test_managed_lifecycle_is_checked_and_cors_can_be_set(bucket: Any) -> None:
    with pytest.raises(CommandError, match="Apply the bucket's infrastructure configuration"):
        run("--managed-lifecycle")
    with pytest.raises(CommandError, match="missing: lifecycle rules"):
        run("--check")
    rules = [
        setup_storage.lifecycle_rule(),
        {
            "ID": "abort-incomplete-multipart-uploads",
            "Status": "Enabled",
            "Filter": {},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
        },
    ]
    bucket.put_bucket_lifecycle_configuration(
        Bucket=storage.bucket(), LifecycleConfiguration={"Rules": rules}
    )
    assert run("--managed-lifecycle")[0].startswith(f"Bucket {storage.bucket()} is ready")
    assert bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"] == rules


def test_versioning_is_reported_not_changed(bucket: Any) -> None:
    bucket.put_bucket_versioning(
        Bucket=storage.bucket(), VersioningConfiguration={"Status": "Suspended"}
    )
    _, err = run()
    assert "doesn't keep versions" in err
    assert bucket.get_bucket_versioning(Bucket=storage.bucket())["Status"] == "Suspended"
    with pytest.raises(CommandError, match="versioning"):
        run("--check")
    out, err = run("--enable-versioning")
    assert "Turned on versioning" in out and not err
    assert bucket.get_bucket_versioning(Bucket=storage.bucket())["Status"] == "Enabled"


def test_the_web_app_dev_server_may_upload_too(settings: Any) -> None:
    settings.IKI_PUBLIC_URL = "http://localhost:8000/"
    settings.IKI_WEB_DEV_SERVER = True
    assert setup_storage.origins() == ["http://localhost:8000", "http://localhost:5173"]


def test_it_needs_a_bucket_and_a_public_url(settings: Any) -> None:
    settings.IKI_FILES_BUCKET = ""
    with pytest.raises(CommandError, match="IKI_FILES_BUCKET"):
        run()


def test_it_lets_browsers_read_where_it_let_them_only_upload(bucket: Any) -> None:
    """Buckets set up before the structure viewer read files: their rule only allowed PUT."""
    run()
    old = {**setup_storage.cors_rule(), "AllowedMethods": ["PUT"]}
    bucket.put_bucket_cors(Bucket=storage.bucket(), CORSConfiguration={"CORSRules": [old]})
    with pytest.raises(CommandError, match=r"missing: CORS for browsers' uploads and reads\.$"):
        run("--check")
    run()
    (rule,) = bucket.get_bucket_cors(Bucket=storage.bucket())["CORSRules"]
    assert rule["AllowedMethods"] == ["GET", "PUT"]


def test_it_lets_previews_read_ranges_where_it_let_browsers_read_whole_files(bucket: Any) -> None:
    """Buckets set up before previews read large files in ranges (ADR 0227)."""
    old = {**setup_storage.cors_rule(), "AllowedHeaders": ["content-type"]}
    del old["ExposeHeaders"]
    bucket.put_bucket_cors(Bucket=storage.bucket(), CORSConfiguration={"CORSRules": [old]})
    run()  # the lifecycle rule, then only CORS is missing
    bucket.put_bucket_cors(Bucket=storage.bucket(), CORSConfiguration={"CORSRules": [old]})
    with pytest.raises(CommandError, match=r"missing: CORS for browsers' uploads and reads\.$"):
        run("--check")
    run()
    (rule,) = bucket.get_bucket_cors(Bucket=storage.bucket())["CORSRules"]
    assert "range" in rule["AllowedHeaders"] and rule["ExposeHeaders"] == ["content-range"]


def test_shared_s3_bucket_keeps_both_deployments_and_lab_rules(bucket: Any, settings: Any) -> None:
    lab = {
        "ID": "iki-uploads",
        "Status": "Enabled",
        "Filter": {"Prefix": "lab/"},
        "Expiration": {"Days": 28},
    }
    bucket.put_bucket_lifecycle_configuration(
        Bucket=storage.bucket(), LifecycleConfiguration={"Rules": [lab]}
    )
    for prefix in ("alpha", "beta", "alpha", "beta"):
        settings.IKI_FILES_PREFIX = prefix
        run()
        run("--check")
    rules = bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"]
    assert lab in rules
    assert len(rules) == 1 + 2 * len(storage.Root)
    assert len({rule["ID"] for rule in rules}) == len(rules)
    assert {r["Filter"]["Prefix"] for r in rules if r != lab} == {
        f"{name}/{root}/" for name in ("alpha", "beta") for root in storage.Root
    }
    assert {r["Filter"]["Prefix"] for r in rules if "Expiration" in r} == {
        "alpha/uploads/",
        "beta/uploads/",
        "lab/",
    }


def test_s3_legacy_prefix_and_store_defaults_keep_the_same_rules(
    bucket: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    run()
    get = bucket.get_bucket_lifecycle_configuration
    original = get(Bucket=storage.bucket())["Rules"]

    def legacy(**kwargs: str) -> dict[str, Any]:
        response: dict[str, Any] = get(**kwargs)
        for rule in response["Rules"]:
            rule["Prefix"] = rule.pop("Filter")["Prefix"]
            rule["Transitions"] = []
        return response

    monkeypatch.setattr(bucket, "get_bucket_lifecycle_configuration", legacy)
    for _ in range(3):
        assert "is ready" in run()[0]
        run("--check")
        assert get(Bucket=storage.bucket())["Rules"] == original


def test_s3_replaces_an_outdated_rule_under_its_own_id(bucket: Any, settings: Any) -> None:
    settings.IKI_FILES_PREFIX = "alpha"
    run()
    original = bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"]
    settings.IKI_FILES_PREFIX = "beta"
    run()
    rules = bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"]
    for rule in rules:
        rule["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] = 31
    bucket.put_bucket_lifecycle_configuration(
        Bucket=storage.bucket(), LifecycleConfiguration={"Rules": rules}
    )
    settings.IKI_FILES_PREFIX = "alpha"
    with pytest.raises(CommandError, match="lifecycle rules"):
        run("--check")
    for _ in range(3):
        run()
        run("--check")
        after = bucket.get_bucket_lifecycle_configuration(Bucket=storage.bucket())["Rules"]
        assert len(after) == len(rules)
        assert after == [*original, *rules[len(original) :]]
