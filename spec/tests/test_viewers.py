"""Viewers: Iki's own viewers on a type's pages, configured by naming its fields."""

import textwrap
from pathlib import Path

from iki_spec.model import Overlay, Track, Viewer, plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/lab
version: 1.0.0
iki: ">=0.1"
"""

TYPE = """\
apiVersion: iki/v1
kind: EntityType
name: Plasmid
schema_version: 1
hrid: {{ prefix: PLS }}
fields:
  bases: {{ type: string, format: dna_sequence }}
  transcript: {{ type: string, format: rna_sequence }}
  name: {{ type: string }}
  features: {{ type: json }}
  predictions: {{ type: json }}
  fragments:
    type: list
    items:
      type: row
      fields:
        part: {{ type: string }}
        length: {{ type: int }}
  model: {{ type: file, media_types: [chemical/x-mmcif, chemical/x-pdb] }}
  map: {{ type: file, media_types: [chemical/x-mmcif, application/octet-stream] }}
  anything: {{ type: file }}
  aligned: {{ type: file, media_types: [chemical/seq-aa-fasta, text/plain] }}
  members: {{ type: list, items: {{ type: ref, to: iki/core.Sequence }} }}
  names: {{ type: list, items: {{ type: string }} }}
  plasmid: {{ type: ref, to: iki/core.Sequence }}
  hydropathy: {{ type: json, schema: {{ type: array, items: {{ type: [number, "null"] }} }} }}
  charge: {{ type: json, schema: {{ type: array, items: {{ type: integer }} }} }}
  labels: {{ type: json, schema: {{ type: array, items: {{ type: string }} }} }}
display:
  viewers: {viewers}
"""


def made(tmp_path: Path, viewers: str) -> Result:
    root = tmp_path / "acme"
    (root / "types").mkdir(parents=True, exist_ok=True)
    (root / "plugin.yaml").write_text(PLUGIN)
    (root / "types" / "plasmid.yaml").write_text(textwrap.dedent(TYPE.format(viewers=viewers)))
    return load_plugin(root)


def codes(result: Result) -> list[str]:
    return [p.code for p in result.problems]


def test_a_sequence_viewer_names_its_sequence_and_features(tmp_path: Path) -> None:
    result = made(tmp_path, "[{ viewer: sequence, sequence: bases, features: features }]")
    assert result.problems == []
    plugin = result.plugin
    assert plugin is not None
    plasmid = plugin.types["acme/lab.Plasmid"]
    assert plasmid.viewers == (
        Viewer(viewer="sequence", label="Sequence", sequence="bases", features="features"),
    )
    assert plugin_from_dict(plugin_to_dict(plugin)) == plugin


def test_a_sequence_viewer_shows_rna_too(tmp_path: Path) -> None:
    """An RNA field (ACGU, and IUPAC's ambiguity codes) is a sequence, as DNA's is."""
    result = made(tmp_path, "[{ viewer: sequence, sequence: transcript }]")
    assert result.problems == []


def test_a_viewer_can_name_its_tab(tmp_path: Path) -> None:
    plugin = made(tmp_path, "[{ viewer: sequence, sequence: bases, label: Map }]").plugin
    assert plugin is not None
    assert plugin.types["acme/lab.Plasmid"].viewers[0].label == "Map"


def test_its_fields_must_exist_and_be_what_it_shows(tmp_path: Path) -> None:
    missing = made(tmp_path, "[{ viewer: sequence, sequence: basez }]")
    assert codes(missing) == ["unknown-field"]
    assert missing.problems[0].message == "This type has no field `basez`."
    plain = made(tmp_path, "[{ viewer: sequence, sequence: name }]")
    assert codes(plain) == ["viewer-field"]
    assert plain.problems[0].message == (
        "`name` isn't a DNA, RNA or protein sequence, which a sequence viewer's `sequence` shows."
    )
    features = made(tmp_path, "[{ viewer: sequence, sequence: bases, features: name }]")
    assert codes(features) == ["viewer-field"]


def test_each_viewer_is_given_once(tmp_path: Path) -> None:
    twice = "[{ viewer: sequence, sequence: bases }, { viewer: sequence, sequence: bases }]"
    assert codes(made(tmp_path, twice)) == ["viewer-twice"]


def test_the_schema_knows_each_viewers_fields(tmp_path: Path) -> None:
    assert codes(made(tmp_path, "[{ viewer: sequence }]")) == ["schema"]
    assert codes(made(tmp_path, "[{ viewer: sequence, sequence: bases, file: x }]")) == ["schema"]
    assert codes(made(tmp_path, "[{ viewer: chart }]")) == ["schema"]


def test_a_structure_viewer_shows_a_file_of_structures(tmp_path: Path) -> None:
    both = "[{ viewer: sequence, sequence: bases }, { viewer: structure, structure: model }]"
    result = made(tmp_path, both)
    assert result.problems == []
    plugin = result.plugin
    assert plugin is not None
    assert plugin.types["acme/lab.Plasmid"].viewers[1] == Viewer(
        viewer="structure", label="Structure", structure="model"
    )
    assert plugin_from_dict(plugin_to_dict(plugin)) == plugin


def test_a_structure_viewers_file_holds_only_what_it_reads(tmp_path: Path) -> None:
    """Mol* reads mmCIF and PDB: a field that may hold anything else isn't its to show."""
    for field in ("map", "anything", "name"):
        result = made(tmp_path, f"[{{ viewer: structure, structure: {field} }}]")
        assert codes(result) == ["viewer-field"], field
    assert made(tmp_path, "[{ viewer: structure, structure: map }]").problems[0].message == (
        "`map` isn't a file field of mmCIF or PDB files (media types chemical/x-mmcif or "
        "chemical/x-pdb), which a structure viewer's `structure` shows."
    )
    assert codes(made(tmp_path, "[{ viewer: structure }]")) == ["schema"]
    assert codes(made(tmp_path, "[{ viewer: structure, structure: model, sequence: bases }]")) == [
        "schema"
    ]


def test_a_sequence_viewer_shows_tracks_of_values_along_its_residues(tmp_path: Path) -> None:
    result = made(
        tmp_path,
        "[{ viewer: sequence, sequence: bases,"
        " tracks: [{ field: hydropathy }, { field: charge, label: Net charge }] }]",
    )
    assert result.problems == []
    plugin = result.plugin
    assert plugin is not None
    assert plugin.types["acme/lab.Plasmid"].viewers[0].tracks == (
        Track(field="hydropathy"),
        Track(field="charge", label="Net charge"),
    )
    assert plugin_from_dict(plugin_to_dict(plugin)) == plugin


def test_a_track_is_a_json_field_of_one_number_per_residue(tmp_path: Path) -> None:
    def track(name: str) -> Result:
        return made(
            tmp_path, f"[{{ viewer: sequence, sequence: bases, tracks: [{{ field: {name} }}] }}]"
        )

    assert codes(track("hydropathz")) == ["unknown-field"]
    for name in ("features", "labels", "name"):
        result = track(name)
        assert codes(result) == ["viewer-field"], name
        assert result.problems[0].message == (
            f"`{name}` isn't a json field of one number per residue, which a track shows."
        )
    twice = (
        "[{ viewer: sequence, sequence: bases, tracks: [{ field: charge }, { field: charge }] }]"
    )
    assert codes(made(tmp_path, twice)) == ["viewer-field"]
    structure = "[{ viewer: structure, structure: model, tracks: [{ field: charge }] }]"
    assert codes(made(tmp_path, structure)) == ["schema"]


def test_sequence_overlays_and_gels_round_trip_as_declarations(tmp_path: Path) -> None:
    sequence = (
        "{ viewer: sequence, sequence: bases, features: features,"
        " overlays: [{ field: predictions, label: Predicted, source: name }] }"
    )
    gel = "{ viewer: gel, fragments: fragments }"
    result = made(tmp_path, f"[{sequence}, {gel}]")
    assert result.problems == []
    assert result.plugin is not None
    plugin = plugin_from_dict(plugin_to_dict(result.plugin))
    viewer, gel_viewer = plugin.types["acme/lab.Plasmid"].viewers
    assert viewer.feature_fields == ("features", "predictions")
    assert viewer.overlays == (Overlay(field="predictions", label="Predicted", source="name"),)
    assert gel_viewer == Viewer(viewer="gel", label="Gel", fragments="fragments")
    assert codes(made(tmp_path, f"[{sequence.replace('predictions', 'features')}]")) == [
        "viewer-field"
    ]
    assert codes(made(tmp_path, f"[{sequence.replace('source: name', 'source: model')}]")) == [
        "viewer-field"
    ]
    assert codes(made(tmp_path, "[{ viewer: gel, fragments: names }]")) == ["viewer-field"]
    assert codes(made(tmp_path, "[{ viewer: gel }]")) == ["schema"]


def test_an_alignment_viewer_names_its_file_and_rows(tmp_path: Path) -> None:
    result = made(
        tmp_path,
        "[{ viewer: alignment, alignment: aligned, rows: members, reference: plasmid }]",
    )
    assert result.problems == []
    plugin = result.plugin
    assert plugin is not None
    assert plugin.types["acme/lab.Plasmid"].viewers == (
        Viewer(
            viewer="alignment",
            label="Alignment",
            alignment="aligned",
            rows="members",
            reference="plasmid",
        ),
    )
    assert plugin_from_dict(plugin_to_dict(plugin)) == plugin
    assert made(tmp_path, "[{ viewer: alignment, alignment: aligned }]").problems == []


def test_an_alignment_is_a_fasta_file_and_its_rows_references(tmp_path: Path) -> None:
    wrong_file = made(tmp_path, "[{ viewer: alignment, alignment: model }]")
    assert codes(wrong_file) == ["viewer-field"]
    assert "isn't a file field of FASTA files" in wrong_file.problems[0].message
    wrong_rows = made(tmp_path, "[{ viewer: alignment, alignment: aligned, rows: names }]")
    assert codes(wrong_rows) == ["viewer-field"]
    wrong_reference = made(tmp_path, "[{ viewer: alignment, alignment: aligned, reference: name }]")
    assert codes(wrong_reference) == ["viewer-field"]
    assert codes(made(tmp_path, "[{ viewer: alignment, rows: members }]")) == ["schema"]
