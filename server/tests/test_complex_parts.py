"""A subtype's cells on the rows it inherits (ADR 0325), as a conjugate has them (ADR 0326):
in its own table beside the declaring type's rows, read and written whole, searched in the
same row, kept in history and shown to analysts as every cell of each row.

Its data is PDB 8V1W's chain C, 5′-phospho-d(GTCGGAC) with AMP joined to its 5′ phosphate
by a pyrophosphate, with the loss of one water (https://doi.org/10.2210/pdb8V1W/pdb)."""

from pathlib import Path

from first_party_dependencies import PLUGINS, ROOT, build_order
from test_plugin_migrations import database, iki, migrate, orm, query, sync

__all__ = ["database"]  # the fixture, used here too

CONJUGATE = PLUGINS / "conjugate"
STRAND = "RNA1{P." + "P.".join(f"[dR]({b})" for b in "GTCGGAC") + "}$$$$V2.0"
AMP = "Nc1ncnc2c1ncn2[C@@H]1O[C@H](COP(=O)(O)O)[C@@H](O)[C@H]1O"


def test_a_conjugates_cells_are_its_own_and_its_rows_read_whole(
    tmp_path: Path, database: str
) -> None:
    out = tmp_path / "build"
    built = iki("plugin", "build", *build_order(CONJUGATE), "--output", out, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(out, database)
    sync(out, database)
    result = orm(
        out,
        database,
        f"""
        from iki_server.accounts.models import User
        from iki_server.entities import search, services
        from iki_server.org.models import ProjectMembership, ProjectRole

        alice = User.objects.create_user("alice@example.com")
        ProjectMembership.objects.create(project=project, user=alice, role=ProjectRole.EDITOR)
        strand = services.create(
            alice, "iki/oligo.Oligonucleotide", project,
            {{"helm": {STRAND!r}, "bases": "GTCGGAC"}}, by_run=True,
        ).entity
        amp = services.create(
            alice, "iki/small_molecule.Compound", project,
            {{"inchikey": "UDMBCSSLTHHNCD-KQYNXXCUSA-N", "smiles": {AMP!r}}},
        ).entity
        rows = [
            {{"role": "carrier", "part": str(strand.entry_id), "copies": 1,
              "loss_formula": "none"}},
            {{"role": "attachment", "part": str(amp.entry_id), "copies": 1,
              "site": "5′ phosphate", "loss_formula": "H2O"}},
        ]
        conjugate = services.create(
            alice, "iki/conjugate.Conjugate", project,
            {{"name": "adenylated DNA, PDB 8V1W chain C", "components": rows}},
        ).entity

        def found(type_name, value):
            where = {{"field": "components", "op": "has", "value": value}}
            s = search.Search(type=type_name, project=project.pk, where=where)
            return [str(e.pk) for e in search.queryset(alice, s)]

        amp_entry = str(amp.entry_id)
        result = {{
            "id": str(conjugate.pk),
            "entry": str(conjugate.entry_id),
            "rows": services.current_values_of([conjugate])[conjugate.pk]["components"],
            "complexes_with_amp": found("iki/core.Complex", {{"part": amp_entry}}),
            "at_its_site": found(
                "iki/conjugate.Conjugate", {{"part": amp_entry, "site": "5′ phosphate"}}
            ),
            # One row has every value given: AMP isn't the carrier, nor at another site.
            "amp_as_carrier": found(
                "iki/conjugate.Conjugate", {{"part": amp_entry, "loss_formula": "none"}}
            ),
            "elsewhere": found(
                "iki/conjugate.Conjugate", {{"part": amp_entry, "site": "3′ hydroxyl"}}
            ),
            "strand": str(strand.entry_id),
            "amp": amp_entry,
        }}
        """,
    )
    entry, strand, amp = result["entry"], result["strand"], result["amp"]
    carrier = {"role": "carrier", "part": strand, "copies": 1, "loss_formula": "none"}
    attachment = {
        "role": "attachment",
        "part": amp,
        "copies": 1,
        "site": "5′ phosphate",
        "loss_formula": "H2O",
    }

    def cells(row: dict[str, object]) -> dict[str, object]:
        return {k: v for k, v in row.items() if v is not None}

    assert [cells(r) for r in result["rows"]] == [carrier, attachment]
    assert result["complexes_with_amp"] == [result["id"]]
    assert result["at_its_site"] == [result["id"]]
    assert result["amp_as_carrier"] == []
    assert result["elsewhere"] == []
    # The part is in iki/core.Complex's table, for every complex; the site in the
    # conjugate's own, at the same position.
    assert query(
        database,
        "SELECT position, part_id::text, role FROM iki__core_complex__entry__components"
        " WHERE entity_id = %s ORDER BY position",
        entry,
    ) == [(0, strand, "carrier"), (1, amp, "attachment")]
    assert query(
        database,
        "SELECT position, site, loss_formula FROM iki__conjugate_conjugate__entry__components"
        " WHERE entity_id = %s ORDER BY position",
        entry,
    ) == [(0, None, "none"), (1, "5′ phosphate", "H2O")]
    # Its history keeps each row whole, in the declaring type's history.
    ((kept,),) = query(
        database,
        "SELECT components FROM iki__core_complex__entry__history WHERE entity_id = %s",
        entry,
    )
    assert [cells(r) for r in kept] == [carrier, attachment]
    # And an analyst sees each row as every cell.
    ((shown,),) = query(
        database,
        "SELECT components FROM iki_views.iki__conjugate_conjugate WHERE id = %s",
        result["id"],
    )
    assert [cells(r) for r in shown] == [carrier, attachment]
