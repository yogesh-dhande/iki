"""Bundles: a project's entities, with their history, files and authors, signed (ADR 0096)."""

import gzip
import hashlib
import io
import json
import re
import tarfile
import threading
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import bundle_archives
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import ProgrammingError, connection, connections, transaction
from django.test import override_settings
from django.utils import timezone
from scan_fixtures import clean_blob

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, members, signing
from iki_server.bundles.models import BundleKey
from iki_server.core import identity
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.files.models import File
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Team
from iki_spec.bundles import keys, reading

pytestmark = pytest.mark.django_db

#: The test settings' signing key's public key.
TEST_KEY = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"
TRUSTED = {"test": (TEST_KEY,)}
LIMIT = 1024**3
PDB = b"HEADER    KINASE\nATOM      1  N   MET A   1\n"


def person(email: str) -> User:
    return User.objects.create_user(email=email, name=email.split("@")[0].title())


def stored(project: Project, data: bytes, name: str = "1abc.pdb") -> File:
    sha = hashlib.sha256(data).hexdigest()
    key = storage.blob_key(sha)
    storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=data)
    blob = clean_blob(sha256=sha, size=len(data), storage_uri=storage.uri(key))
    return File.objects.create(blob=blob, name=name, media_type="chemical/x-pdb", project=project)


@pytest.fixture
def lab(s3: Any) -> dict[str, Any]:
    team = Team.objects.create(name="Structural biology")
    kinases = Project.objects.create(team=team, name="Kinases")
    shared = Project.objects.create(team=team, name="Shared")
    alice, bob = person("alice@example.org"), person("bob@example.org")
    ProjectMembership.objects.create(project=kinases, user=alice, role=ProjectRole.ADMIN)
    ProjectMembership.objects.create(project=kinases, user=bob, role=ProjectRole.EDITOR)
    ProjectMembership.objects.create(project=shared, user=alice, role=ProjectRole.EDITOR)
    # Another project's record of a type without an identity, which a reference may name
    # (one of a type with an identity names a registry entry the project has: ADR 0115).
    elsewhere = services.create(
        alice,
        "acme/protein.ProteinStructure",
        shared,
        {"structure": str(stored(shared, PDB + b"END\n", "2xyz.pdb").pk), "method": "xray"},
    ).entity
    earlier = services.create(
        alice, "acme/protein.Protein", kinases, {"sequence": "MKA", "name": "Earlier"}
    ).entity
    kinase = services.create(
        bob,
        "acme/protein.Protein",
        kinases,
        {"sequence": "MKT", "name": "ABL1", "source": str(earlier.pk)},
        reason="From the LIMS",
    ).entity
    kinase = Entity.objects.get(pk=kinase.pk)
    services.update(alice, kinase, {"source": str(elsewhere.pk)}, expected_revision=1)
    pdb = stored(kinases, PDB)
    structure = services.create(
        alice,
        "acme/protein.ProteinStructure",
        kinases,
        {"structure": str(pdb.pk), "method": "xray", "chains": [str(kinase.pk)]},
    ).entity
    structure = Entity.objects.get(pk=structure.pk)
    services.update(bob, structure, {"method": "nmr"}, expected_revision=1, reason="Re-solved")
    return {
        "kinases": kinases,
        "alice": alice,
        "bob": bob,
        "kinase": Entity.objects.get(pk=kinase.pk),
        "earlier": earlier,
        "elsewhere": elsewhere,
        "structure": Entity.objects.get(pk=structure.pk),
        "pdb": pdb,
    }


def exported(lab: dict[str, Any], tmp_path: Path, **kwargs: Any) -> tuple[export.Exported, Path]:
    out = tmp_path / "bundle.tar.gz"
    made = export.write(
        lab["kinases"],
        [lab["structure"]],
        out,
        by=kwargs.pop("by", lab["alice"]),
        reason=kwargs.pop("reason", "Validated structures, for production"),
        selection=f"{lab['structure'].hrid} and what it refers to",
    )
    return made, out


def test_manifest_and_total_limits_include_the_last_byte(
    lab: dict[str, Any], tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hold the manifest (including its timestamp) fixed across all three writes.
    signing = keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY)
    paths, blobs, manifest, _, _ = export._collect(
        lab["kinases"],
        [lab["structure"]],
        lab["alice"],
        "Résumé",
        "Structures",
        signing,
        timezone.now(),
        uuid4(),
        tmp_path,
        identity.current(),
    )
    out = tmp_path / "measured.tar.gz"
    export._archive(out, tmp_path, paths, manifest, signing, blobs=blobs)
    with tarfile.open(out) as archive:
        total = sum(member.size for member in archive)
        manifest_size = archive.getmember("bundle.json").size
    monkeypatch.setattr(reading, "MANIFEST_LIMIT", manifest_size)
    settings.IKI_BUNDLE_MAX_BYTES = total
    exact = tmp_path / "exact.tar.gz"
    export._archive(exact, tmp_path, paths, manifest, signing, blobs=blobs)
    assert reading.read(exact, TRUSTED, limit=total).trusted_as == "test"

    over = tmp_path / "over.tar.gz"
    settings.IKI_BUNDLE_MAX_BYTES = total - 1
    with pytest.raises(export.ExportError, match="IKI_BUNDLE_MAX_BYTES"):
        export._archive(over, tmp_path, paths, manifest, signing, blobs=blobs)
    assert not over.exists()

    settings.IKI_BUNDLE_MAX_BYTES = total
    monkeypatch.setattr(reading, "MANIFEST_LIMIT", manifest_size - 1)
    with pytest.raises(export.ExportError, match=r"bundle\.json for Kinases") as failure:
        export._archive(over, tmp_path, paths, manifest, signing, blobs=blobs)
    assert manifest["id"] in str(failure.value)
    assert not over.exists()


def test_a_bundles_members_count_against_its_limit_as_they_are_written(
    lab: dict[str, Any], tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing a bundle takes at most twice its limit of the task runner's scratch volume
    (ADR 0431): its members stop at the limit as they're written, before its archive."""
    exported(lab, tmp_path)
    with tarfile.open(tmp_path / "bundle.tar.gz") as written:
        members = sum(
            m.size for m in written if m.name.endswith(".ndjson") and m.name != reading.CONTENTS
        )
    archived: list[Path] = []

    def archive(out: Path, *args: Any, **kwargs: Any) -> None:
        archived.append(out)
        out.write_bytes(b"")

    monkeypatch.setattr(export, "_archive", archive)
    settings.IKI_BUNDLE_MAX_BYTES = members // 2
    with pytest.raises(export.ExportError, match="IKI_BUNDLE_MAX_BYTES") as failure:
        exported(lab, tmp_path)
    assert str(failure.value).startswith("It would come to ")
    assert not archived
    # Each write counts its own: the one refused leaves the next its whole limit.
    assert export._spooled.get() is None
    settings.IKI_BUNDLE_MAX_BYTES = members * 2
    exported(lab, tmp_path)
    assert len(archived) == 1


def test_bundle_json_stays_the_same_size_however_many_files_go(
    lab: dict[str, Any], tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each file's bytes are listed in contents.ndjson, not bundle.json (ADR 0397): a bundle
    of 2,000 files is written and read with bundle.json held to the size it has with one,
    but for the digits of contents.ndjson's size, which a listing of them in bundle.json
    would take far past."""
    signing = keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY)
    paths, blobs, manifest, _, _ = export._collect(
        lab["kinases"],
        [lab["structure"]],
        lab["alice"],
        "Moving the structures",
        "Structures",
        signing,
        timezone.now(),
        uuid4(),
        tmp_path,
        identity.current(),
    )
    one = tmp_path / "one.tar.gz"
    export._archive(one, tmp_path, paths, manifest, signing, blobs=blobs)
    with tarfile.open(one) as archive:
        manifest_size = archive.getmember("bundle.json").size
    many = list(blobs)
    for n in range(2000):
        data = PDB + f"REMARK   {n}\n".encode()
        sha = hashlib.sha256(data).hexdigest()
        storage.client().put_object(Bucket=storage.bucket(), Key=storage.blob_key(sha), Body=data)
        many.append(
            clean_blob(sha256=sha, size=len(data), storage_uri=storage.uri(storage.blob_key(sha)))
        )
    listing = [
        {"path": f"blobs/sha256/{b.sha256}", "sha256": b.sha256, "size": b.size} for b in many
    ]
    # contents.ndjson's size is a number in bundle.json: a digit more for ten times as much.
    limit = manifest_size + 4
    assert len(json.dumps(listing, indent=2)) > 50 * limit

    monkeypatch.setattr(reading, "MANIFEST_LIMIT", limit)
    out = tmp_path / "many.tar.gz"
    export._archive(out, tmp_path, paths, manifest, signing, blobs=many)
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    assert manifest_size < len(bundle.manifest_bytes) <= limit
    assert [m["path"] for m in bundle.contents()] == sorted(
        f"blobs/sha256/{b.sha256}" for b in many
    )
    read = {sha: b"".join(chunks) for sha, chunks in bundle.blobs({b.sha256 for b in many})}
    assert read.keys() == {b.sha256 for b in many}
    assert read[many[-1].sha256].endswith(b"REMARK   1999\n")

    # Tampering with the listing, or with a file it lists, is still found.
    changed = tmp_path / "changed.tar.gz"
    last = f"blobs/sha256/{max(b.sha256 for b in many)}"
    rewrite(out, changed, lambda n, d: [(n, d + b"!" if n == last else d)])
    assert refused(changed) == f"{last} isn't what contents.ndjson says: it was changed."
    rewrite(
        out,
        changed,
        lambda n, d: [(n, d.replace(b'"size":', b'"size":1', 1) if n == "contents.ndjson" else d)],
    )
    assert refused(changed) == "contents.ndjson isn't what its bundle.json says: it was changed."


def test_each_revision_is_a_line_of_its_own(
    lab: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record's history is a line per revision (ADR 0397): one with more history than a
    line may hold goes and reads whole, and only a single revision over the limit is
    refused, naming the record and the revision."""
    structure = lab["structure"]
    for number in range(2, 14):
        services.update(
            lab["alice"],
            Entity.objects.get(pk=structure.pk),
            {"method": "nmr" if number % 2 else "xray"},
            expected_revision=number,
            reason=f"Re-refined, pass {number}: " + "x" * 1000,
        )
    monkeypatch.setattr(reading, "LINE_LIMIT", 4096)
    _, out = exported(lab, tmp_path)
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    (s,) = [e for e in bundle.records("entities.ndjson") if e["hrid"] == structure.hrid]
    assert [r["number"] for r in s["revisions"]] == list(range(1, 15))
    assert len(export._line(s)) > reading.LINE_LIMIT
    lines = [h for h in bundle.lines("entity-history.ndjson") if h["record"] == str(structure.pk)]
    assert [h["revision"]["number"] for h in lines] == list(range(1, 15))
    methods = [t["values"]["method"] for h in lines for t in h["tables"] if "method" in t["values"]]
    assert methods[-1] == "nmr"

    services.update(
        lab["alice"],
        Entity.objects.get(pk=structure.pk),
        {"method": "xray"},
        expected_revision=14,
        reason="x" * 5000,
    )
    with pytest.raises(export.ExportError) as failure:
        exported(lab, tmp_path)
    assert re.match(
        rf"Line \d+ of entity-history\.ndjson for {structure.hrid}, revision 15 would be ",
        str(failure.value),
    )


@pytest.mark.parametrize(
    ("member", "identity_field"),
    [("entities.ndjson", "hrid"), ("inspection.ndjson", "record"), ("edits.ndjson", "entity")],
)
def test_line_limit_counts_utf8_and_the_newline_per_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, member: str, identity_field: str
) -> None:
    row = {identity_field: "REC-1", "note": "µ"}
    line = ('{"' + identity_field + '":"REC-1","note":"µ"}\n').encode()
    monkeypatch.setattr(reading, "LINE_LIMIT", len(line))
    path = tmp_path / member
    written, count = export._write_counted(path, member, [row, row])
    assert (count, written["size"]) == (2, 2 * len(line))
    assert list(reading._split(io.BytesIO(path.read_bytes()), member)) == [line, line]

    over = {identity_field: "REC-2", "note": "µ!"}
    with pytest.raises(export.ExportError) as failure:
        export._write_counted(path, member, [row, over])
    assert f"Line 2 of {member} for REC-2" in str(failure.value)
    assert "µ!" not in str(failure.value)
    assert path.read_bytes() == line


def test_a_bundle_carries_entities_with_their_history_files_and_authors(
    lab: dict[str, Any], tmp_path: Path
) -> None:
    made, out = exported(lab, tmp_path)
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    assert bundle.trusted_as == "test"
    assert bundle.sha256 == made.sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    m = bundle.manifest
    assert m["source"] == {
        "deployment": "test",
        # Which deployment it is, which every personal install's name doesn't tell (ADR 0380).
        "deployment_id": identity.deployment_id(),
        "label": identity.label(),
        "url": m["source"]["url"],
        "iki": m["source"]["iki"],
        "key": TEST_KEY,
    }
    assert m["exported_by"]["email"] == "alice@example.org"
    assert m["reason"] == "Validated structures, for production"
    assert m["project"]["name"] == "Kinases"
    # The structure, and the protein its chains name now; the others only as references.
    # And the protein's registry entry (ADR 0115), which its record is of.
    # And each optional member's lines (ADR 0378): these records have no amount, comment
    # or audit event.
    optional = {member.name for member in members.registered()}
    assert all(m["counts"][name] == 0 for name in optional)
    assert {k: n for k, n in m["counts"].items() if k not in optional} == {
        # What their values mean (ADR 0415): the protein's type and the structure's.
        "types": 2,
        "entities": 2,
        "entries": 1,
        "revisions": 4,
        "files": 1,
        "outside": 2,
        "runs": 0,
        "signatures": 0,
    }
    assert made.counts == m["counts"]
    plugins = {p["name"]: p for p in m["plugins"]}
    protein = plugins["acme/protein"]["types"]["acme/protein.Protein"]
    assert protein["schema_version"] == 3
    assert protein["units"]["temperature_optimum"] == "Cel"
    assert "acme/dna.Sequence" in plugins["acme/dna"]["types"]
    assert plugins["acme/prediction"]["extensions"] == {
        "acme/protein.Protein": {"units": {}},
        "acme/protein.ProteinStructure": {"units": {}},
    }

    entities = {e["hrid"]: e for e in bundle.records("entities.ndjson")}
    kinase, structure = lab["kinase"], lab["structure"]
    assert set(entities) == {kinase.hrid, structure.hrid}
    k = entities[kinase.hrid]
    assert [(r["number"], r["kind"], r["reason"]) for r in k["revisions"]] == [
        (1, "created", "From the LIMS"),
        (2, "edited", ""),
    ]
    people = {p["id"]: p["email"] for p in bundle.lines("people.ndjson")}
    assert [people[r["user"]] for r in k["revisions"]] == ["bob@example.org", "alice@example.org"]
    assert people[k["created_by"]] == "bob@example.org"
    own = [h for h in k["history"] if h["table"] == "acme/protein.Protein"]
    assert [(h["revision"], h["values"]["source"]) for h in own] == [
        (1, str(lab["earlier"].entry_id)),
        (2, str(lab["elsewhere"].pk)),
    ]
    assert any(
        h["table"] == "iki/core.Sequence" and h["values"]["name"] == "ABL1" for h in k["history"]
    )
    s = entities[structure.hrid]
    values = [h["values"] for h in s["history"] if h["table"] == "acme/protein.ProteinStructure"]
    assert [v["method"] for v in values] == ["xray", "nmr"]
    assert values[0]["chains"] == [str(kinase.entry_id)]
    assert values[0]["structure"] == str(lab["pdb"].pk)

    (pdb,) = bundle.lines("files.ndjson")
    assert pdb["id"] == str(lab["pdb"].pk)
    assert pdb["registered"] is None
    ((sha, chunks),) = bundle.blobs({pdb["sha256"]})
    assert (sha, b"".join(chunks)) == (pdb["sha256"], PDB)

    outside = {o["id"]: o for o in bundle.lines("outside.ndjson")}
    assert outside[str(lab["elsewhere"].pk)] == {
        "id": str(lab["elsewhere"].pk),
        "kind": "record",
        "hrid": lab["elsewhere"].hrid,
        "name": None,
        "type": "acme/protein.ProteinStructure",
        "revision": lab["elsewhere"].revision,
        "why": "another-project",
    }
    # Only the kinase's first revision referred to it.
    assert outside[str(lab["earlier"].entry_id)]["why"] == "history"

    event = AuditEvent.objects.get(action="bundle.exported")
    assert event.actor_id == lab["alice"].pk
    assert event.project_id == lab["kinases"].pk
    assert event.data["sha256"] == made.sha256
    assert event.data["key"] == TEST_KEY
    assert event.data["reason"] == "Validated structures, for production"
    assert event.data["entities"] == 2


@pytest.mark.django_db(transaction=True)
def test_an_edit_while_it_exports_isnt_half_in_the_bundle(
    lab: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bundle is the database at one moment: an edit committed after the export read
    the structure's history, and before it read its revisions, isn't in it at all, so an
    import can't show revision 3 with revision 2's values."""
    structure = lab["structure"]
    found = export._find

    def edited_meanwhile(*args: Any) -> Any:
        read = found(*args)

        def edit() -> None:
            try:
                services.update(
                    lab["alice"],
                    Entity.objects.get(pk=structure.pk),
                    {"method": "xray"},
                    expected_revision=2,
                    reason="Back to the crystal structure",
                )
            finally:
                connection.close()

        editor = threading.Thread(target=edit)
        editor.start()
        editor.join()
        return read

    monkeypatch.setattr(export, "_find", edited_meanwhile)
    _made, out = exported(lab, tmp_path)

    assert Entity.objects.get(pk=structure.pk).revision == 3
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    (s,) = [e for e in bundle.records("entities.ndjson") if e["hrid"] == structure.hrid]
    assert [r["number"] for r in s["revisions"]] == [1, 2]
    values = [h for h in s["history"] if h["table"] == "acme/protein.ProteinStructure"]
    assert [(h["revision"], h["values"]["method"]) for h in values] == [(1, "xray"), (2, "nmr")]


def test_a_bundle_with_a_reference_the_exporter_cannot_read_is_refused(
    lab: dict[str, Any], tmp_path: Path
) -> None:
    ProjectMembership.objects.filter(
        project=lab["elsewhere"].owner_project,
        user=lab["alice"],
    ).delete()
    with pytest.raises(export.ExportError, match="refers to a record you can't read") as refused:
        exported(lab, tmp_path)
    assert str(lab["elsewhere"].pk) not in str(refused.value)
    assert lab["elsewhere"].hrid not in str(refused.value)
    assert not (tmp_path / "bundle.tar.gz").exists()


def test_only_a_project_admin_exports_with_a_reason_and_a_key(
    lab: dict[str, Any], tmp_path: Path, settings: Any
) -> None:
    with pytest.raises(export.ExportError, match="needs its Admin role"):
        exported(lab, tmp_path, by=lab["bob"])
    with pytest.raises(export.ExportError, match="Say why"):
        exported(lab, tmp_path, reason="  ")
    with pytest.raises(export.ExportError, match="belongs to another project"):
        export.write(
            lab["kinases"],
            [lab["elsewhere"]],
            tmp_path / "x",
            by=lab["alice"],
            reason="r",
            selection="",
        )
    settings.IKI_BUNDLE_SIGNING_KEY = ""
    with pytest.raises(export.ExportError, match="no bundle signing key"):
        exported(lab, tmp_path)
    assert not AuditEvent.objects.filter(action="bundle.exported").exists()
    assert not (tmp_path / "bundle.tar.gz").exists()


def rewrite(source: Path, target: Path, change: Any) -> None:
    """Copies the archive member by member, through ``change(name, data) -> [(name, data)]``."""
    with tarfile.open(source, "r:gz") as old, tarfile.open(target, "w:gz") as new:
        for info in old:
            stream = old.extractfile(info)
            assert stream is not None
            for name, data in change(info.name, stream.read()):
                added = tarfile.TarInfo(name)
                added.size = len(data)
                new.addfile(added, io.BytesIO(data))


def refused(path: Path, trusted: Any = TRUSTED) -> str:
    with pytest.raises(reading.BundleError) as raised:
        reading.read(path, trusted, limit=LIMIT)
    return str(raised.value)


def test_a_changed_bundle_is_refused(lab: dict[str, Any], tmp_path: Path) -> None:
    _, out = exported(lab, tmp_path)
    bad = tmp_path / "bad.tar.gz"

    def edit_history(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [(name, data.replace(b"ABL1", b"ABL2") if name == "entity-history.ndjson" else data)]

    rewrite(out, bad, edit_history)
    assert refused(bad) == "entity-history.ndjson isn't what its bundle.json says: it was changed."

    def edit_contents(name: str, data: bytes) -> list[tuple[str, bytes]]:
        size = str(len(PDB)).encode()
        return [(name, data.replace(size, size + b"0") if name == "contents.ndjson" else data)]

    rewrite(out, bad, edit_contents)
    assert refused(bad) == "contents.ndjson isn't what its bundle.json says: it was changed."

    def edit_manifest(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [(name, data.replace(b"Validated", b"Approved") if name == "bundle.json" else data)]

    rewrite(out, bad, edit_manifest)
    assert "Its signature doesn't match its bundle.json" in refused(bad)

    def add(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [(name, data), *([("notes.ndjson", b"{}\n")] if name == "people.ndjson" else [])]

    rewrite(out, bad, add)
    assert refused(bad) == (
        "It holds notes.ndjson where its bundle.json lists agents.ndjson: its members aren't "
        "the ones bundle.json lists, in its order."
    )

    def blob_first(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [] if name.startswith("blobs/") else [(name, data)]

    first = tmp_path / "first.tar.gz"
    blob = next(n for n in bundle_archives.members(out) if n.startswith("blobs/"))
    rewrite(out, first, blob_first)
    rewrite(first, bad, lambda n, d: [(blob, PDB), (n, d)] if n == "people.ndjson" else [(n, d)])
    assert refused(bad) == (
        f"It holds {blob} where its bundle.json lists people.ndjson: its members aren't the "
        "ones bundle.json lists, in its order."
    )

    def signed_last(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [] if name == "bundle.json" else [(name, data)]

    rewrite(out, bad, signed_last)
    assert refused(bad) == "Its first member isn't bundle.json, so it isn't a bundle."

    def drop(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [] if name.startswith("blobs/") else [(name, data)]

    rewrite(out, bad, drop)
    assert refused(bad).startswith("It's missing blobs/sha256/")

    def escape(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [("../../etc/passwd" if name == "people.ndjson" else name, data)]

    rewrite(out, bad, escape)
    assert refused(bad) == "'../../etc/passwd' isn't something a bundle holds."

    bad.write_bytes(b"not a bundle")
    assert refused(bad).startswith("It isn't a bundle Iki can read")
    with pytest.raises(reading.BundleError, match="more than 10 bytes uncompressed"):
        reading.read(out, TRUSTED, limit=10)


@pytest.mark.parametrize("kind", [tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE])
def test_a_members_extended_header_is_refused_over_its_limit_before_its_read(
    tmp_path: Path, kind: bytes
) -> None:
    """A long name or pax records of 128 MiB, in a few kilobytes of gzip, are refused
    unread, so reading a bundle holds a fixed amount however its headers are written."""
    size = 128 * 1024 * 1024
    path = tmp_path / "bundle.tar.gz"
    with gzip.open(path, "wb") as out:
        header = tarfile.TarInfo("././@LongLink" if kind == tarfile.GNUTYPE_LONGNAME else "pax")
        header.size, header.type = size, kind
        out.write(header.tobuf(format=tarfile.USTAR_FORMAT))
        # One pax record of `size` bytes, or a name as long.
        record = f"{size} comment=".encode() if kind == tarfile.XHDTYPE else b""
        out.write(record)
        for _ in range(size // reading.CHUNK - 1):
            out.write(b"a" * reading.CHUNK)
        out.write(b"a" * (reading.CHUNK - len(record) - 1) + b"\n")
        body = tarfile.TarInfo("bundle.json")
        body.size = 2
        out.write(body.tobuf(format=tarfile.USTAR_FORMAT) + b"{}" + b"\0" * 1534)
    assert path.stat().st_size < 256 * 1024
    tracemalloc.start()
    try:
        with pytest.raises(reading.BundleError) as error:
            reading.read(path, TRUSTED, limit=1024**3)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert str(error.value) == (
        "A member's header is over 64 KiB, more than any bundle's: it isn't a bundle Iki reads."
    )
    # What tarfile holds of the stream it decompresses, but none of the header.
    assert peak < size // 2


def test_what_only_the_signing_key_could_change_is_still_checked(
    lab: dict[str, Any], tmp_path: Path
) -> None:
    """Even signed again by its own key, a bundle whose parts don't agree is refused: its
    listing must name each file's bytes by their SHA-256, in order, once each, and each
    revision must be of a record, in the records' order (ADR 0397)."""
    _, out = exported(lab, tmp_path)
    original = bundle_archives.members(out)
    (listed,) = bundle_archives.lines(original, "contents.ndjson")

    found = dict(original)
    bundle_archives.put_lines(found, "contents.ndjson", [{**listed, "sha256": "0" * 64}])
    assert refused(bundle_archives.signed(found, tmp_path / "x.tar.gz")) == (
        f"{listed['path']} holds bytes of another SHA-256."
    )
    found = dict(original)
    bundle_archives.put_lines(found, "contents.ndjson", [listed, listed])
    assert refused(bundle_archives.signed(found, tmp_path / "x.tar.gz")) == (
        f"contents.ndjson lists {listed['path']} out of order, after {listed['path']}."
    )
    found = dict(original)
    bundle_archives.put_lines(found, "contents.ndjson", [{**listed, "size": listed["size"] + 1}])
    assert refused(bundle_archives.signed(found, tmp_path / "x.tar.gz")) == (
        f"{listed['path']} isn't what contents.ndjson says: it was changed."
    )
    found = dict(original)
    bundle_archives.put_lines(found, "contents.ndjson", [])
    assert refused(bundle_archives.signed(found, tmp_path / "x.tar.gz")) == (
        f"It holds {listed['path']}, which its contents.ndjson doesn't list."
    )

    # A revision taken from one record and given to another, or out of its order.
    found = dict(original)
    kinase, structure = (
        str(lab["kinase"].pk),
        str(lab["structure"].pk),
    )
    history = bundle_archives.lines(found, "entity-history.ndjson")
    moved = [{**h, "record": structure} if h["record"] == kinase else h for h in history]
    bundle_archives.put_lines(found, "entity-history.ndjson", moved)
    path = bundle_archives.signed(found, tmp_path / "moved.tar.gz")
    with pytest.raises(reading.BundleError, match=r"revisions in entity-history\.ndjson"):
        list(reading.read(path, TRUSTED, limit=LIMIT).records("entities.ndjson"))
    found = dict(original)
    assert history[0]["record"] == history[1]["record"]
    swapped = [history[1], history[0], *history[2:]]
    bundle_archives.put_lines(found, "entity-history.ndjson", swapped)
    path = bundle_archives.signed(found, tmp_path / "reversed.tar.gz")
    with pytest.raises(reading.BundleError, match="aren't numbered from 1 without a gap"):
        list(reading.read(path, TRUSTED, limit=LIMIT).records("entities.ndjson"))

    # A bundle of another format, even signed, isn't read as this one.
    found = dict(original)
    manifest = json.loads(found["bundle.json"])
    del manifest["format"]
    found["bundle.json"] = json.dumps(manifest).encode()
    assert refused(bundle_archives.signed(found, tmp_path / "v1.tar.gz")) == (
        "Its bundle.json isn't of the bundle format this Iki reads (bundle/v2): another Iki "
        "release made it. Export it again from an Iki that writes this one."
    )


def test_a_files_bytes_are_checked_again_as_an_import_reads_them(
    lab: dict[str, Any], tmp_path: Path
) -> None:
    """A bundle's file's bytes are checked against their SHA-256 when it's read and again
    as they're read to be stored, so an archive changed in between stores nothing."""
    _, out = exported(lab, tmp_path)
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    sha = hashlib.sha256(PDB).hexdigest()
    assert [(s, b"".join(c)) for s, c in bundle.blobs({sha})] == [(sha, PDB)]
    assert list(bundle.blobs(set())) == []
    changed = tmp_path / "changed.tar.gz"

    def edit_file(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [(name, data.replace(b"KINASE", b"KINASF") if name.startswith("blobs/") else data)]

    rewrite(out, changed, edit_file)
    changed.replace(out)
    ((_, chunks),) = bundle.blobs({sha})
    with pytest.raises(reading.BundleError) as raised:
        b"".join(chunks)
    assert (
        str(raised.value) == f"blobs/sha256/{sha} isn't what its bundle.json says: it was changed."
    )
    with pytest.raises(reading.BundleError, match=f"It has no blobs/sha256/{'0' * 64}"):
        list(bundle.blobs({sha, "0" * 64}))


def test_a_bundle_from_an_untrusted_key_reads_but_isnt_trusted(
    lab: dict[str, Any], tmp_path: Path, settings: Any
) -> None:
    other, public = keys.generate()
    settings.IKI_BUNDLE_SIGNING_KEY = other
    _, out = exported(lab, tmp_path)
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    assert bundle.manifest["source"]["key"] == public
    assert bundle.trusted_as is None
    # A trusted key for another deployment doesn't make it trusted as this one.
    assert reading.read(out, {"staging": (public,)}, limit=LIMIT).trusted_as is None
    assert reading.read(out, {"test": (TEST_KEY, public)}, limit=LIMIT).trusted_as == "test"


@pytest.mark.django_db(transaction=True)
def test_a_rotation_during_export_keeps_the_creation_time_inside_the_key_period(
    lab: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    select = signing.key
    select()
    other, _ = keys.generate()

    def rotate() -> None:
        try:
            with override_settings(IKI_BUNDLE_SIGNING_KEY=other):
                select()
        finally:
            connections.close_all()

    def pause() -> Any:
        selected = select()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(rotate).result(timeout=10)
        return selected

    with monkeypatch.context() as patching:
        patching.setattr(signing, "key", pause)
        _, out = exported(lab, tmp_path)
    first, second = signing.history()
    bundle = reading.read(out, TRUSTED, limit=LIMIT)
    created = datetime.fromisoformat(bundle.manifest["created_at"])
    assert bundle.manifest["source"]["key"] == first["key"]
    assert first["first_signed_at"] <= created < first["retired_at"] == second["first_signed_at"]
    _, again = exported(lab, tmp_path)
    new = reading.read(again, TRUSTED, limit=LIMIT)
    assert (
        datetime.fromisoformat(new.manifest["created_at"])
        == signing.history()[-1]["first_signed_at"]
    )


def test_each_bundle_key_is_recorded_with_its_dates_and_kept(
    lab: dict[str, Any], tmp_path: Path, settings: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The deployment keeps every bundle key it signed with, from its first bundle until the
    first a newer key signed (ADR 0425), and in the audit log."""
    exported(lab, tmp_path)
    exported(lab, tmp_path)
    [first] = BundleKey.objects.all()
    assert (first.public, first.retired_at) == (TEST_KEY, None)
    made = AuditEvent.objects.get(action="bundle.key_rotated")
    assert made.data == {"key": TEST_KEY, "retired": []}
    assert made.actor_id is None

    original = settings.IKI_BUNDLE_SIGNING_KEY
    other, public = keys.generate()
    settings.IKI_BUNDLE_SIGNING_KEY = other
    written, _ = exported(lab, tmp_path)
    assert written.key == public
    first.refresh_from_db()
    second = BundleKey.objects.get(retired_at__isnull=True)
    assert second.public == public
    # The old key stops as the new one starts.
    assert first.retired_at == second.first_signed_at
    rotated = AuditEvent.objects.filter(action="bundle.key_rotated").latest("occurred_at", "id")
    assert rotated.data == {"key": public, "retired": [TEST_KEY]}
    assert (
        AuditEvent.objects.filter(action="bundle.exported").latest("occurred_at", "id").data["key"]
        == public
    )
    # Signing with the first key again is a new period of it.
    settings.IKI_BUNDLE_SIGNING_KEY = original
    exported(lab, tmp_path)
    assert [k["key"] for k in signing.history()] == [TEST_KEY, public, TEST_KEY]

    call_command("bundle_key", "--history")
    printed = capsys.readouterr().out.splitlines()
    assert printed[0].startswith(f"{identity.deployment_id()}={TEST_KEY}  first signed ")
    assert printed[0].endswith(f"retired {second.first_signed_at.isoformat()}")
    assert printed[2].endswith("signing now")

    # Nothing removes or rewrites one: only its retirement is set, once.
    for statement in (
        "DELETE FROM iki_bundle_key",
        "UPDATE iki_bundle_key SET public = 'ed25519:x'",
        "UPDATE iki_bundle_key SET first_signed_at = first_signed_at - interval '1 day'",
        "UPDATE iki_bundle_key SET retired_at = NULL",
        "UPDATE iki_bundle_key SET retired_at = retired_at + interval '1 second'",
    ):
        with pytest.raises(ProgrammingError, match="kept"), transaction.atomic():
            connection.cursor().execute(statement)


def test_keys_are_checked_where_they_are_configured() -> None:
    private, public = keys.generate()
    assert keys.public_text(keys.private_key(private)) == public
    assert keys.trusted(f" staging={public} , qa={public},staging={TEST_KEY}") == {
        "staging": (public, TEST_KEY),
        "qa": (public,),
    }
    assert keys.trusted("") == {}
    for bad, message in [
        ("staging", "isn't name=ed25519:key"),
        (f"no spaces={public}", "isn't name=ed25519:key"),
        ("staging=rsa:abc", "starts with ed25519:"),
        ("staging=ed25519:abc", "is 2 bytes, not Ed25519's 32"),
    ]:
        with pytest.raises(ValueError, match=message):
            keys.trusted(bad)
    with pytest.raises(ValueError, match="isn't base64url"):
        keys.private_key("!!!")


def test_the_commands_make_keys_and_verify_bundles(
    lab: dict[str, Any], tmp_path: Path, settings: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    call_command("bundle_key")
    made = capsys.readouterr()
    private = made.out.strip()
    keys.private_key(private)  # is a key
    assert f"Its public key is {keys.public_text(keys.private_key(private))}." in made.err
    call_command("bundle_key", "--public")
    printed = capsys.readouterr()
    # By the deployment's ID, which every personal install's name doesn't tell apart.
    assert printed.out.strip() == f"{identity.deployment_id()}={TEST_KEY}"
    assert identity.label() in printed.err

    _, out = exported(lab, tmp_path)
    with pytest.raises(CommandError, match="doesn't trust that key for test"):
        call_command("verify_bundle", str(out))
    shown = capsys.readouterr().out
    assert "From Kinases (Structural biology) on test" in shown
    assert "Exported by Alice <alice@example.org>" in shown
    assert "2 entities, 4 revisions, 1 files; 2 referred to but not in it." in shown
    settings.IKI_BUNDLE_TRUSTED_KEYS = TRUSTED
    call_command("verify_bundle", str(out))
    assert "This deployment trusts it as test." in capsys.readouterr().out
    (tmp_path / "junk").write_bytes(b"junk")
    with pytest.raises(CommandError, match="junk isn't a bundle Iki can read"):
        call_command("verify_bundle", str(tmp_path / "junk"))
