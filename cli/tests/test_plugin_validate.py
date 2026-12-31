import json
import shutil
import threading
from pathlib import Path

import pytest
import yaml

from iki_cli.main import main
from iki_spec import builtin, wasm

PLUGINS = Path(__file__).parents[2] / "spec" / "tests" / "plugins"
TEMPLATE = Path(__file__).parents[2] / "plugin-template"


@pytest.fixture(autouse=True)
def _plain_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")


@pytest.fixture
def broken(tmp_path: Path) -> Path:
    plugin = tmp_path / "protein"
    shutil.copytree(PLUGINS / "protein", plugin)
    # The diagnostic comparisons use the one warning on the sample type.
    shutil.rmtree(plugin / "workflows")
    (plugin / "components" / "board.yaml").unlink()
    types = plugin / "types" / "protein.yaml"
    types.write_text(types.read_text().replace("unit: u,", "unit: Da,"))
    return plugin


def test_valid_plugins_pass(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["plugin", "validate", str(PLUGINS / "protein"), "--with", str(PLUGINS / "dna")])
    assert code == 0
    # One draw purpose, four workflow step keys and three component slots produce notices.
    out = capsys.readouterr().out
    assert out.count("[provisional-key]") == 8
    assert out.splitlines()[-11:] == [
        "✓ acme/protein 3.0.0 is valid. It loaded:",
        "  plugin.yaml    0 settings, 3 lab roles, 0 writers",
        "  types/         29 entity types, 2 lab lists, 0 extensions",
        "  groups/        1 field group",
        "  actions/       13 actions",
        "  environments/  1 environment",
        "  workflows/     6 workflows",
        "  triggers/      10 triggers",
        "  components/    2 components",
        "  procedures/    1 review procedure",
        "  starters/      1 starter",
    ]


def test_a_checkout_without_iki_wasm_gets_one_line_naming_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(wasm, "WASM", tmp_path / "iki_wasm.wasm")
    monkeypatch.setattr(wasm, "_compiled", None)
    monkeypatch.setattr(wasm, "_local", threading.local())
    # The core is read afresh, as a new process reads it, leaving this one's cached copy be.
    monkeypatch.setattr(builtin, "shipped_core", lambda: builtin._load_core(builtin.CORE_DIRECTORY))
    assert main(["plugin", "validate", str(TEMPLATE)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: iki-wasm isn't built in this source checkout, and every plugin check needs it "
        "for Iki's core plugin. Run `make test-wasm` at the checkout's root.\n"
    )


def test_the_summary_counts_a_plugins_writers(capsys: pytest.CaptureFixture[str]) -> None:
    example = Path(__file__).parents[2] / "examples" / "plugins" / "liquid_handling"
    # The example's version moves with every change to it; the counts are what's tested.
    version = yaml.safe_load((example / "plugin.yaml").read_text())["version"]
    assert main(["plugin", "validate", str(example), "--strict"]) == 0
    out = capsys.readouterr().out
    assert "notice: `writers` is provisional:" in out
    assert out.splitlines()[-11:-7] == [
        f"✓ acme/liquid_handling {version} is valid. It loaded:",
        "  plugin.yaml    0 settings, 0 lab roles, 1 writer",
        "  types/         2 entity types, 0 lab lists, 0 extensions",
        "  groups/        0 field groups",
    ]


def test_the_dev_clusters_plugins_are_valid_together(capsys: pytest.CaptureFixture[str]) -> None:
    """Each plugin the dev cluster installs passes beside all the others, so two can't
    claim one HRID prefix: only the cluster's build would find it otherwise."""
    dev = Path(__file__).parents[2] / "deploy" / "dev"
    lock = yaml.safe_load((dev / "plugins.lock.yaml").read_text())
    local = [(dev / p["local"]).resolve() for p in lock["plugins"] if "local" in p]
    assert len(local) >= 6
    for plugin in local:
        others = [arg for o in local if o != plugin for arg in ("--with", str(o))]
        code = main(["plugin", "validate", str(plugin), *others])
        assert code == 0, f"{plugin.name}:\n{capsys.readouterr().out}"


def test_validates_the_current_directory_by_default(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(PLUGINS / "dna")
    assert main(["plugin", "validate"]) == 0
    out = capsys.readouterr().out
    assert "✓ acme/dna 1.2.0 is valid. It loaded:\n" in out
    assert "  types/         4 entity types, 0 lab lists, 0 extensions\n" in out


def test_problems_show_where_and_how_to_fix_them(
    broken: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(broken.parent)
    code = main(["plugin", "validate", "protein", "--with", str(PLUGINS / "dna")])
    assert code == 1
    out = capsys.readouterr().out
    # This check exercises the error, the provisional notice and their source locations.
    blocks = [b for b in out.rstrip().split("\n\n") if "[legacy-source-spelling]" not in b]
    assert "\n\n".join(blocks).splitlines() == [
        "protein/types/protein.yaml:13:45: error: `Da` isn't a UCUM unit. [unknown-unit]",
        " 13 |   molecular_weight: { type: quantity, unit: Da, display_unit: ku, computed: true,"
        " indexed: true }",
        "    |                                             ^",
        "  hint: `u` is the unified atomic mass unit (the dalton); `g/mol` is molar mass.",
        "",
        "protein/types/sample.yaml:12:3: notice: `draws.purposes` is provisional: a minor "
        "release of Iki may change its shape, with a codemod and a release note. "
        "[provisional-key]",
        " 12 |   purposes: { qa_sampling: { drawn_by: [qa] } }",
        "    |   ^",
        "  hint: Use it if you need it, and read each release's notes before upgrading.",
        "",
        "1 error in protein.",
    ]


def test_each_problem_names_its_own_file(
    broken: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for script in ("fetch.py", "imports.py"):
        (broken / "scripts" / script).unlink()
    monkeypatch.chdir(broken.parent)
    assert main(["plugin", "validate", "protein", "--with", str(PLUGINS / "dna")]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert sorted(line.split(":")[0] for line in lines if ": error: " in line) == [
        "protein/actions/fetch_proteins.yaml",
        "protein/actions/import_proteins.yaml",
        "protein/types/protein.yaml",
    ]


def test_warnings_pass_unless_strict(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plugin = tmp_path / "acme"
    plugin.mkdir()
    (plugin / "plugin.yaml").write_text(
        "apiVersion: iki/v1\nkind: Plugin\nname: acme/lab\nversion: 1.0.0\niki: '>=0.1'\n"
        "settings:\n  api_key: { type: string, required: false }\n"
    )
    assert main(["plugin", "validate", str(plugin)]) == 0
    out = capsys.readouterr().out
    assert "warning: `api_key` looks like a secret." in out
    assert out.endswith(
        "✓ acme/lab 1.0.0 is valid, with 1 warning. It loaded:\n"
        "  plugin.yaml    1 setting, 0 lab roles, 0 writers\n"
        "  types/         0 entity types, 0 lab lists, 0 extensions\n"
        "  groups/        0 field groups\n"
        "  actions/       0 actions\n"
        "  environments/  0 environments\n"
        "  workflows/     0 workflows\n"
        "  triggers/      0 triggers\n"
        "  components/    0 components\n"
        "  procedures/    0 review procedures\n"
        "  starters/      0 starters\n"
    )
    assert main(["plugin", "validate", str(plugin), "--strict"]) == 1


def test_checks_settings_values(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    values = tmp_path / "dna.yaml"
    values.write_text("ncbi_email: lab@example.com\n")
    assert main(["plugin", "validate", str(PLUGINS / "dna"), "--settings", str(values)]) == 0
    values.write_text("ncbi_emial: lab@example.com\n")
    assert main(["plugin", "validate", str(PLUGINS / "dna"), "--settings", str(values)]) == 1
    out = capsys.readouterr().out
    assert "error: The acme/dna plugin has no setting `ncbi_emial`. [unknown-setting]" in out
    assert "hint: Did you mean `ncbi_email`?" in out
    assert "error: The acme/dna plugin needs `ncbi_email` to be set. [missing-setting]" in out


def test_json_output(broken: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["plugin", "validate", str(broken), "--with", str(PLUGINS / "dna"), "--format", "json"]
    )
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False
    assert report["plugin"] is None
    assert report["errors"] == 1
    assert report["warnings"] == 0
    (notice,) = (n for n in report["notices"] if n["code"] == "provisional-key")
    assert (notice["code"], notice["severity"], notice["path"]) == (
        "provisional-key",
        "notice",
        ["draws", "purposes"],
    )
    assert report["problems"] == [
        {
            "code": "unknown-unit",
            "severity": "error",
            "message": "`Da` isn't a UCUM unit.",
            "hint": "`u` is the unified atomic mass unit (the dalton); `g/mol` is molar mass.",
            "file": "types/protein.yaml",
            "line": 13,
            "column": 45,
            "path": ["fields", "molecular_weight", "unit"],
        }
    ]
    assert main(["plugin", "validate", str(PLUGINS / "dna"), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["plugin"] == {
        "name": "acme/dna",
        "version": "1.2.0",
        "types": [
            "acme/dna.DNASequence",
            "acme/dna.Plasmid",
            "acme/dna.Sequence",
            "acme/dna.Vector",
        ],
        "extensions": [],
        "settings": ["max_sequence_length", "ncbi_email"],
        "actions": [],
        "environments": [],
        "workflows": [],
        "triggers": [],
        "components": [],
        "groups": [],
        "procedures": [],
        "starters": [],
        "roles": [],
        "writers": [],
    }


def test_github_annotations(
    broken: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(broken.parent)
    main(["plugin", "validate", "protein", "--with", str(PLUGINS / "dna"), "--format", "github"])
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if "title=legacy-source-spelling" not in line
    ]
    assert lines == [
        "::error file=protein/types/protein.yaml,line=13,col=45,title=unknown-unit::"
        "`Da` isn't a UCUM unit.%0A`u` is the unified atomic mass unit (the dalton); "
        "`g/mol` is molar mass.",
        "::notice file=protein/types/sample.yaml,line=12,col=3,title=provisional-key::"
        "`draws.purposes` is provisional: a minor release of Iki may change its shape, with a "
        "codemod and a release note.%0AUse it if you need it, and read each release's notes "
        "before upgrading.",
        "1 error in protein.",
    ]


def test_problems_without_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plugin", "validate", str(tmp_path / "nope"), "--format", "github"]) == 1
    assert capsys.readouterr().out.startswith("::error file=")
    assert main(["plugin", "validate", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "error: There's no plugin.yaml here, so this isn't a plugin." in out


def test_colors_when_asked(
    broken: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    main(["plugin", "validate", str(broken), "--with", str(PLUGINS / "dna")])
    assert "\033[1;31merror\033[0m" in capsys.readouterr().out
    main(["plugin", "validate", str(PLUGINS / "dna")])
    assert "\033[1;32m✓\033[0m" in capsys.readouterr().out


def test_plugin_alone_prints_its_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plugin"]) == 0
    assert "validate" in capsys.readouterr().out


def test_a_misplaced_manifest_fails_and_the_counts_show_what_was_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workflow under a misspelt directory is an error, not a plugin valid without it."""
    plugin = tmp_path / "lab"
    shutil.copytree(PLUGINS / "protein", plugin)
    (plugin / "workflows").rename(plugin / "worklfows")
    monkeypatch.chdir(tmp_path)
    assert main(["plugin", "validate", "lab", "--with", str(PLUGINS / "dna")]) == 1
    out = capsys.readouterr().out
    misplaced = [line for line in out.splitlines() if "[misplaced-manifest]" in line]
    assert len(misplaced) == 6
    assert misplaced[0].startswith("lab/worklfows/")
    assert ": error: Iki reads workflows only from files under workflows/" in misplaced[0]
    assert "  hint: Move it to a file under workflows/." in out
    assert out.endswith("6 errors in lab.\n")

    (plugin / "worklfows").rename(plugin / "workflows")
    assert main(["plugin", "validate", "lab", "--with", str(PLUGINS / "dna")]) == 0
    assert "  workflows/     6 workflows\n" in capsys.readouterr().out


def test_json_lists_what_was_loaded_of_each_kind(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["plugin", "validate", str(PLUGINS / "protein"), "--with", str(PLUGINS / "dna")]
    assert main([*args, "--format", "json"]) == 0
    loaded = json.loads(capsys.readouterr().out)["plugin"]
    assert len(loaded["workflows"]) == 6
    assert (len(loaded["groups"]), len(loaded["procedures"]), len(loaded["starters"])) == (1, 1, 1)
    assert len(loaded["roles"]) == 3
    assert loaded["writers"] == []
