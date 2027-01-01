"""Validating the records referring to a type's (ADR 0320): its ``referred_by`` sets, the
guards an extension adds to its states, and standing guards, type-checked by iki-wasm as
the server evaluates them."""

import shutil
import textwrap
from pathlib import Path

import pytest

from iki_spec.model import plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin

pytestmark = pytest.mark.wasm

#: A plugin of lots, as iki/lots is, with a disposition QA releases.
STOCK = {
    "plugin.yaml": """\
        apiVersion: iki/v1
        kind: Plugin
        name: acme/stock
        version: 1.0.0
        iki: ">=0.1"
        roles:
          qa: { label: QA }
        """,
    "types/lot.yaml": """\
        apiVersion: iki/v1
        kind: EntityType
        name: Lot
        schema_version: 1
        hrid: { prefix: LOT }
        fields:
          lot_number: { type: string, max_length: 100 }
          expires_on: { type: date }
          disposition:
            type: state
            initial: quarantined
            states:
              quarantined: { label: Quarantined, set_by: [qa] }
              released:
                label: Released
                set_by: [qa]
                guards:
                  named:
                    check: record.lot_number != null
                    message: Give it its lot number.
        """,
}

#: A plugin testing them, as iki/qc_release does, which says when a lot is released.
RELEASE_PLUGIN = """\
    apiVersion: iki/v1
    kind: Plugin
    name: acme/release
    version: 1.0.0
    iki: ">=0.1"
    roles:
      issuer: { label: Issuer }
    dependencies:
      acme/stock: { types: { Lot: ">=1" } }
    """
CERTIFICATE = """\
    apiVersion: iki/v1
    kind: EntityType
    name: Certificate
    schema_version: 1
    hrid: { prefix: CRT }
    fields:
      lot: { type: ref, to: acme/stock.Lot, required: true, immutable: true }
      lot_revision: { type: int, min: 1 }
      summary: { type: text }
      status:
        type: state
        initial: draft
        states:
          draft: { label: Draft }
          issued: { label: Issued, set_by: [issuer] }
    """


def extension(body: str) -> str:
    return (
        "apiVersion: iki/v1\nkind: EntityTypeExtension\nadds_to: acme/stock.Lot\n"
        + textwrap.dedent(body)
    )


RELEASED_ON_ITS_CERTIFICATE = extension(
    """\
    referred_by:
      certificates:
        type: Certificate
        field: lot
        revision: lot_revision
        where_cel: record.status != "draft"
    guards:
      disposition:
        released:
          on_its_certificate:
            standing: true
            description: It's released on a certificate stating its expiry as it is.
            check: >-
              referrers.certificates.exists(c, !c.changed_since.exists(f, f == "expires_on"))
            message: >-
              Release it on its issued certificate: {{ referrers.certificates }} states
              its expiry as it was.
    """
)


def write(root: Path, files: dict[str, str]) -> Path:
    shutil.rmtree(root, ignore_errors=True)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    return root


def release(tmp_path: Path, lot_release: str, certificate: str = CERTIFICATE) -> Result:
    stock = write(tmp_path / "stock", STOCK)
    root = write(
        tmp_path / "release",
        {
            "plugin.yaml": RELEASE_PLUGIN,
            "types/certificate.yaml": certificate,
            "types/lot_release.yaml": lot_release,
        },
    )
    return load_plugin(root, dependencies=[stock])


def problems(result: Result) -> list[tuple[str, str]]:
    return [(p.code, p.message) for p in result.problems]


def only(result: Result, code: str) -> str:
    assert [p.code for p in result.problems] == [code], problems(result)
    return result.problems[0].message


def test_an_extension_adds_a_standing_guard_reading_its_set(tmp_path: Path) -> None:
    result = release(tmp_path, RELEASED_ON_ITS_CERTIFICATE)
    assert result.problems == [], problems(result)
    assert result.plugin is not None
    (added,) = result.plugin.extensions
    wanted = added.referred_by["certificates"]
    assert (wanted.type, wanted.field, wanted.revision, wanted.plugin) == (
        "acme/release.Certificate",
        "lot",
        "lot_revision",
        "acme/release",
    )
    guard = added.guards["disposition"]["released"]["on_its_certificate"]
    assert (guard.standing, guard.referrers, guard.added_by) == (
        True,
        ("certificates",),
        "acme/release",
    )
    # As the build keeps it, for the server.
    again = plugin_from_dict(plugin_to_dict(result.plugin))
    assert again.extensions[0].guards == added.guards
    assert again.extensions[0].referred_by == added.referred_by


def test_a_type_declares_the_sets_its_own_guards_read(tmp_path: Path) -> None:
    stock = dict(STOCK)
    stock["types/lot.yaml"] = STOCK["types/lot.yaml"].replace(
        """\
                  named:
                    check: record.lot_number != null
                    message: Give it its lot number.
        """,
        """\
                  named:
                    check: record.lot_number != null
                    message: Give it its lot number.
                  not_recalled:
                    standing: true
                    check: referrers.recalls.all(r, r.archived)
                    message: "{{ referrers.recalls }} recalls it."
        referred_by:
          recalls: { type: Recall, field: lots }
        """,
    )
    stock["types/recall.yaml"] = """\
        apiVersion: iki/v1
        kind: EntityType
        name: Recall
        schema_version: 1
        hrid: { prefix: RCL }
        fields:
          lots: { type: list, items: { type: ref, to: Lot }, max_items: 50 }
        """
    result = load_plugin(write(tmp_path / "stock", stock))
    assert result.problems == [], problems(result)
    assert result.plugin is not None
    lot = result.plugin.types["acme/stock.Lot"]
    guard = lot.fields["disposition"].states["released"].guards["not_recalled"]
    assert (guard.referrers, guard.added_by) == (("recalls",), None)


def test_a_set_of_a_type_that_isnt_there_is_refused(tmp_path: Path) -> None:
    result = release(
        tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("type: Certificate", "type: Certifcate")
    )
    assert "unknown-type" in [p.code for p in result.problems], problems(result)


def test_a_set_is_of_a_reference_naming_the_type(tmp_path: Path) -> None:
    message = only(
        release(tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("field: lot\n", "field: summary\n")),
        "referred-by-not-a-reference",
    )
    assert "`summary` is a text field of `acme/release.Certificate`, not a reference" in message
    # A reference to something else isn't one either.
    other = CERTIFICATE.rstrip(" ") + "      other: { type: ref, to: Certificate }\n"
    message = only(
        release(
            tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("field: lot\n", "field: other\n"), other
        ),
        "referred-by-not-a-reference",
    )
    assert "refers to `acme/release.Certificate`, never to a `acme/stock.Lot`" in message


def test_a_sets_revision_is_an_int_field(tmp_path: Path) -> None:
    message = only(
        release(tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("lot_revision\n", "summary\n")),
        "referred-by-revision",
    )
    assert "`summary` isn't an int field" in message


def test_a_sets_where_is_type_checked_against_its_records(tmp_path: Path) -> None:
    result = release(
        tmp_path,
        RELEASED_ON_ITS_CERTIFICATE.replace('record.status != "draft"', "record.stauts == 1"),
    )
    assert [(p.code, p.path) for p in result.problems] == [
        ("invalid-expression", ("referred_by", "certificates", "where_cel"))
    ], problems(result)


def test_a_guard_reading_a_set_its_type_doesnt_declare_is_refused(tmp_path: Path) -> None:
    message = only(
        release(
            tmp_path,
            RELEASED_ON_ITS_CERTIFICATE.replace(
                "referrers.certificates.exists", "referrers.certificate.exists"
            ),
        ),
        "referrers-undeclared",
    )
    assert "`referrers.certificate`, which isn't one of its type's `referred_by` sets" in message
    assert "`certificates`" in message


def test_an_extension_adds_guards_only_to_its_types_states(tmp_path: Path) -> None:
    message = only(
        release(tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("    released:\n", "    relased:\n")),
        "extension-guard-state",
    )
    assert "has no state `relased`" in message
    message = only(
        release(tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("  disposition:\n", "  status:\n")),
        "extension-guard-field",
    )
    assert "has no field `status`" in message
    message = only(
        release(tmp_path, RELEASED_ON_ITS_CERTIFICATE.replace("on_its_certificate:", "named:")),
        "extension-guard-name-taken",
    )
    assert "`named` is already a guard on" in message


def test_a_standing_guard_reads_a_set_and_not_the_change(tmp_path: Path) -> None:
    message = only(
        release(
            tmp_path,
            RELEASED_ON_ITS_CERTIFICATE.replace(
                'referrers.certificates.exists(c, !c.changed_since.exists(f, f == "expires_on"))',
                "referrers.certificates.exists(c, c.final) && actor.agent == null",
            ),
        ),
        "standing-reads-change",
    )
    assert "It reads `actor`" in message
    result = release(
        tmp_path,
        RELEASED_ON_ITS_CERTIFICATE.replace(
            'referrers.certificates.exists(c, !c.changed_since.exists(f, f == "expires_on"))',
            "record.expires_on != null",
        ).replace("{{ referrers.certificates }}", "It"),
    )
    assert [p.code for p in result.problems] == ["standing-without-referrers"], problems(result)


def test_two_plugins_dont_name_a_set_alike(tmp_path: Path) -> None:
    stock = dict(STOCK)
    stock["types/lot.yaml"] = STOCK["types/lot.yaml"].rstrip(" ") + (
        "        referred_by:\n          certificates: { type: Recall, field: lot }\n"
    )
    stock["types/recall.yaml"] = """\
        apiVersion: iki/v1
        kind: EntityType
        name: Recall
        schema_version: 1
        hrid: { prefix: RCL }
        fields:
          lot: { type: ref, to: Lot }
        """
    assert load_plugin(write(tmp_path / "stock", stock)).problems == []
    root = write(
        tmp_path / "release",
        {
            "plugin.yaml": RELEASE_PLUGIN,
            "types/certificate.yaml": CERTIFICATE,
            "types/lot_release.yaml": RELEASED_ON_ITS_CERTIFICATE,
        },
    )
    result = load_plugin(root, dependencies=[tmp_path / "stock"])
    assert "referred-by-name-taken" in [p.code for p in result.problems], problems(result)
