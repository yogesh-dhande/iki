"""``iki-server setup_storage``: checks the file bucket, and gives it the rules Iki needs.

- **CORS:** browsers send upload parts straight to the bucket, and some pages
  (the structure viewer, file previews) read files from it, from Iki's public URL
  (and the web app's dev server, in development). The rule allows ``PUT`` and
  ``GET`` from those origins only, with links Iki signed. A preview of a large file
  reads it in ranges (ADR 0227), so the rule allows the ``Range`` header, and lets
  pages read ``Content-Range``, which says which bytes came back.
- **Lifecycle:** abort unfinished transfers after seven days under Iki's own
  roots. In staging, abort uploads and delete staged objects after two days.
- **Versioning** is checked, not changed: turning it on is the bucket
  owner's decision, and Iki says so if it's off. ``--enable-versioning``
  turns it on (the dev cluster does).

Platform teams that manage the bucket themselves (OpenTofu, for example) can
run it with ``--check`` to see what's missing without changing anything.
On S3, ``--managed-lifecycle`` checks the lifecycle rule and lets Iki set CORS.

On Cloud Storage (``IKI_FILES_BACKEND=gcs``) it checks and sets the same, through
Cloud Storage's own API, and checks too that the bucket encrypts with a
customer-managed key of its own, which, like versioning, it never changes.
"""

from hashlib import sha256
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError, CommandParser

from iki_server.audit.commands import ServiceCommand
from iki_server.files import storage

#: Named for uploads, which it allowed first; kept, so Iki recognizes its own rule.
CORS_ID = "iki-browser-uploads"
STALE_DAYS = 2
ABORT_DAYS = 7


def origins() -> list[str]:
    found = [settings.IKI_PUBLIC_URL.rstrip("/")] if settings.IKI_PUBLIC_URL else []
    if settings.IKI_WEB_DEV_SERVER:
        found.append("http://localhost:5173")
    return found


def cors_rule() -> dict[str, Any]:
    return {
        "ID": CORS_ID,
        "AllowedOrigins": origins(),
        "AllowedMethods": ["GET", "PUT"],
        # Iki lists upload parts itself. Previews read large files in ranges, and check
        # the range that came back is the one asked for, of a file of the size Iki recorded.
        "AllowedHeaders": ["content-type", "range"],
        "ExposeHeaders": ["content-range"],
        "MaxAgeSeconds": 3600,
    }


def _rule_id(prefix: str) -> str:
    root = prefix.rstrip("/").rsplit("/", 1)[-1]
    return f"iki-{root}-{sha256(prefix.encode()).hexdigest()[:16]}"


def lifecycle_rule() -> dict[str, Any]:
    prefix = storage.staging_key("").rstrip("/") + "/"
    return {
        "ID": _rule_id(prefix),
        "Status": "Enabled",
        "Filter": {"Prefix": prefix},
        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": STALE_DAYS},
        "Expiration": {"Days": STALE_DAYS},
    }


def _covers(found: dict[str, Any], wanted: dict[str, Any]) -> bool:
    # Older S3 stores return Prefix at the top level. Extra filters would
    # narrow the scope even if the prefix itself matched.
    scope = found.get("Filter", {"Prefix": found.get("Prefix", "")})
    return scope == wanted["Filter"] and _same(
        {**found, "Filter": scope}, {k: v for k, v in wanted.items() if k != "ID"}
    )


def _s3_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace only our own IDs. Accept another rule covering the same objects."""
    abort = {"DaysAfterInitiation": ABORT_DAYS}
    managed = any(
        r.get("Status") == "Enabled"
        and r.get("AbortIncompleteMultipartUpload") == abort
        and r.get("Filter", {}) in ({}, {"Prefix": ""})
        and not r.get("Prefix")
        for r in rules
    )
    positions = {r.get("ID"): i for i, r in enumerate(rules)}
    wanted = [lifecycle_rule()]
    for prefix in storage.multipart_prefixes():
        name = _rule_id(prefix)
        if not managed or name in positions:
            wanted.append(
                {
                    "ID": name,
                    "Status": "Enabled",
                    "Filter": {"Prefix": prefix},
                    "AbortIncompleteMultipartUpload": abort,
                }
            )
    updated = list(rules)
    for rule in wanted:
        index = positions.get(rule["ID"])
        if index is not None:
            if not _covers(rules[index], rule):
                updated[index] = rule
        elif not any(_covers(existing, rule) for existing in rules):
            updated.append(rule)
    return updated


class Command(ServiceCommand):
    service = "iki-setup-storage"
    help = "Check the file bucket and give it the CORS and lifecycle rules Iki needs."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--check", action="store_true", help="Only report what's missing; change nothing."
        )
        parser.add_argument(
            "--managed-lifecycle",
            action="store_true",
            help="On S3, require the bucket owner's lifecycle rule and leave it in place.",
        )
        parser.add_argument(
            "--enable-versioning", action="store_true", help="Turn on the bucket's versioning."
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        if not storage.configured():
            raise CommandError(str(storage.NotConfigured()))
        if not origins():
            raise CommandError("Set IKI_PUBLIC_URL, so browsers' uploads can be allowed from it.")
        if storage.scheme() == "gs":
            self._cloud_storage(check=options["check"], enable=options["enable_versioning"])
            return
        s3 = storage.client()
        bucket = storage.bucket()
        missing: list[str] = []

        versioning = s3.get_bucket_versioning(Bucket=bucket).get("Status")
        if versioning != "Enabled" and options["enable_versioning"] and not options["check"]:
            s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
            versioning = "Enabled"
            self.stdout.write(f"Turned on versioning for bucket {bucket}.")
        if versioning != "Enabled":
            missing.append("versioning (turn it on, so stored files keep every version)")

        cors = _get(lambda: s3.get_bucket_cors(Bucket=bucket)["CORSRules"])
        others = [r for r in cors if r.get("ID") != CORS_ID]
        mine = next((r for r in cors if r.get("ID") == CORS_ID), None)
        if mine is None or not _same(mine, cors_rule()):
            missing.append("CORS for browsers' uploads and reads")
            if not options["check"]:
                s3.put_bucket_cors(
                    Bucket=bucket,
                    CORSConfiguration={"CORSRules": [*others, cors_rule()]},  # type: ignore[list-item]
                )

        rules = _get(lambda: s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"])
        updated = _s3_rules(rules)
        if updated != rules:
            missing.append("lifecycle rules for abandoned uploads")
            if not options["check"]:
                if options["managed_lifecycle"]:
                    raise CommandError(
                        f"Bucket {bucket} is missing Iki's lifecycle rule for abandoned uploads. "
                        "Apply the bucket's infrastructure configuration first."
                    )
                s3.put_bucket_lifecycle_configuration(
                    Bucket=bucket,
                    LifecycleConfiguration={"Rules": updated},  # type: ignore[typeddict-item]
                )

        if not missing:
            self.stdout.write(f"Bucket {bucket} is ready for Iki.")
            return
        if options["check"]:
            raise CommandError(f"Bucket {bucket} is missing: {'; '.join(missing)}.")
        fixed = [m for m in missing if not m.startswith("versioning")]
        if fixed:
            self.stdout.write(f"Set up on bucket {bucket}: {', '.join(fixed)}.")
        if versioning != "Enabled":
            self.stderr.write(
                f"Bucket {bucket} doesn't keep versions. Turn versioning on: Iki doesn't change "
                "a bucket's versioning itself."
            )

    def _cloud_storage(self, *, check: bool, enable: bool) -> None:
        from iki_server.files import gcs

        name = storage.bucket()
        bucket = gcs.clients().client.get_bucket(name)
        missing: list[str] = []
        changed = False
        if not bucket.versioning_enabled and enable and not check:
            bucket.versioning_enabled = changed = True
            self.stdout.write(f"Turned on versioning for bucket {name}.")
        if not bucket.versioning_enabled:
            missing.append("versioning (turn it on, so stored files keep every version)")
        if not bucket.default_kms_key_name:
            missing.append("a customer-managed key (give the bucket a default Cloud KMS key)")
        cors = [dict(rule) for rule in bucket.cors]
        if not any(_same(rule, gcs_cors_rule()) for rule in cors):
            missing.append("CORS for browsers' uploads and reads")
            bucket.cors = [*(r for r in cors if not _iki_gcs_rule(r)), gcs_cors_rule()]
            changed = True
        rules = [dict(rule) for rule in bucket.lifecycle_rules]
        absent = [want for want in gcs_lifecycle_rules() if not any(_same(r, want) for r in rules)]
        if any(
            rule.get("action", {}).get("type") == "AbortIncompleteMultipartUpload"
            and rule.get("condition") == {"age": ABORT_DAYS}
            for rule in rules
        ):
            absent = [rule for rule in absent if rule["condition"]["age"] != ABORT_DAYS]
        if absent:
            missing.append("lifecycle rules for abandoned uploads")
            bucket.lifecycle_rules = [*rules, *absent]
            changed = True
        fixable = [m for m in missing if not m.startswith(("versioning", "a customer-managed"))]
        if check and missing:
            raise CommandError(f"Bucket {name} is missing: {'; '.join(missing)}.")
        if changed:
            bucket.patch()
        if not missing:
            self.stdout.write(f"Bucket {name} is ready for Iki.")
            return
        if fixable:
            self.stdout.write(f"Set up on bucket {name}: {', '.join(fixable)}.")
        if not bucket.versioning_enabled:
            self.stderr.write(
                f"Bucket {name} doesn't keep versions. Turn versioning on: Iki doesn't change "
                "a bucket's versioning itself."
            )
        if not bucket.default_kms_key_name:
            self.stderr.write(
                f"Bucket {name} has no customer-managed key. Give it a default Cloud KMS key: "
                "Iki doesn't change a bucket's encryption itself."
            )


def gcs_cors_rule() -> dict[str, Any]:
    """The CORS rule, as Cloud Storage's JSON API writes it. Its response headers are both
    the request headers it allows and the response headers pages may read."""
    return {
        "origin": origins(),
        "method": ["GET", "PUT"],
        "responseHeader": ["content-type", "range", "content-range"],
        "maxAgeSeconds": 3600,
    }


def _iki_gcs_rule(rule: dict[str, Any]) -> bool:
    """A rule Iki wrote before, for its own origins: Cloud Storage's rules have no IDs, and
    it applies the first that matches a request, so an older one would shadow the new."""
    return sorted(rule.get("origin") or []) == sorted(origins()) and set(
        rule.get("method") or []
    ) <= {"GET", "PUT"}


def gcs_lifecycle_rules() -> list[dict[str, Any]]:
    """Abort transfers under every Iki root. Only staging has a deletion rule."""
    prefix = storage.staging_key("").rstrip("/") + "/"
    when = {"age": STALE_DAYS, "matchesPrefix": [prefix]}
    return [
        {"action": {"type": "AbortIncompleteMultipartUpload"}, "condition": when},
        {"action": {"type": "Delete"}, "condition": when},
        {
            "action": {"type": "AbortIncompleteMultipartUpload"},
            "condition": {"age": ABORT_DAYS, "matchesPrefix": storage.multipart_prefixes()},
        },
    ]


def _get(read: Any) -> list[Any]:  # noqa: ANN401 - a call that may find no configuration
    try:
        return list(read())
    except storage.client().exceptions.ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code in (
            "NoSuchCORSConfiguration",
            "NoSuchLifecycleConfiguration",
            "NoSuchBucketPolicy",
        ):
            return []
        raise


def _same(found: dict[str, Any], wanted: dict[str, Any]) -> bool:
    """Whether the store's copy says what Iki asked for (stores may add defaults)."""
    for key, value in wanted.items():
        have = found.get(key)
        if isinstance(value, list) and isinstance(have, list):
            if sorted(map(str, have)) != sorted(map(str, value)):
                return False
        elif isinstance(value, dict) and isinstance(have, dict):
            if not _same(have, value):
                return False
        elif have != value:
            return False
    return True
