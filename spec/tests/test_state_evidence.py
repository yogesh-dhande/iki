"""Validating a signed state's evidence (ADR 0333): the records of one of its type's
``referred_by`` sets each of its signatures is given on, such as the certificate of
analysis a lot is released on, chosen by a condition on each, type-checked by iki-wasm."""

import shutil
import textwrap
from pathlib import Path

import pytest

from iki_spec.model import plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin

pytestmark = pytest.mark.wasm

PLUGIN = """\
    apiVersion: iki/v1
    kind: Plugin
    name: acme/stock
    version: 1.0.0
    iki: ">=0.1"
    roles:
      qa: { label: QA }
    """
#: A lot QA releases, signing, on the certificate of analysis issued for it.
LOT = """\
    apiVersion: iki/v1
    kind: EntityType
    name: Lot
    schema_version: 1
    hrid: { prefix: LOT }
    fields:
      lot_number: { type: string, max_length: 100 }
      disposition:
        type: state
        initial: quarantined
        states:
          quarantined: { label: Quarantined, set_by: [qa] }
          released:
            label: Released
            set_by: [qa]
            signatures:
              - meaning: approval
                label: QA release
                statement: I release this lot for use.
            evidence:
              certificate:
                label: Certificate of analysis
                description: Its certificates of analysis, issued.
                referrers: certificates
                where: member.final && !member.archived
    referred_by:
      certificates: { type: Certificate, field: lot, revision: lot_revision }
    """
CERTIFICATE = """\
    apiVersion: iki/v1
    kind: EntityType
    name: Certificate
    schema_version: 1
    hrid: { prefix: CRT }
    fields:
      lot: { type: ref, to: Lot, required: true, immutable: true }
      lot_revision: { type: int, min: 1 }
    """


def load(tmp_path: Path, lot: str = LOT) -> Result:
    root = tmp_path / "stock"
    shutil.rmtree(root, ignore_errors=True)
    for name, text in {
        "plugin.yaml": PLUGIN,
        "types/lot.yaml": lot,
        "types/certificate.yaml": CERTIFICATE,
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    return load_plugin(root)


def problems(result: Result) -> list[tuple[str, str, tuple[str | int, ...] | None]]:
    return [(p.code, p.message, p.path) for p in result.problems]


def test_a_signed_state_names_the_records_it_is_set_on(tmp_path: Path) -> None:
    result = load(tmp_path)
    assert result.problems == [], problems(result)
    assert result.plugin is not None
    released = result.plugin.types["acme/stock.Lot"].fields["disposition"].states["released"]
    evidence = released.evidence["certificate"]
    assert (evidence.label, evidence.referrers, evidence.where) == (
        "Certificate of analysis",
        "certificates",
        "member.final && !member.archived",
    )
    # As the build keeps it, for the server; a state without evidence keeps none.
    again = plugin_from_dict(plugin_to_dict(result.plugin))
    states = again.types["acme/stock.Lot"].fields["disposition"].states
    assert states["released"].evidence == released.evidence
    kept = plugin_to_dict(result.plugin)["types"]["acme/stock.Lot"]["fields"]["disposition"]
    assert "evidence" not in kept["states"]["quarantined"]


def test_the_explicit_evidence_predicate_keeps_the_compiled_condition(tmp_path: Path) -> None:
    earlier = load(tmp_path)
    explicit = load(tmp_path, LOT.replace("where:", "where_cel:"))
    assert earlier.plugin is not None, problems(earlier)
    assert explicit.plugin is not None, problems(explicit)
    assert plugin_to_dict(explicit.plugin) == plugin_to_dict(earlier.plugin)


def test_evidence_is_what_signatures_are_given_on(tmp_path: Path) -> None:
    unsigned = LOT.replace(
        """\
            signatures:
              - meaning: approval
                label: QA release
                statement: I release this lot for use.
""",
        "",
    )
    result = load(tmp_path, unsigned)
    assert [(p.code, p.path) for p in result.problems] == [
        ("evidence-unsigned", ("fields", "disposition", "states", "released", "evidence"))
    ], problems(result)


def test_evidence_is_of_one_of_its_types_sets(tmp_path: Path) -> None:
    result = load(tmp_path, LOT.replace("referrers: certificates", "referrers: certificate"))
    assert [(p.code, p.path) for p in result.problems] == [
        (
            "evidence-referrers-undeclared",
            ("fields", "disposition", "states", "released", "evidence", "certificate", "referrers"),
        )
    ], problems(result)
    assert "`certificate` isn't one of its type's `referred_by` sets: it has `certificates`." in (
        result.problems[0].message
    )


def test_its_where_is_type_checked_against_the_sets_members(tmp_path: Path) -> None:
    result = load(tmp_path, LOT.replace("member.final && !member.archived", "member.fnial == 1"))
    assert [(p.code, p.path) for p in result.problems] == [
        (
            "invalid-expression",
            ("fields", "disposition", "states", "released", "evidence", "certificate", "where"),
        )
    ], problems(result)
    # Its members' values are read as the set's type has them.
    result = load(
        tmp_path,
        LOT.replace("member.final && !member.archived", "member.values.lot_revision >= 1"),
    )
    assert result.problems == [], problems(result)
