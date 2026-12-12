"""Preflight reads a compiled manifest as data, including when the upload is malformed."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from first_party_dependencies import FIRST_PARTY, PRODUCT_PLUGINS, ROOT, build_order
from test_plugin_migrations import iki

from iki_server.entities import registry
from iki_spec.model import DesktopSoftware, Plugin, plugin_from_dict, plugin_to_dict


def read(data: dict[str, Any]) -> Plugin:
    from iki_server.plugins import candidate

    return candidate.read("acme/protein", data)


def test_reads_compiled_candidate_and_checks_what_cel_reads() -> None:
    current = registry.plugins()["acme/protein"]
    data = plugin_to_dict(replace(current, version="3.1.0"))
    rule = data["types"]["acme/protein.Batch"]["rules"]["pass_in_specification"]
    rule["check"] = "record.purity > 98.0"
    rule["reads"] = ["supplied_by_client"]
    checked = read(data)
    assert checked.version == "3.1.0"
    assert set(checked.types["acme/protein.Batch"].rules["pass_in_specification"].reads) == {
        "purity"
    }


@pytest.mark.parametrize("name", ["iki/core", "acme/protein", "acme/prediction", "acme/dna"])
def test_valid_compiled_manifest_preserves_the_candidate_digest(name: str) -> None:
    from iki_server.plugins import candidate

    data = plugin_to_dict(registry.plugins()[name])
    checked = plugin_to_dict(candidate.read(name, data))
    assert json.dumps(checked, sort_keys=True) == json.dumps(data, sort_keys=True)


def test_all_first_party_compiled_manifests_round_trip(tmp_path: Path) -> None:
    from iki_server.plugins import candidate

    built = iki("plugin", "build", *build_order(*FIRST_PARTY), "--output", tmp_path, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    core = ROOT / "server/src/iki_plugin_iki__core/manifest.json"
    compiled = {}
    for manifest in [core, *tmp_path.glob("iki_plugin_*/manifest.json")]:
        data = json.loads(manifest.read_text(encoding="utf-8"))["plugin"]
        compiled[data["name"]] = data
    assert compiled.keys() == {"iki/core", *PRODUCT_PLUGINS}
    installed = {name: plugin_from_dict(data) for name, data in compiled.items()}
    for name, data in compiled.items():
        checked = plugin_to_dict(candidate.read(name, data, installed=installed))
        assert json.dumps(checked, sort_keys=True) == json.dumps(data, sort_keys=True), name
    stability = compiled["iki/stability"]
    # This rule came from the installed iki/qc field group. Its source still belongs there.
    stability["types"]["iki/stability.Measurement"]["rules"]["typed_result"]["check"] = "true"
    with pytest.raises(ValueError, match="Rule typed_result must belong to"):
        candidate.read("iki/stability", stability, installed=installed)


@pytest.mark.parametrize("noun", [{}, {"noun": None}], ids=["absent", "null"])
def test_a_format_can_name_desktop_software_without_a_noun(noun: dict[str, None]) -> None:
    data = plugin_to_dict(registry.plugins()["acme/protein"])
    data["formats"]["acme/protein.model_pdb"]["opens_in"] = {"software": "PyMOL", **noun}

    assert read(data).formats["acme/protein.model_pdb"].opens_in == DesktopSoftware("PyMOL")


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (["name"], "acme/other"),
        (["formats", "acme/protein.model_pdb", "reader"], "unknown-reader"),
        (["formats", "acme/protein.model_pdb", "media_types"], ["text/csv"]),
        (["formats", "acme/protein.model_pdb", "id"], "acme/other.model_pdb"),
        (["types", "acme/protein.Batch", "plugin"], "acme/other"),
        (["types", "acme/protein.Batch", "extends"], "acme/protein.Batch"),
        (["types", "acme/protein.Batch", "extends"], "acme/protein.Missing"),
        (["types", "acme/protein.Batch", "fields", "proteins", "items"], None),
        (["types", "acme/protein.Batch", "fields", "name", "name"], "another"),
        (["types", "acme/protein.Batch", "fields", "name", "required"], "false"),
        (["types", "acme/protein.Batch", "fields", "name", "type"], "missing"),
        (["types", "acme/protein.Batch", "fields", "name", "pattern"], "["),
        (
            ["types", "acme/protein.Protein", "fields", "hydropathy", "schema"],
            {"items": {"$ref": "file:/bad"}},
        ),
        (
            ["types", "acme/protein.Batch", "fields", "name", "schema"],
            {"$ref": "https://example.com"},
        ),
        (["types", "acme/protein.Batch", "rules", "one_per_well", "unique"], ["missing", "plate"]),
        (["types", "acme/protein.Batch", "rules", "one_at_a_time", "no_overlap"], ["starts_at"]),
        (["types", "acme/protein.Batch", "rules", "one_at_a_time", "plugin"], "acme/other"),
        (["types", "acme/protein.Batch", "rules", "expires_after_made", "check"], "record.missing"),
    ],
)
def test_invalid_compiled_candidate_is_refused(path: list[str], value: Any) -> None:
    data = plugin_to_dict(registry.plugins()["acme/protein"])
    node = data
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    with pytest.raises(ValueError, match=r"."):
        read(data)


def test_preflight_checks_ranges_from_both_sides_of_the_dependency() -> None:
    from iki_server.plugins import candidate

    provider = Plugin("acme/tools", "1.2.0", iki=">=0.1")
    consumer = Plugin(
        "acme/lab",
        "2.0.0",
        iki=">=0.1",
        dependencies={provider.name: {}},
        dependency_versions={provider.name: ">=1.2,<2"},
    )
    installed = {provider.name: provider, consumer.name: consumer}
    with pytest.raises(ValueError, match="acme/lab requires acme/tools"):
        candidate.read(
            provider.name, plugin_to_dict(replace(provider, version="2.0.0")), installed=installed
        )
    data = plugin_to_dict(consumer)
    with pytest.raises(ValueError, match="missing"):
        candidate.read(consumer.name, data, installed={})
    data["dependency_versions"][provider.name] = "^1"
    with pytest.raises(ValueError, match="stable plugin releases"):
        candidate.read(consumer.name, data, installed=installed)
    data["dependency_versions"] = {"acme/other": ">=1"}
    with pytest.raises(ValueError, match="declared dependency"):
        candidate.read(consumer.name, data, installed=installed)
