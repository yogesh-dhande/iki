"""A plugin author tests committed records with the same pins as the deployment."""

import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest
from test_plugin_migrations import git, made

from iki_cli import fetch
from iki_cli.main import main

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/inspection
version: 1.0.0
iki: ">=0.1"
roles:
  inspector: { label: Inspector }
  reviewer: { label: Reviewer }
"""

TYPE = """\
apiVersion: iki/v1
kind: EntityType
name: Inspection
label: Inspection
schema_version: 1
hrid: { prefix: INSP }
fields:
  reading: { type: int, required: true }
  witness: { type: person }
  status:
    type: state
    initial: draft
    states:
      draft: { label: Draft, set_by: [inspector] }
      submitted:
        label: Submitted
        set_by: [inspector]
        guards:
          ready:
            check: record.reading >= 2
            message: At least two readings are needed.
rules:
  positive:
    check: record.reading > 0
    fields: [reading]
    message: Use a positive reading.
review:
  needs: { final: [approved, released] }
  guards:
    evidence:
      on: [approved, released]
      check: record.reading >= 3
      message: Record enough evidence before signing.
notifications:
  submitted:
    label: Submitted for review
    event: changed
    field: status
    to: submitted
    notify: { roles: [reviewer] }
    message:
      title_template: Inspection submitted
      body_template: An inspection is ready for review.
"""

PROCEDURE = """\
apiVersion: iki/v1
kind: ReviewProcedure
name: inspection
version: 1
label: Inspection review
slots:
  inspector: { label: Inspector }
states:
  recorded:
    label: Recorded
    set_by: inspector
  approved:
    label: Approved
    set_by: inspector
    locks: true
    signature: { meaning: approval }
    maker: true
  released:
    label: Released
    set_by: inspector
    locks: true
    signature: { meaning: verification }
    independent_of: [creator, editors]
flows:
  research:
    label: Research
    summary: The person who made the inspection approves it.
    route: [recorded, approved]
  independent:
    label: Independent
    summary: Another inspector verifies and releases the record.
    route: [recorded, released]
"""

SCENARIOS = """\
apiVersion: iki/v1
kind: RecordTest
name: submit_and_sign
people:
  maker: { project_role: editor, roles: [acme/inspection.inspector, acme/inspection.reviewer] }
  colleague: { project_role: editor, roles: [acme/inspection.inspector, acme/inspection.reviewer] }
  observer: { project_role: viewer }
review:
  acme/inspection.Inspection:
    procedure: acme/inspection.inspection@1
    flow: research
    binding: { inspector: acme/inspection.inspector }
steps:
  - do: create
    as: maker
    record: inspection
    type: acme/inspection.Inspection
    values: { reading: 1, witness: { $person: colleague } }
    expect: { revision: 1, author: maker, values: { review: recorded } }
  - do: edit
    as: maker
    record: inspection
    values: { reading: 0 }
    expect:
      error: { code: invalid, rule: positive }
      revision: 1
      values: { reading: 1 }
  - do: edit
    as: observer
    record: inspection
    values: { reading: 2 }
    expect: { error: { code: forbidden }, revision: 1 }
  - do: state
    as: maker
    record: inspection
    field: status
    state: submitted
    expect:
      error: { code: guard_refused, guard: ready }
      values: { status: draft }
      notifications: { acme/inspection.Inspection.submitted: [] }
  - do: sign
    as: maker
    record: inspection
    field: review
    state: approved
    expect: { error: { code: refused, message: Record enough evidence }, revision: 1 }
  - do: edit
    as: maker
    record: inspection
    values: { reading: 3 }
  - do: state
    as: maker
    record: inspection
    field: status
    state: submitted
    expect:
      values: { status: submitted }
      notifications: { acme/inspection.Inspection.submitted: [colleague] }
  - do: state
    as: maker
    record: inspection
    field: review
    state: approved
    expect: { error: { code: signatures_required }, revision: 3 }
  - do: sign
    as: colleague
    record: inspection
    field: review
    state: approved
    expect: { error: { code: refused }, values: { review: recorded } }
  - do: sign
    as: maker
    record: inspection
    field: review
    state: approved
    expect: { signature: approval, revision: 4, author: maker, values: { review: approved } }
"""


def test_author_record_scenarios_use_pinned_plugins_and_the_server(
    tmp_path: Path,
    _postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository = tmp_path / "sources"
    installed = repository / "inspection"
    (installed / "types").mkdir(parents=True)
    (installed / "procedures").mkdir()
    (installed / "plugin.yaml").write_text(PLUGIN)
    declared = installed / "types" / "inspection.yaml"
    declared.write_text(TYPE)
    (installed / "procedures" / "inspection.yaml").write_text(PROCEDURE)
    made(installed, "--no-input", cwd=tmp_path)
    git(repository, "init", "-q")
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "Working inspection")
    pin = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - git on the test path
        cwd=repository,
        text=True,
    ).strip()
    declared.write_text(TYPE.replace("record.reading > 0", "record.reading > 100"))
    root = tmp_path / "author"
    (root / "tests").mkdir(parents=True)
    (root / "plugin.yaml").write_text(
        PLUGIN.split("roles:")[0].replace("acme/inspection", "acme/author")
    )
    (root / "tests" / "inspection.yaml").write_text(SCENARIOS)
    independent = (
        SCENARIOS[: SCENARIOS.index("  - do: edit")]
        .replace("name: submit_and_sign", "name: independent_release")
        .replace("flow: research", "flow: independent")
        .replace("reading: 1", "reading: 3")
    )
    (root / "tests" / "independent.yaml").write_text(
        independent
        + """\
  - do: sign
    as: maker
    record: inspection
    field: review
    state: released
    expect: { error: { code: refused }, revision: 1 }
  - do: sign
    as: colleague
    record: inspection
    field: review
    state: released
    expect:
      signature: verification
      revision: 2
      author: colleague
      values: { review: released }
"""
    )
    # Same aliases and identities as the first test, but the author expects the wrong signer
    # meaning. The later scenario must reach the assertion in its own rolled-back project.
    (root / "tests" / "wrong_meaning.yaml").write_text(
        SCENARIOS.replace("submit_and_sign", "wrong_meaning").replace(
            "signature: approval", "signature: review"
        )
    )
    source = "https://plugins.example.invalid/inspection.git"
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{repository.as_uri()}"]\n\tinsteadOf = {source}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(fetch, "PROTOCOLS", ("file", "https"))
    monkeypatch.delenv("IKI_TEST_DATABASE_URL", raising=False)
    lock = tmp_path / "plugins.lock.yaml"
    lock.write_text(
        "apiVersion: iki/v1\nkind: PluginLock\nplugins:\n"
        f"  - {{ name: acme/inspection, state: active, git: {source}, "
        f"sha: {pin}, path: inspection }}\n"
    )

    command = [
        "plugin",
        "test",
        str(root),
        "--lock",
        str(lock),
        "--cache",
        str(tmp_path / "cache"),
        "--worker",
        "/no-worker-needed",
    ]
    assert main([*command, "-k", "submit_and_sign"]) == 1
    assert "record tests need PostgreSQL" in capsys.readouterr().err
    base = urlsplit(_postgres_url)
    separator = "&" if base.query else ""
    database = base._replace(query=f"{base.query}{separator}dbname={base.path[1:]}").geturl()
    assert main([*command, "--database", database]) == 1
    checked = capsys.readouterr()
    assert "ok      submit_and_sign (tests/inspection.yaml)" in checked.out, (
        checked.out + checked.err
    )
    assert "FAILED  wrong_meaning (tests/wrong_meaning.yaml)" in checked.out
    assert "Signature meaning: expected 'review', got 'approval'." in checked.out
    assert "ok      independent_release (tests/independent.yaml)" in checked.out
    assert "2 of 3 record tests passed." in checked.out
    assert pin in checked.out and "acme/inspection" in checked.out
    with psycopg.connect(_postgres_url) as connection:
        assert (
            connection.execute(
                "SELECT datname FROM pg_database WHERE datname ~ '^iki_records_'"
            ).fetchall()
            == []
        )
