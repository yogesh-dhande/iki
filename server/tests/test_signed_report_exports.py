"""A portable report follows the signatures of its final review cycle."""

import hashlib
import json
import shutil
from html import unescape
from pathlib import Path
from typing import Any

from api_client import Api, problem
from frozen_formats import FIRST, shape
from org_world import build_world
from test_plugin_migrations import build, database, django, made, migrate, sync
from test_signatures import past_the_triggers, ready, signed
from test_states import roles

from iki_server.audit.models import AuditEvent
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.org.models import Project, ProjectRole
from iki_server.signatures import signing_keys
from iki_server.signatures.models import Signature
from iki_spec.bundles import proof

__all__ = ["database"]

FIXTURE = Path(__file__).parents[2] / "spec" / "tests" / "data" / "signed_report"
PLUGIN = "acme/signed_reports"
TYPE = f"{PLUGIN}.SignedReport"


def test_report_exports_are_audited_and_carry_the_verified_issuance(
    tmp_path: Path, database: str
) -> None:
    plugins = tmp_path / "plugins"
    shutil.copytree(FIXTURE, plugins / FIXTURE.name)
    made(FIXTURE.name, "--no-input", cwd=plugins)
    installed = build(plugins, FIXTURE.name)
    migrate(installed, database)
    sync(installed, database)
    checked = django(
        installed,
        database,
        "-c",
        "import django; django.setup(); from test_signed_report_exports import exercise_exports; "
        "exercise_exports()",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def exercise_exports() -> None:
    lab = build_world()
    ready(lab)
    roles(
        lab,
        editor=(f"{PLUGIN}.analyst",),
        admin=(f"{PLUGIN}.reviewer",),
        viewer=(f"{PLUGIN}.qa",),
    )
    editor = Api(lab.browser("editor"))
    reader = Api(lab.browser("viewer"))
    shown = reader.get(f"/entity-types/{TYPE}").json()
    assert shown["exports"][0]["issued"] == ["issued"]
    elsewhere = Project.objects.create(team=lab.team, name="Source reports")
    elsewhere.memberships.create(user=lab.users["editor"], role=ProjectRole.EDITOR)
    grant = elsewhere.memberships.create(user=lab.users["viewer"], role=ProjectRole.VIEWER)
    source = services.create(
        lab.users["editor"], TYPE, elsewhere, {"report": {"title": "Source report"}}
    ).entity
    assert isinstance(source, Entity)
    drafts = Project.objects.create(team=lab.team, name="Draft sources")
    drafts.memberships.create(user=lab.users["editor"], role=ProjectRole.EDITOR)
    draft_source = services.create(
        lab.users["editor"], TYPE, drafts, {"report": {"title": "Draft source"}}
    ).entity
    made = editor.post(
        "/entities",
        {
            "type": TYPE,
            "project": str(lab.project.pk),
            "values": {"report": {"value": 1}, "source": str(draft_source.pk)},
        },
    )
    assert made.status_code == 201, made.content
    report = made.json()
    ref = report["id"]
    export = f"/entities/{ref}/export"
    problem(reader.get(export, format="signed-report-json"), 404, "report_not_issued")

    old = signed(lab, "editor", ref, "submitted", field="review")
    signed(
        lab,
        "editor",
        ref,
        "recorded",
        field="review",
        reason="Reopen the report to correct a transcription error",
    )
    changed = editor.patch(
        f"/entities/{ref}",
        {
            "values": {
                "report": {
                    "title": "Final report",
                    "value": 2,
                    "note": "<script>alert(1)</script>",
                },
                "source": str(source.pk),
            },
            "reason": "Correct a transcription error",
        },
        headers={"If-Match": '"3"'},
    )
    assert changed.status_code == 200, changed.content
    assert changed.json()["values"]["review"] == "recorded"
    signed(lab, "editor", ref, "submitted", field="review")
    signed(lab, "admin", ref, "reviewed", field="review")
    issued = signed(lab, "viewer", ref, "issued", field="review")

    response = reader.get(export, format="signed-report-json")
    assert response.status_code == 200, response.content
    assert str(draft_source.pk).encode() not in response.content
    packet = response.json()
    assert packet["format"] == "iki/signed-report/v1"
    assert packet["record"]["hrid"] == report["hrid"]
    assert packet["report"] == changed.json()["values"]["report"]
    assert packet["record"]["issued_revision"] == 7
    assert (
        response["Content-Disposition"]
        == f'attachment; filename="{report["hrid"]} (revision 7).json"'
    )
    assert "no-store" in response["Cache-Control"]
    assert reader.get(export, format="signed-report-json", revision=7).content == response.content
    problem(reader.get(export, format="signed-report-json", revision=2), 404, "report_not_issued")

    signatures = packet["signatures"]
    assert [p["carried_by"] for p in signatures] == [5, 6, 7]
    documents = [json.loads(p["document"]) for p in signatures]
    assert [d["change"]["to"] for d in documents] == ["submitted", "reviewed", "issued"]
    assert documents[-1]["id"] == str(issued.signature_id)
    assert str(old.signature_id) not in [d["id"] for d in documents]
    trusted = signing_keys.trusted()
    for document, signed_proof in zip(documents, signatures, strict=True):
        assert all(
            check.ok
            for check in proof.check_document(
                signed_proof["document"], proof.unb64(signed_proof["signature"]), trusted
            )
        )
        assert proof.check_content(document, signed_proof["content"]).ok
        assert json.loads(signed_proof["content"])["values"]["report"] == packet["report"]

    printable = reader.get(export, format="signed-report-html")
    assert printable.status_code == 200, printable.content
    assert printable["Content-Disposition"].endswith('.html"')
    html = printable.content.decode()
    assert "<h1>Final report</h1>" in html
    assert all(p["manifestation"] in html for p in signatures)
    assert "<script>" not in html and "&lt;script&gt;" in html
    events = AuditEvent.objects.filter(action="entity.exported", target_id=ref)
    assert events.count() == 3
    assert {e.data["sha256"] for e in events} == {
        hashlib.sha256(response.content).hexdigest(),
        hashlib.sha256(printable.content).hexdigest(),
    }
    assert all(e.actor == lab.users["viewer"] for e in events)
    problem(Api(lab.browser("outsider")).get(export, format="signed-report-json"), 404, "not_found")

    grant.delete()
    for fmt in ("signed-report-json", "signed-report-html"):
        body = problem(reader.get(export, format=fmt), 404, "report_not_issued")
        assert str(source.pk) not in str(body) and source.hrid not in str(body)
    assert events.count() == 3
    elsewhere.memberships.create(user=lab.users["viewer"], role=ProjectRole.VIEWER)

    assert issued.signature_id is not None
    with past_the_triggers():
        Signature.objects.filter(pk=issued.signature_id).update(signature=b"corrupted")
    problem(reader.get(export, format="signed-report-json"), 404, "report_not_issued")
    assert events.count() == 3


def test_an_issued_report_still_exports_after_its_fields_are_renamed(
    tmp_path: Path, database: str
) -> None:
    """A plugin's migration renames the report and its review field after issuance (ADR
    0148). The revisions that issued it keep the names they were written with, and what was
    signed holds the old names: the export reads both through the renames, as verifying the
    signatures does."""
    plugins = tmp_path / "plugins"
    plugin = plugins / FIXTURE.name
    shutil.copytree(FIXTURE, plugin)
    made(FIXTURE.name, "--no-input", cwd=plugins)
    installed = build(plugins, FIXTURE.name)
    migrate(installed, database)
    sync(installed, database)
    issued = django(
        installed,
        database,
        "-c",
        "import django; django.setup(); from test_signed_report_exports import issue_one; "
        "issue_one()",
    )
    assert issued.returncode == 0, issued.stdout + issued.stderr
    before = json.loads(issued.stdout.strip().splitlines()[-1])

    manifest = plugin / "types" / "signed_report.yaml"
    manifest.write_text(
        manifest.read_text()
        .replace("schema_version: 1", "schema_version: 2")
        .replace("  report: { type: json", "  findings: { type: json")
        .replace("  review:\n", "  approval:\n")
        .replace("report: report, review: review", "report: findings, review: approval")
    )
    (plugin / "plugin.yaml").write_text(
        (plugin / "plugin.yaml").read_text().replace("1.0.0", "1.1.0")
    )
    made(FIXTURE.name, "--name", "rename", cwd=plugins, answers="y\ny\n")
    installed = build(plugins, FIXTURE.name)
    migrate(installed, database)
    sync(installed, database)
    after = django(
        installed,
        database,
        "-c",
        "import django; django.setup(); from test_signed_report_exports import exported_now; "
        "exported_now()",
    )
    assert after.returncode == 0, after.stdout + after.stderr
    *_, line, printable, anchors = after.stdout.strip().splitlines()
    packet, trusted = json.loads(line), json.loads(anchors)
    assert shape(packet) == shape(json.loads((FIRST / "report.json").read_bytes()))
    # The printable copy carries the same proofs.
    assert json.loads(printable) == packet
    assert packet["report_field"] == "findings"
    assert packet["report"] == before["report"] == {"title": "Potency", "ec50_nm": 12.5}
    assert packet["record"] == before["record"]
    proved = ("manifestation", "carried_by", "key", "signature", "document", "content")
    assert [{k: p[k] for k in proved} for p in packet["signatures"]] == [
        {k: p[k] for k in proved} for p in before["signatures"]
    ]
    assert [p["report_field"] for p in before["signatures"]] == ["report"] * 3
    assert [p["since"] for p in before["signatures"]] == [None] * 3
    # Each proof names the report field as it signed it, and carries the rename since.
    assert [p["report_field"] for p in packet["signatures"]] == ["report"] * 3
    assert all(p["since"] for p in packet["signatures"])
    assert {k["key"] for k in packet["signing_keys"]} <= set(trusted)
    assert all(k["deployment"] == trusted[k["key"]] for k in packet["signing_keys"])

    # The file alone verifies, with the keys its recipient trusts.
    assert verified(packet, trusted) == [True] * 3
    # Without what was done since, the signed values hold no `findings`.
    absent = {**packet, "signatures": [{**p, "since": None} for p in packet["signatures"]]}
    assert verified(absent, trusted) == [False] * 3
    # Another signature's read-through, or one no trusted key vouches for, explains nothing.
    first, second, third = packet["signatures"]
    swapped = {**packet, "signatures": [{**first, "since": second["since"]}, second, third]}
    assert verified(swapped, trusted) == [False, True, True]
    assert (
        verified(packet, {k: v for k, v in trusted.items() if k != first["since"]["key"]})
        == [False] * 3
    )


def verified(packet: dict[str, Any], trusted: dict[str, str]) -> list[bool]:
    """Whether each proof verifies from the file alone, as ADR 0171's recipient checks it:
    the document with a trusted key, the content with its hash, and the report through
    what was done since, vouched for by a trusted key."""
    out = []
    for item in packet["signatures"]:
        document = json.loads(item["document"])
        ok = all(
            c.ok
            for c in proof.check_document(item["document"], proof.unb64(item["signature"]), trusted)
        )
        ok = ok and proof.check_content(document, item["content"]).ok
        signed = json.loads(item["content"])
        of = {
            "id": document["id"],
            "record": packet["record"]["id"],
            "revision": signed["revision"],
        }
        try:
            changes = proof.vouched(item["since"], of, trusted)
        except proof.Unexplained:
            out.append(False)
            continue
        now = proof.migrated(signed, changes)["values"]
        out.append(
            ok
            and item["report_field"] in signed["values"]
            and proof.canonical(now.get(packet["report_field"]))
            == proof.canonical(packet["report"])
        )
    return out


def issue_one() -> None:
    """A report signed through submitted, reviewed and issued; prints its JSON export."""
    lab = build_world()
    ready(lab)
    roles(
        lab,
        editor=(f"{PLUGIN}.analyst",),
        admin=(f"{PLUGIN}.reviewer",),
        viewer=(f"{PLUGIN}.qa",),
    )
    editor = Api(lab.browser("editor"))
    made = editor.post(
        "/entities",
        {
            "type": TYPE,
            "project": str(lab.project.pk),
            "values": {"report": {"title": "Potency", "ec50_nm": 12.5}},
        },
    )
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    signed(lab, "editor", ref, "submitted", field="review")
    signed(lab, "admin", ref, "reviewed", field="review")
    signed(lab, "viewer", ref, "issued", field="review")
    response = Api(lab.browser("viewer")).get(
        f"/entities/{ref}/export", format="signed-report-json"
    )
    assert response.status_code == 200, response.content
    print(response.content.decode().replace("\n", ""))  # noqa: T201 - read by the test


def exported_now() -> None:
    """The issued report's JSON export, as its QA reads it now; printed."""
    from iki_server.accounts.models import User
    from iki_server.entities import exports

    record = Entity.objects.get(type=TYPE)
    qa = User.objects.get(email="viewer@example.com")
    downloaded = exports.export(qa, record, "signed-report-json", None)
    # The same issuance writes the same file each time.
    assert exports.export(qa, record, "signed-report-json", None).content == downloaded.content
    printable = exports.export(qa, record, "signed-report-html", None).content.decode()
    proofs = printable.split("<pre>", 1)[1].split("</pre>", 1)[0]
    print(downloaded.content.decode().replace("\n", ""))  # noqa: T201 - read by the test
    print(json.dumps(json.loads(unescape(proofs))))  # noqa: T201 - read by the test
    print(json.dumps(signing_keys.trusted()))  # noqa: T201 - read by the test


def test_read_the_frozen_report_after_the_field_rename() -> None:
    from iki_server.entities import signed_reports

    raw = (FIRST / "report.json").read_bytes()
    packet = json.loads(raw)
    trusted = json.loads((FIRST / "trust.json").read_bytes())["report"]
    assert verified(packet, trusted) == [True] * 3
    # The server does not import reports. Its printable reader must still present
    # the frozen evidence and its JSON writer must preserve the download exactly.
    assert signed_reports.json_file(packet) == raw
    html = signed_reports.html_file(packet).decode()
    assert json.loads(unescape(html.split("<pre>", 1)[1].split("</pre>", 1)[0])) == packet
