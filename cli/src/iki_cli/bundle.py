"""`iki bundle verify`: checks a bundle and its electronic signatures, offline.

A bundle (ADR 0096) carries its records' electronic signatures (ADR 0126). This reads it
as an importing deployment would, trusting nothing until its bytes and its signature
check out, then checks each signature against the bundle's own history: no deployment,
database or network is needed, so QA or an auditor can check one anywhere.

`iki bundle reconcile` compares the audit events a bundle carries with a lab's own copy
of its source's audit log stream, by event ID (ADR 0423), offline too.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from iki_cli import server_tools, transfer

#: The most a bundle may come to, uncompressed, when it's checked here.
LIMIT = 1024**4


def add_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    bundle = subparsers.add_parser(
        "bundle",
        help="Check a bundle of records exported from Iki.",
        description="Commands for bundles: records exported from a deployment.",
    )
    commands = bundle.add_subparsers(dest="bundle_command", metavar="COMMAND")
    verify = commands.add_parser(
        "verify",
        help="Check a bundle and its electronic signatures, offline.",
        description=(
            "Check a bundle: each member's SHA-256, and its signature by its deployment's "
            "key. Then check each electronic signature (21 CFR Part 11) it carries: signed "
            "by a key you trust, for its record and revision, and that the bundle's history "
            "of that revision holds what was signed, read through what was done to it since "
            "(migrations, imports), which a key you trust must vouch for too. Exits 0 only "
            "if everything checks out: "
            "the bundle is signed by a key given with --trust, and each signature is valid. "
            "With --key and no --trust, only its signatures are checked, so it exits 0 only "
            "if it carries some, and each is valid."
        ),
    )
    verify.add_argument("bundle", type=Path, help="The bundle: a .tar.gz exported from Iki.")
    verify.add_argument(
        "--trust",
        action="append",
        default=[],
        metavar="DEPLOYMENT=KEY",
        help=(
            "Trust KEY (ed25519:...) as DEPLOYMENT's bundle key, such as "
            "prod=ed25519:riAtz4... The keys that signed its signatures, which it lists, "
            "are then trusted too. Repeat for more."
        ),
    )
    verify.add_argument(
        "--key",
        action="append",
        default=[],
        metavar="KEY[=DEPLOYMENT]",
        help=(
            "Trust KEY for signatures, and for what was done to their records' history "
            "since, whatever the bundle lists: a deployment's signing key, from "
            "GET /api/v1/signing-keys there. Repeat for more."
        ),
    )
    verify.add_argument("--json", action="store_true", help="Print the result as JSON.")
    verify.set_defaults(handler=run_verify)

    reconcile = commands.add_parser(
        "reconcile",
        help="Reconcile your copy of the audit log stream with a bundle, offline.",
        description=(
            "Compare a copy of the source deployment's iki.audit log stream, as your SIEM or "
            "log archive kept it (one JSON object a line), with the audit events the bundle "
            "carries, by event ID (ADR 0423). Each event on both sides must have the same "
            "SHA-256, and each event the copy logged before the bundle read the database, "
            "within the bundle's scope, must be in the bundle. Exits 0 only if they "
            "reconcile and the bundle is signed by a key given with --trust."
        ),
    )
    reconcile.add_argument("bundle", type=Path, help="The bundle: a .tar.gz exported from Iki.")
    reconcile.add_argument(
        "copy", type=Path, help="Your copy of the log stream: a file of JSON lines."
    )
    reconcile.add_argument(
        "--trust",
        action="append",
        default=[],
        metavar="DEPLOYMENT=KEY",
        help="Trust KEY (ed25519:...) as DEPLOYMENT's bundle key. Repeat for more.",
    )
    reconcile.add_argument("--json", action="store_true", help="Print the result as JSON.")
    reconcile.set_defaults(handler=run_reconcile)

    export = commands.add_parser(
        "export",
        help="Export records of a project as a bundle, and download it.",
        description=(
            "Export picked records of a project, a collection's, or the whole project "
            "(ADR 0378), with their history, files and authors, as a signed bundle: Iki "
            "writes it, then this downloads it and checks its SHA-256. Needs the project's "
            "Admin role."
        ),
    )
    export.add_argument("project", help="The project's ID.")
    picked = export.add_mutually_exclusive_group(required=True)
    picked.add_argument(
        "--entity", action="append", default=[], metavar="HRID", help="A record. Repeat."
    )
    picked.add_argument("--collection", metavar="REF", help="A collection, by ID or HRID.")
    picked.add_argument(
        "--whole-project", action="store_true", help="Every record the project has now."
    )
    export.add_argument("--reason", required=True, help="Why: the bundle keeps it.")
    export.add_argument("--to", type=Path, default=Path(), help="Where to save it.")
    _common(export)
    export.set_defaults(handler=run_export)

    imported = commands.add_parser(
        "import",
        help="Upload a bundle into a project and show what importing it would do.",
        description=(
            "Upload a bundle into a project: Iki checks it and plans the import, changing "
            "nothing. Review the plan, then apply it with `iki bundle apply`, giving the "
            "plan's revision it printed. Needs an Org Admin who is the project's Admin."
        ),
    )
    imported.add_argument("bundle", type=Path, help="The bundle: a .tar.gz exported from Iki.")
    imported.add_argument("--project", required=True, help="The project's ID.")
    _common(imported)
    imported.set_defaults(handler=run_import)

    apply = commands.add_parser(
        "apply",
        help="Apply an import's plan, as you reviewed it.",
        description=(
            "Apply an import's plan, whole or nothing of it. If what it would do changed "
            "since the plan you reviewed, nothing is applied: review the new plan."
        ),
    )
    apply.add_argument("import_id", metavar="IMPORT", help="The import's ID.")
    apply.add_argument(
        "--planned-at",
        required=True,
        help="The plan's revision `iki bundle import` printed: what you reviewed.",
    )
    apply.add_argument("--reason", required=True, help="Why: the audit log keeps it.")
    _common(apply)
    apply.set_defaults(handler=run_apply)
    bundle.set_defaults(handler=lambda args: _help(bundle))


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", help="The Iki to call; IKI_URL or your sign-in otherwise.")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=3600,
        help="How long to wait for Iki, in seconds (default: an hour).",
    )


def run_export(args: argparse.Namespace, out: TextIO | None = None) -> int:
    from iki import IkiError

    out = out if out is not None else sys.stdout
    try:
        with transfer.client(args.url) as api:
            made = api.request(
                "POST",
                f"/projects/{args.project}/bundles",
                json={
                    "reason": args.reason,
                    **({"entities": args.entity} if args.entity else {}),
                    **({"collection": args.collection} if args.collection else {}),
                    **({"whole_project": True} if args.whole_project else {}),
                },
            )
            made = transfer.wait(
                lambda: api.request("GET", f"/bundles/{made['id']}"),
                lambda e: e["state"] not in ("queued", "writing"),
                timeout=args.timeout,
                what="Writing the bundle",
            )
            if made["state"] != "ready":
                raise transfer.Stop(f"The export {made['state']}: {made['error']}")
            saved = transfer.download(
                api,
                f"/bundles/{made['id']}/content",
                name=made["file_name"],
                sha256=made["sha256"],
                to=args.to,
                what=made["file_name"],
            )
    except (IkiError, transfer.Stop, OSError) as error:
        return transfer.failed("bundle export", error)
    if args.json:
        transfer.dump({**made, "saved_to": str(saved)}, out)
    else:
        print(f"Saved {saved} ({made['size']:,} bytes, SHA-256 {made['sha256']}).", file=out)
    return 0


def run_import(args: argparse.Namespace, out: TextIO | None = None) -> int:
    from iki import IkiError

    out = out if out is not None else sys.stdout
    try:
        with transfer.client(args.url) as api:
            made = api.request(
                "POST",
                f"/projects/{args.project}/imports",
                json={
                    "name": args.bundle.name,
                    "size": args.bundle.stat().st_size,
                    "sha256": transfer.sha256_of(args.bundle),
                },
            )
            transfer.send_archive(api, made, args.bundle)
            made = transfer.wait(
                lambda: api.request("GET", f"/imports/{made['id']}"),
                lambda m: m["state"] not in ("uploading", "scanning", "planning"),
                timeout=args.timeout,
                what="Planning the import",
            )
    except (IkiError, transfer.Stop, OSError) as error:
        return transfer.failed("bundle import", error)
    if args.json:
        transfer.dump(made, out)
        return 0 if made["state"] == "planned" else 1
    transfer.print_plan(made, out)
    if made["state"] == "planned" and made["plan"]["applicable"]:
        print(
            "\nReview it, then apply it:\n"
            f"  iki bundle apply {made['id']} --planned-at {made['planned_at']} "
            '--reason "..."',
            file=out,
        )
        return 0
    return 1


def run_apply(args: argparse.Namespace, out: TextIO | None = None) -> int:
    from iki import ApiError, IkiError

    out = out if out is not None else sys.stdout
    try:
        with transfer.client(args.url) as api:
            api.request(
                "POST",
                f"/imports/{args.import_id}/apply",
                json={"planned_at": args.planned_at, "reason": args.reason},
            )
            made = transfer.wait(
                lambda: api.request("GET", f"/imports/{args.import_id}"),
                lambda m: m["state"] != "applying",
                timeout=args.timeout,
                what="Applying the import",
            )
    except ApiError as error:
        if error.code == "stale_plan":
            sys.stderr.write(
                "iki bundle apply: the plan changed since you reviewed it, so nothing was "
                "applied. Review it again: iki bundle import shows it, or GET "
                f"/api/v1/imports/{args.import_id}.\n"
            )
            return 1
        return transfer.failed("bundle apply", error)
    except (IkiError, transfer.Stop) as error:
        return transfer.failed("bundle apply", error)
    if args.json:
        transfer.dump(made, out)
    else:
        transfer.print_plan(made, out)
    return 0 if made["state"] == "applied" else 1


def _help(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return 0


def _pairs(values: list[str], *, key_first: bool) -> dict[str, str] | None:
    out: dict[str, str] = {}
    for value in values:
        left, sep, right = value.partition("=")
        if key_first:
            key, name = left, right or "given"
        else:
            if not sep:
                return None
            name, key = left, right
        if not key.startswith("ed25519:") or not name:
            return None
        out[key] = name
    return out


def run_verify(
    args: argparse.Namespace, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    if not server_tools.available(err):
        return 1
    from iki_server.bundles import reading
    from iki_server.signatures import offline

    trusts = _pairs(args.trust, key_first=False)
    keys = _pairs(args.key, key_first=True)
    if trusts is None or keys is None:
        print("iki: give --trust as DEPLOYMENT=ed25519:KEY and --key as ed25519:KEY.", file=err)
        return 2
    by_deployment: dict[str, tuple[str, ...]] = {}
    for key, name in trusts.items():
        by_deployment[name] = (*by_deployment.get(name, ()), key)
    try:
        bundle = reading.read(args.bundle, by_deployment, limit=LIMIT)
        verified = offline.verify(bundle, keys)
    except (reading.BundleError, OSError) as error:
        print(f"iki: {args.bundle} doesn't check out: {error}", file=err)
        return 1
    with contextlib.closing(verified):
        return _report(args, bundle, verified, out, trusting=bool(trusts), keys=bool(keys))


def run_reconcile(
    args: argparse.Namespace, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    if not server_tools.available(err):
        return 1
    from iki_server.audit import reconcile
    from iki_server.bundles import reading

    trusts = _pairs(args.trust, key_first=False)
    if trusts is None:
        print("iki: give --trust as DEPLOYMENT=ed25519:KEY.", file=err)
        return 2
    by_deployment: dict[str, tuple[str, ...]] = {}
    for key, name in trusts.items():
        by_deployment[name] = (*by_deployment.get(name, ()), key)
    try:
        bundle = reading.read(args.bundle, by_deployment, limit=LIMIT)
        if "audit" not in bundle.manifest:
            print(
                f"iki: {args.bundle} doesn't say which audit events it carries: export it "
                "again from Iki.",
                file=err,
            )
            return 1
        report, elsewhere = reconcile.with_bundle(bundle, reconcile.read_copy(args.copy))
    except (reading.BundleError, OSError) as error:
        print(f"iki: {args.bundle} doesn't check out: {error}", file=err)
        return 1
    trusted = bundle.trusted_as is not None
    with contextlib.closing(report):
        if args.json:
            result = {
                "bundle": {
                    "id": bundle.manifest["id"],
                    "sha256": bundle.sha256,
                    "source": bundle.source,
                    "trusted": trusted,
                },
                "scope": bundle.manifest["audit"],
                "recorded_elsewhere": elsewhere,
                **reconcile.as_json(report),
            }
            json.dump(result, out, indent=2, ensure_ascii=False)
            out.write("\n")
        else:
            if trusted:
                print(f"The bundle checks out, signed by {bundle.source}'s key.", file=out)
            else:
                print(
                    f"The bundle's own bytes check out, but you don't trust {bundle.source}'s "
                    f"key {bundle.manifest['source']['key']}: give it with --trust "
                    f"{bundle.source}=KEY.",
                    file=out,
                )
            scope = bundle.manifest["audit"]
            print(
                f"It carries the audit events of its {scope['scope']} committed by "
                f"{scope['through']}"
                + (f", and {elsewhere} another deployment recorded" if elsewhere else "")
                + ".",
                file=out,
            )
            reconcile.write(report, out, against="the bundle")
        return 0 if trusted and report.reconciled else 1


def _report(
    args: argparse.Namespace,
    bundle: Any,  # noqa: ANN401 - a reading.Bundle
    verified: Sequence[Any],
    out: TextIO,
    *,
    trusting: bool,
    keys: bool,
) -> int:
    """What it found, a signature at a time: the verdicts are read back from disk."""
    verdict = _verdict(bundle, verified, trusting=trusting, keys=keys)
    if args.json:
        _write_json(_as_json(bundle, verdict), (_signature(v) for v in verified), out)
        return 0 if verdict.valid else 1
    source = bundle.source
    if bundle.trusted_as is None:
        print(
            f"The bundle's own bytes check out, but you don't trust {source}'s key "
            f"{bundle.manifest['source']['key']}: give it with --trust {source}=KEY, or give "
            "the keys that signed its signatures with --key.",
            file=out,
        )
    else:
        print(f"The bundle checks out, signed by {source}'s key.", file=out)
    if not verified:
        print("It carries no electronic signatures.", file=out)
    for v in verified:
        mark = "ok  " if v.valid else "FAIL"
        print(f"{mark} {v.hrid}: {v.manifestation} ({v.status})", file=out)
        for check in v.checks:
            if not check.ok:
                print(f"       {check.name}: {check.detail}", file=out)
    failed = sum(1 for v in verified if not v.valid)
    print(
        f"{len(verified)} signature{'s' * (len(verified) != 1)}, "
        + (f"{failed} failed." if failed else "all valid."),
        file=out,
    )
    if verdict.why:
        print(f"It doesn't check out: {verdict.why}", file=out)
    return 0 if verdict.valid else 1


@dataclass(frozen=True)
class Verdict:
    """Whether a bundle checks out, as far as what was given to trust says it can."""

    valid: bool
    #: What was checked: "bundle", the bundle as its deployment's, or "signatures", only
    #: its signatures, by the keys given with --key.
    scope: str
    #: Why it doesn't check out, beside any signature that failed.
    why: str = ""


def _verdict(bundle: Any, verified: Sequence[Any], *, trusting: bool, keys: bool) -> Verdict:  # noqa: ANN401
    """A bundle checks out when its key is one given with --trust and each signature is
    valid. With only --key, its signatures are all that's checked: then it needs some."""
    signatures = all(v.valid for v in verified)
    if bundle.trusted_as is not None:
        return Verdict(signatures, "bundle")
    source = bundle.source
    if trusting:
        return Verdict(
            False,
            "bundle",
            f"it's signed by {bundle.manifest['source']['key']}, which isn't a key you gave "
            f"for {source} with --trust.",
        )
    if not keys:
        return Verdict(
            False, "bundle", f"nothing it holds is trusted: give {source}'s key with --trust."
        )
    if not verified:
        return Verdict(
            False,
            "signatures",
            "only its signatures can be checked by the keys given with --key, and it carries "
            f"none: give {source}'s key with --trust to check the rest.",
        )
    return Verdict(signatures, "signatures")


def _as_json(bundle: Any, verdict: Verdict) -> dict[str, Any]:  # noqa: ANN401
    """The report's fields but its signatures, which :func:`_write_json` adds."""
    return {
        "bundle": {
            "id": bundle.manifest["id"],
            "sha256": bundle.sha256,
            "source": bundle.source,
            "trusted": bundle.trusted_as is not None,
        },
        "valid": verdict.valid,
        "checked": verdict.scope,
        **({"why": verdict.why} if verdict.why else {}),
    }


def _signature(v: Any) -> dict[str, Any]:  # noqa: ANN401 - an offline.Verified
    return {
        "id": v.id,
        "record": v.record,
        "hrid": v.hrid,
        "manifestation": v.manifestation,
        "status": v.status,
        "valid": v.valid,
        "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in v.checks],
    }


def _write_json(report: dict[str, Any], signatures: Iterable[dict[str, Any]], out: TextIO) -> None:
    """``report`` with its ``signatures`` last, as ``json.dump(..., indent=2)`` writes it,
    one signature at a time."""
    head = json.dumps({**report, "signatures": []}, indent=2, ensure_ascii=False)
    assert head.endswith('"signatures": []\n}')  # noqa: S101 - json.dumps's layout
    out.write(head[: -len("[]\n}")])
    first = True
    for signature in signatures:
        text = json.dumps(signature, indent=2, ensure_ascii=False).replace("\n", "\n    ")
        out.write(("[\n    " if first else ",\n    ") + text)
        first = False
    out.write("[]\n}\n" if first else "\n  ]\n}\n")
