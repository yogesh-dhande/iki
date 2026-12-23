"""The record of passing live runs, what's due, and the release gate: checked against a
repository made here, and against this one's record and its server's cloud modules."""

import dataclasses
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import iki_live
import live_runs
import pytest
import yaml

REPO = live_runs.REPO


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - argv built here
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def entry(
    cloud: str, sha: str, started: str = "2026-11-17T10:00:00Z", variant: str | None = None
) -> live_runs.Entry:
    """A passing run, of the variant its cloud requires unless told another."""
    return live_runs.Entry(
        cloud=cloud,
        commit=sha,
        started=started,
        duration_seconds=3600,
        cost_usd=2.5,
        suite_version="1",
        checks=["test_web_pods_are_ready_with_their_database"],
        variant=live_runs.REQUIRED_VARIANT.get(cloud, "") if variant is None else variant,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_a_cloud_is_due_after_a_relevant_change_and_not_after_another(repo: Path) -> None:
    tested = commit(
        repo, {"deploy/aws/main.tf": "a", "deploy/gcp/main.tf": "a", "README.md": "a"}, "1"
    )
    record = repo / "runs.json"
    live_runs.append(entry("aws", tested), record)
    live_runs.append(entry("gcp", tested), record)
    commit(repo, {"README.md": "b", "runs.json": record.read_text()}, "docs, and the record")
    verdicts = {v.cloud: v for v in live_runs.due("HEAD", repo, record)}
    assert not verdicts["aws"].due and not verdicts["gcp"].due

    commit(repo, {"deploy/aws/main.tf": "b"}, "aws")
    verdicts = {v.cloud: v for v in live_runs.due("HEAD", repo, record)}
    assert verdicts["aws"].due and verdicts["aws"].paths == ["deploy/aws/main.tf"]
    assert "deploy/aws/main.tf" in verdicts["aws"].text()
    assert not verdicts["gcp"].due

    # The chart is every cloud's.
    commit(repo, {"deploy/helm/iki/values.yaml": "x"}, "chart")
    assert all(v.due for v in live_runs.due("HEAD", repo, record))


@pytest.mark.parametrize(
    "path",
    [
        "deploy/helm/iki/templates/maintenance-cronjob.yaml",
        "deploy/live/iki_live.py",
        "deploy/sql/create-database-roles.sql",
        "server/src/iki_server/core/db_roles.py",
        "server/src/iki_server/core/import_statistics.py",
        "server/src/iki_server/core/migrations/0014_analyze_import.py",
        "server/src/iki_server/core/management/commands/check_restore.py",
        "server/src/iki_server/core/restore.py",
    ],
)
def test_a_recovery_change_makes_every_cloud_due(repo: Path, path: str) -> None:
    tested = commit(repo, {path: "a"}, "tested")
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)

    commit(repo, {path: "b"}, "change recovery")
    assert all(v.due and v.paths == [path] for v in live_runs.due("HEAD", repo, record))


def test_a_change_to_what_the_backend_run_runs_makes_every_cloud_due(repo: Path) -> None:
    """The action's script runs on each cloud's nodes, in the worker the run tests too."""
    script = "plugins/protein/scripts/proteins.py"
    worker = "worker/crates/iki-worker/src/files.rs"
    tested = commit(repo, {script: "a", worker: "a", "plugins/other/x.py": "a"}, "1")
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)
    commit(repo, {"plugins/other/x.py": "b"}, "a plugin no run installs")
    assert not any(v.due for v in live_runs.due("HEAD", repo, record))
    for path in (script, worker):
        commit(repo, {path: path}, path)
        assert all(v.due and path in (v.paths or []) for v in live_runs.due("HEAD", repo, record))


def test_documentation_under_watched_paths_does_not_make_clouds_due(repo: Path) -> None:
    tested = commit(
        repo,
        {
            "deploy/aws/modules/network/main.tf": "old network",
            "deploy/gcp/README.md": "old docs",
        },
        "tested",
    )
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)
    commit(
        repo,
        {
            "deploy/aws/modules/network/README.md": "docs for this module",
            "deploy/gcp/README.md": "updated docs",
            "deploy/helm/iki/docs/examples/values.yaml": "documented example",
            "plugins/dna/docs/diagram.svg": "<svg/>",
        },
        "docs only",
    )
    assert all(not v.due and v.paths == [] for v in live_runs.due("HEAD", repo, record))

    git(repo, "mv", "deploy/aws/modules/network/main.tf", "deploy/helm/iki/docs/example.tf")
    commit(repo, {}, "remove an active module file by moving it into docs")
    verdicts = {v.cloud: v for v in live_runs.due("HEAD", repo, record)}
    assert verdicts["aws"].paths == ["deploy/aws/modules/network/main.tf"]
    assert not verdicts["gcp"].due


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock",
        "worker/Cargo.lock",
        "worker/Cargo.toml",
        "worker/rust-toolchain.toml",
        "cli/src/iki_cli/deploy.py",
        "cli/src/iki_cli/workers.py",
        "scripts/build-plasmid-tools-wasm.sh",
        "scripts/build-oligo-checks-wasm.sh",
        "plugins/plasmid/data/plasmid-tools.wasm.sha256",
        "plugins/dna/data/oligo-checks.wasm.sha256",
        "worker/.cargo/config.toml",
        "worker/crates/iki-wasm/src/lib.rs",
        ".dockerignore",
    ],
)
def test_a_change_to_what_the_images_are_built_from_makes_every_cloud_due(
    repo: Path, path: str
) -> None:
    """Each build input makes both clouds due even when it is the only change."""
    tested = commit(repo, {path: "a", "README.md": "a"}, "1")
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)
    commit(repo, {path: "b"}, path)
    assert all(v.due and v.paths == [path] for v in live_runs.due("HEAD", repo, record))


def image_inputs(dockerfile: str, target: str) -> set[str]:
    """Local COPY/ADD sources of a named stage and its local producers."""
    sources: dict[str, set[str]] = {}
    producers: dict[str, set[str]] = {}
    stage = ""
    text = (REPO / dockerfile).read_text()
    for line in text.replace("\\\n", " ").splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) != 2:
            continue
        keyword, body = fields
        instruction = keyword.upper()
        if instruction == "FROM":
            base, alias, stage = (arg for arg in shlex.split(body) if not arg.startswith("--"))
            assert alias.upper() == "AS", line
            sources[stage] = set()
            producers[stage] = {base}
        elif instruction in {"COPY", "ADD"}:
            operands = shlex.split(body)
            while operands and operands[0].startswith("--"):
                flag = operands.pop(0)
                if flag.startswith("--from="):
                    producer = flag.removeprefix("--from=")
                    assert not producer.isdecimal(), f"Name the producer stage in {line}"
                    producers[stage].add(producer)
                    break
            else:
                assert len(operands) >= 2, line
                sources[stage].update(operands[:-1])

    assert target in sources, f"{dockerfile} has no {target} stage"
    found: set[str] = set()
    seen: set[str] = set()
    pending = [target]
    while pending:
        stage = pending.pop()
        if stage in seen:
            continue
        seen.add(stage)
        for source in sources[stage]:
            path = REPO / source
            assert path.exists(), f"{dockerfile} has an unrecognized context input: {source}"
            found.add(f"{source.rstrip('/')}/" if path.is_dir() else source)
        pending.extend(producers[stage] & sources.keys())
    return found


@pytest.mark.parametrize(
    ("dockerfile", "target"),
    [
        ("worker/Dockerfile", "runtime"),
        ("server/Dockerfile", "verified-wasm"),
    ],
)
def test_what_the_images_copy_in_is_relevant(dockerfile: str, target: str) -> None:
    """Each input to these images must count toward both clouds' live receipts."""
    sources = image_inputs(dockerfile, target)
    assert "worker/Cargo.lock" in sources
    for cloud in live_runs.CLOUDS:
        missing = sorted(source for source in sources if not covered(source, cloud))
        assert not missing, f"{dockerfile} {target}: list these in RELEVANT[{cloud!r}]: {missing}"


def test_a_cloud_never_tested_is_due(repo: Path) -> None:
    commit(repo, {"a": "a"}, "1")
    (gcp, aws) = sorted(
        live_runs.due("HEAD", repo, repo / "none.json"), key=lambda v: v.cloud, reverse=True
    )
    assert gcp.due and aws.due and gcp.entry is None
    assert "no passing run" in gcp.text()


def stage_entries(sha: str) -> list[live_runs.StageEntry]:
    return [
        live_runs.StageEntry(
            cloud=cloud,
            stage=stage,
            major=major,
            commit=sha,
            started="2026-12-13T10:00:00Z",
            duration_seconds=1800,
            cost_usd=1.25,
            result_file=f"stage-{stage.lower()}-1/{cloud}-results.json",
            result_sha256="a" * 64,
            cost_reports={
                scope: {
                    "file": (
                        f"stage-{stage.lower()}-1/"
                        f"{'gcp-' if cloud == 'gcp' else ''}{scope}/{cloud}-cost.json"
                    ),
                    "usd": 0.04,
                }
                for scope in ("source", "recovery")
            },
        )
        for cloud in live_runs.CLOUDS
        for stage, major in live_runs.STANDBY_STAGES
    ]


# The SQL fixtures used by A and D exercise these server modules. Check in a
# fresh interpreter because the rest of the suite loads the full web app.
FIXTURE_MODULES = (
    "backup_health",
    "management.commands.standby_subscription",
    "recovery_authority",
    "recovery_standby",
    "standby_credentials",
    "standby_metrics",
    "standby_publisher",
    "standby_seed",
    "standby_subscription",
    "standby_transport",
    "standby_verify",
)


def test_standby_sql_fixtures_do_not_load_app_grants() -> None:
    subprocess.run(  # noqa: S603 - this interpreter, the fixture's imports
        [
            sys.executable,
            "-c",
            """
import importlib
import sys

import django

django.setup()
for module in sys.argv[1:]:
    importlib.import_module("iki_server.core." + module)
assert "iki_server.core.db_roles" not in sys.modules
""",
            *FIXTURE_MODULES,
        ],
        env={
            **os.environ,
            "PYTHONPATH": str(REPO / "server/tests"),
            "DJANGO_SETTINGS_MODULE": "iki_test_settings",
            "IKI_TEST_PLUGINS": "0",
        },
        check=True,
    )


@pytest.mark.parametrize(
    ("change", "omit", "late"),
    [
        (None, None, []),
        ("deploy/gcp/scripts/prepare-standby-serving.sh", None, ["gcp B"]),
        ("deploy/gcp/production/outputs.tf", None, ["gcp B"]),
        (
            "deploy/live/standby_wal_reserve.py",
            None,
            ["gcp A PG17", "gcp A PG18", "aws A PG17", "aws A PG18"],
        ),
        (
            "server/src/iki_server/core/standby_verify.py",
            None,
            [
                "gcp A PG17",
                "gcp A PG18",
                "gcp B",
                "gcp C",
                "aws A PG17",
                "aws A PG18",
                "aws B",
                "aws C",
            ],
        ),
        ("deploy/live/standby_promotion_evidence.py", None, ["gcp B", "aws B"]),
        *[
            (path, None, ["gcp B", "aws B"])
            for path in (
                "server/tests/real_server.py",
                "server/tests/iki_test_plugins.py",
                "server/tests/iki_test_compute.json",
                "server/src/iki_server/manage.py",
                "server/src/iki_server/core/management/commands/serve.py",
                "server/src/iki_server/tasks/management/commands/tasks.py",
                "server/src/iki_server/core/management/commands/recovery_mode.py",
                "server/src/iki_server/asgi.py",
                "server/src/iki_server/urls.py",
                "server/src/iki_server/observability/telemetry.py",
                "server/src/iki_server/mcp/runtime.py",
                "spec/src/iki_spec/wasm.py",
            )
        ],
        ("server/src/iki_server/api/worker.py", None, ["gcp B", "aws B"]),
        ("server/src/iki_server/runs/worker_auth.py", None, ["gcp B", "aws B"]),
        ("server/tests/test_62ao_drain_audit.py", None, []),
        *[
            (
                path,
                None,
                [
                    "gcp A PG17",
                    "gcp A PG18",
                    "gcp B",
                    "gcp C",
                    "gcp D",
                    "aws A PG17",
                    "aws A PG18",
                    "aws B",
                    "aws C",
                    "aws D",
                ],
            )
            for path in (
                "server/src/iki_server/settings.py",
                "server/tests/iki_test_settings.py",
                "server/src/iki_server/observability/logging.py",
                "server/src/iki_server/core/standby_drain.py",
                "server/src/iki_server/core/recovery_authority.py",
                "server/src/iki_server/core/standby_operations.py",
                "server/src/iki_server/core/standby_metrics.py",
            )
        ],
        ("server/src/iki_server/web/standby_conflict.py", None, ["gcp B", "aws B"]),
        ("deploy/live/standby_apply_lag.py", None, ["gcp A PG18", "aws A PG18"]),
        ("deploy/helm/iki/tests/test_chart.py", None, []),
        ("deploy/aws/modules/database/tests/database.tftest.hcl", None, []),
        ("deploy/gcp/modules/database/tests/recovery.tftest.hcl", None, []),
        ("deploy/gcp/recovery-standby/tests/ownership.tftest.hcl", None, []),
        ("deploy/gcp/scripts/restore-database.sh", None, []),
        ("deploy/gcp/recovery-standby/docs/provider.md", None, []),
        ("web/packages/sdk/openapi.json", None, []),
        ("web/packages/sdk/src/schema.ts", None, []),
        ("sdk/python/src/iki/schema.py", None, []),
        ("server/tests/standby_exercise.py", None, ["gcp C", "aws C"]),
        ("server/tests/org_world.py", None, ["gcp B", "gcp C", "aws B", "aws C"]),
        ("server/src/iki_server/health.py", None, ["gcp B", "aws B"]),
        ("server/src/iki_server/core/db_roles.py", None, ["gcp B", "gcp C", "aws B", "aws C"]),
        *[
            (
                f"server/src/{app}/migrations/0001_initial.py",
                None,
                ["gcp B", "gcp C", "aws B", "aws C"],
            )
            for app in ("iki_server/runs", "iki_server/new_app", "iki_plugin_iki__core")
        ],
        (
            "server/src/iki_server/core/migrations/0013_example.py",
            None,
            [
                "gcp B",
                "gcp C",
                "aws B",
                "aws C",
            ],
        ),
        ("deploy/helm/iki/templates/_helpers.tpl", None, ["gcp B", "aws B"]),
        (None, ("aws", "A", 17), ["aws A PG17"]),
        (None, ("gcp", "D", 18), ["gcp D"]),
    ],
)
def test_independent_standby_stages_gate_the_clouds(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str | None,
    omit: tuple[str, str, int] | None,
    late: list[str],
) -> None:
    tested = commit(repo, {live_runs.STANDBY_SUITE: "stage runner"}, "tested")
    entries = [
        dataclasses.asdict(receipt)
        for receipt in stage_entries(tested)
        if (receipt.cloud, receipt.stage, receipt.major) != omit
    ]
    commit(repo, {"deploy/live-standby-runs.json": json.dumps(entries)}, "record the stages")
    if change:
        commit(repo, {change: "new"}, "affect one stage")
    monkeypatch.setattr(live_runs, "REPO", repo)
    assert [result.label for result in live_runs.due() if result.due] == late
    assert live_runs.main(["due", "--strict"]) == bool(late)
    output = capsys.readouterr().out
    if change:
        assert (change in output) == bool(late)
    assert live_runs.main(["gate", "HEAD"]) == bool(late)


def test_standby_suite_does_not_count_a_full_replica_receipt(repo: Path) -> None:
    tested = commit(repo, {live_runs.STANDBY_SUITE: "stage runner"}, "tested")
    legacy = repo / "live-runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), legacy)
    verdicts = live_runs.due("HEAD", repo, legacy)
    assert len(verdicts) == 2 * len(live_runs.STANDBY_STAGES)
    assert all(verdict.due and verdict.entry is None for verdict in verdicts)


def test_only_a_run_of_an_ancestor_counts(repo: Path) -> None:
    base = commit(repo, {"a": "a"}, "1")
    git(repo, "checkout", "-qb", "side")
    side = commit(repo, {"deploy/aws/x.tf": "side"}, "side")
    git(repo, "checkout", "-q", "main")
    commit(repo, {"b": "b"}, "2")
    record = repo / "runs.json"
    live_runs.append(entry("aws", side), record)
    (aws,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "aws"]
    assert aws.due and aws.entry is None
    # Nor of a commit the repository doesn't have.
    live_runs.append(entry("aws", "f" * 40), record)
    (aws,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "aws"]
    assert aws.due and aws.entry is None
    live_runs.append(entry("aws", base, "2026-11-16T10:00:00Z"), record)
    (aws,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "aws"]
    assert not aws.due and aws.entry is not None and aws.entry.commit == base


def test_the_gate_names_what_is_missing_and_a_dry_run_never_fails(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tested = commit(repo, {"deploy/gcp/x.tf": "a"}, "1")
    record = repo / "runs.json"
    live_runs.append(entry("gcp", tested), record)
    commit(repo, {"runs.json": record.read_text()}, "record")
    git(repo, "tag", "v1.0.0")
    monkeypatch.setattr(live_runs, "REPO", repo)
    monkeypatch.setattr(live_runs, "RECORD", record)
    assert live_runs.main(["gate", "v1.0.0"]) == 1
    out = capsys.readouterr().out
    assert "missing: aws" in out and "gcp: not due" in out
    assert live_runs.main(["gate", "v1.0.0", "--dry-run"]) == 0
    assert "A dry run" in capsys.readouterr().out
    live_runs.append(entry("aws", tested), record)
    assert live_runs.main(["gate", "v1.0.0"]) == 0
    assert live_runs.main(["due", "--strict"]) == 0


def test_a_run_of_a_tree_with_changes_tested_no_commit(repo: Path) -> None:
    sha = commit(repo, {"a": "a"}, "1")
    assert live_runs.clean_head(repo) == sha
    (repo / "a").write_text("changed")
    assert live_runs.clean_head(repo) is None
    (repo / "a").write_text("a")
    (repo / "new").write_text("untracked")
    assert live_runs.clean_head(repo) is None


def test_an_entry_holds_only_what_it_should(tmp_path: Path) -> None:
    record = tmp_path / "runs.json"
    with pytest.raises(ValueError, match="full SHA"):
        live_runs.append(entry("aws", "abc"), record)
    with pytest.raises(ValueError, match="cloud"):
        live_runs.append(entry("azure", "a" * 40), record)
    record.write_text(json.dumps([{**dataclasses.asdict(entry("aws", "a" * 40)), "account": "1"}]))
    with pytest.raises(ValueError, match="exactly"):
        live_runs.load(record)


def test_only_an_aws_run_that_checked_both_tier_states_counts(repo: Path) -> None:
    """AWS's suite can run with the regional recovery tier off, on, or off then on (ADR
    0368): only a run of the last checked both, so only it counts for the gate."""
    tested = commit(repo, {"deploy/aws/x.tf": "a"}, "1")
    record = repo / "runs.json"
    for variant in ("", "database_replica=off", "database_replica=on"):
        live_runs.append(entry("aws", tested, variant=variant), record)
        (aws,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "aws"]
        assert aws.due and aws.entry is None, variant
        assert "no passing run with database_replica=then-on" in aws.text()
    live_runs.append(entry("aws", tested, "2026-11-16T10:00:00Z"), record)
    (aws,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "aws"]
    assert not aws.due and aws.entry is not None
    assert "database_replica=then-on" in aws.text()
    # Google Cloud's suite has one variant, and requires none.
    live_runs.append(entry("gcp", tested), record)
    (gcp,) = [v for v in live_runs.due("HEAD", repo, record) if v.cloud == "gcp"]
    assert not gcp.due


def test_a_variant_is_recorded_only_when_there_is_one(tmp_path: Path) -> None:
    record = tmp_path / "runs.json"
    live_runs.append(entry("gcp", "a" * 40), record)
    live_runs.append(entry("aws", "b" * 40), record)
    gcp, aws = json.loads(record.read_text())
    assert "variant" not in gcp and aws["variant"] == "database_replica=then-on"
    # Entries from before variants were recorded still load.
    assert [e.variant for e in live_runs.load(record)] == ["", "database_replica=then-on"]
    with pytest.raises(ValueError, match="variant"):
        live_runs.append(entry("aws", "c" * 40, variant="tier on"), record)


def test_the_record_is_written_as_prettier_writes_it(tmp_path: Path) -> None:
    record = tmp_path / "runs.json"
    live_runs.append(entry("aws", "a" * 40), record)
    text = record.read_text()
    assert text.startswith('[\n  {\n    "cloud": "aws",\n')
    assert '    "checks": ["test_web_pods_are_ready_with_their_database"],\n' in text
    assert text.endswith('    "variant": "database_replica=then-on"\n  }\n]\n')
    long = [f"test_{c * 30}" for c in "abc"]
    assert live_runs.pretty({"checks": long}) == (
        '{\n  "checks": [\n' + ",\n".join(f'    "{c}"' for c in long) + "\n  ]\n}"
    )
    # The line's end counts: 80 columns fit, 81 don't.
    fits = {"k": ["x" * 69]}
    assert live_runs.pretty(fits) == '{\n  "k": ["' + "x" * 69 + '"]\n}'
    assert "\n    " in live_runs.pretty({"k": ["x" * 70]})


def test_this_repositorys_record_is_well_formed() -> None:
    """Every entry has exactly the fields, a full SHA, and nothing of an account's."""
    text = live_runs.RECORD.read_text()
    entries = live_runs.load()
    for e in entries:
        assert not e.problems(), e
    assert text == live_runs.pretty([e.row() for e in entries]) + "\n"
    # No AWS account ID, email address or token, in anything but the commits' SHAs.
    rest = json.dumps([{**dataclasses.asdict(e), "commit": ""} for e in entries])
    assert not re.search(r"\d{12}|@|ya29\.|eyJ", rest)


#: Server modules that touch a cloud's SDK but are every cloud's, and why.
SHARED_SERVER_MODULES = {
    # Turns the storage backend's errors into API responses; nothing cloud-specific.
    "server/src/iki_server/api/v1.py",
    # Reports the storage backend's errors while a bundle's files are checked, as v1.py does.
    "server/src/iki_server/bundles/applying.py",
    # The provisioner's command: it runs whichever fleets are configured.
    "server/src/iki_server/runs/management/commands/provision.py",
    # The one-server installer's check of a new S3-compatible store; no cloud deploy runs it.
    "server/src/iki_server/core/installer_settings.py",
}


def cloud_modules() -> dict[str, set[str]]:
    """The server's and the worker's code that's one cloud's: what imports its SDK, or is
    named for its services (ec2_*, s3_*, gce_*, gcs_*), or reads its metadata server."""
    found: dict[str, set[str]] = {"aws": set(), "gcp": set()}
    for path in sorted((REPO / "server/src").rglob("*.py")):
        name = path.relative_to(REPO).as_posix()
        text = path.read_text()
        if re.search(r"^\s*(import|from) (boto3|botocore)\b", text, re.M) or re.match(
            r"(ec2|s3)(_|\.py$)", path.name
        ):
            found["aws"].add(name)
        if re.search(r"^\s*(import|from) google\b", text, re.M) or re.match(
            r"(gce|gcs)(_|\.py$)", path.name
        ):
            found["gcp"].add(name)
    for path in sorted((REPO / "worker/crates").rglob("*.rs")):
        name = path.relative_to(REPO).as_posix()
        text = path.read_text()
        if "169.254.169.254" in text:
            found["aws"].add(name)
        if "metadata.google.internal" in text:
            found["gcp"].add(name)
    return found


def covered(name: str, cloud: str) -> bool:
    return any(
        name == p or (p.endswith("/") and name.startswith(p)) for p in live_runs.RELEVANT[cloud]
    )


def test_every_module_of_one_cloud_is_relevant_to_its_live_test() -> None:
    """A new module for a cloud (a provisioner, a storage backend) changes what that cloud's
    live test should cover: list it in live_runs.RELEVANT, so make live-due and the release
    gate see changes to it."""
    for cloud, modules in cloud_modules().items():
        missing = sorted(m for m in modules - SHARED_SERVER_MODULES if not covered(m, cloud))
        assert not missing, f"list these in live_runs.RELEVANT[{cloud!r}]: {missing}"


def test_what_the_runs_install_and_run_is_relevant_to_every_cloud() -> None:
    """Every plugin the harness installs, with the script of the action it runs: a plugin
    added to the runs, or another action run, would otherwise change nothing that's due."""
    plugins = [f"plugins/{name}/plugin.yaml" for name in iki_live.PLUGINS]
    plugin, action = iki_live.ACTION.removeprefix("iki/").split(".")
    manifest = yaml.safe_load(
        (REPO / "plugins" / plugin / "actions" / f"{action}.yaml").read_text()
    )
    scripts = [
        f"plugins/{plugin}/{arg.removeprefix('./')}"
        for arg in manifest["command"]
        if arg.startswith("./")
    ]
    assert scripts, manifest["command"]
    for path in [*plugins, *scripts]:
        assert (REPO / path).is_file(), path
        for cloud in live_runs.CLOUDS:
            assert covered(path, cloud), f"list {path} in live_runs.RELEVANT[{cloud!r}]"


def test_every_relevant_path_exists() -> None:
    """A path renamed away would quietly cover nothing."""
    for cloud, paths in live_runs.RELEVANT.items():
        for path in paths:
            assert (REPO / path).exists(), f"{cloud}: {path} doesn't exist"
    assert all(not p.startswith("deploy/live-runs") for p in live_runs.SHARED)


# Keep the pairs usable in CI's shallow checkout. These are the actual locked
# artifacts with unrelated packages and edges pruned (see the commit IDs).
PAIRS = tomllib.loads(Path(__file__).with_name("lock_pairs.toml").read_text())
MATRIX = {
    ".github/workflows/publish.yml": "jobs: {build: {strategy: {matrix: {arch: [amd64, arm64]}}}}"
}


def locked_python_package(name: str, bumped: bool) -> str:
    p = PAIRS[name]["after" if bumped else "before"]
    return f"""
[[package]]
name = "{name}"
version = "{p["version"]}"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "{p["url"]}", hash = "{p["hash"]}" }}
"""


def python_build(bump: str = "") -> dict[str, str]:
    lock = """version = 1
revision = 5
requires-python = ">=3.12"

[[package]]
name = "workspace"
version = "1"
source = { virtual = "." }

[package.dev-dependencies]
image = [{ name = "server", extra = ["api"] }]
dev = [{ name = "django-stubs" }, { name = "pandas" }]

[[package]]
name = "server"
version = "1"
source = { editable = "server" }
[package.optional-dependencies]
api = [{ name = "httpx2" }, { name = "pandas", marker = "sys_platform == 'win32'" }]
"""
    for name in ("django-stubs", "pandas", "httpx2"):
        lock += locked_python_package(name, name == bump)
    return python_workspace(lock, "api", ["django-stubs", "pandas"])


def python_workspace(lock: str, extra: str, dev: list[str]) -> dict[str, str]:
    return {
        **MATRIX,
        "pyproject.toml": f"""[project]
name = "workspace"
version = "1"
requires-python = ">=3.12"
[dependency-groups]
image = ["server[{extra}]"]
dev = {json.dumps(dev)}
""",
        "server/Dockerfile": "ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:abc\n"
        "RUN uv sync --locked --only-group image --no-editable\n",
        "uv.lock": lock,
    }


def web_build(bump: str = "") -> dict[str, str]:
    tool = PAIRS["prettier"]["after" if bump == "prettier" else "before"]
    dep = PAIRS["@noble/hashes"]["after" if bump == "@noble/hashes" else "before"]
    return {
        **MATRIX,
        "server/Dockerfile": "RUN pnpm --filter @example/app build:web\n",
        "web/package.json": '{"name":"@example/app","dependencies":{"lib":"workspace:*"}}',
        "lib/package.json": '{"name":"lib","dependencies":{"@noble/hashes":"^2"}}',
        "pnpm-lock.yaml": f"""---
lockfileVersion: '9.0'
importers:
  .: {{packageManagerDependencies: {{}}}}
---
lockfileVersion: '9.0'
importers:
  web:
    dependencies:
      lib: {{version: 'link:../lib'}}
    devDependencies:
      prettier: {{version: '{tool["version"]}'}}
  lib:
    dependencies:
      '@noble/hashes': {{version: '{dep["version"]}'}}
packages:
  'prettier@{tool["version"]}':
    resolution: {{integrity: {tool["integrity"]}}}
  '@noble/hashes@{dep["version"]}':
    resolution: {{integrity: {dep["integrity"]}}}
snapshots:
  'prettier@{tool["version"]}': {{}}
  '@noble/hashes@{dep["version"]}': {{}}
""",
    }


def cargo_build(home: Path, bump: str = "", group: str = "dev-dependencies") -> dict[str, str]:
    # Use Cargo's real resolver offline. The local directory source needs only
    # crate manifests, a target and a record of each original registry checksum.
    vendor = home / "vendor"
    vendor.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        f'[source.crates-io]\nreplace-with = "fixture"\n[source.fixture]\ndirectory = "{vendor}"\n'
    )
    lock = """version = 4
[[package]]
name = "worker"
version = "1.0.0"
dependencies = ["sha2", "proptest"]
"""
    for name in ("sha2", "proptest"):
        p = PAIRS[name]["after" if bump == name else "before"]
        version = p["version"]
        crate = vendor / f"{name}-{version}"
        (crate / "src").mkdir(parents=True, exist_ok=True)
        (crate / "src/lib.rs").touch()
        (crate / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "{version}"')
        (crate / ".cargo-checksum.json").write_text(
            json.dumps({"package": p["checksum"], "files": {}})
        )
        lock += f"""
[[package]]
name = "{name}"
version = "{version}"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "{p["checksum"]}"
"""
    return {
        **MATRIX,
        "worker/Cargo.lock": lock,
        "worker/Cargo.toml": '[workspace]\nmembers = ["crates/worker"]\nresolver = "3"',
        "worker/crates/worker/src/lib.rs": "",
        "worker/crates/worker/Cargo.toml": f"""[package]
name = "worker"
version = "1.0.0"
[dependencies]
sha2 = "0.11"
[{group}]
proptest = "={version}"
""",
        "worker/rust-toolchain.toml": (REPO / "worker/rust-toolchain.toml").read_text(),
        "worker/Dockerfile": 'RUN target="$(uname -m)-unknown-linux-musl" && '
        'cargo build --locked --target "$target" -p worker',
        "server/Dockerfile": "RUN /src/scripts/build-demo-wasm.sh\n",
        "scripts/build-demo-wasm.sh": "cargo build -p worker --target wasm32-unknown-unknown",
    }


def build_pair(
    repo: Path, monkeypatch: pytest.MonkeyPatch, bump: str
) -> tuple[dict[str, str], dict[str, str]]:
    if bump in {"sha2", "proptest"}:
        home = repo.with_name(repo.name + "-cargo")
        monkeypatch.setenv("CARGO_HOME", str(home))
        return cargo_build(home), cargo_build(home, bump)
    if bump in {"prettier", "@noble/hashes"}:
        return web_build(), web_build(bump)
    return python_build(), python_build(bump)


@pytest.mark.parametrize(
    ("bump", "due"),
    [
        ("django-stubs", False),
        ("pandas", False),
        ("httpx2", True),
        ("prettier", False),
        ("@noble/hashes", True),
        ("proptest", False),
        ("sha2", True),
    ],
)
def test_locked_builds_and_strict_gate(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bump: str,
    due: bool,
) -> None:
    before, after = build_pair(repo, monkeypatch, bump)
    tested = commit(repo, before, "tested")
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)
    commit(repo, after, bump)
    monkeypatch.setattr(live_runs, "REPO", repo)
    monkeypatch.setattr(live_runs, "RECORD", record)
    assert live_runs.main(["due", "--strict"]) == int(due)
    output = capsys.readouterr().out
    pair = PAIRS[bump]
    assert output.count(f"{bump} {pair['before']['version']} → {pair['after']['version']}") == 2, (
        output
    )
    assert ("ignored" in output) == (not due)
    assert live_runs.main(["gate", "HEAD"]) == int(due)
    assert live_runs.main(["due"]) == 0


def record_standby_passes(repo: Path, files: dict[str, str]) -> None:
    tested = commit(repo, {**files, live_runs.STANDBY_SUITE: "stage runner"}, "tested")
    entries = [dataclasses.asdict(receipt) for receipt in stage_entries(tested)]
    commit(repo, {"deploy/live-standby-runs.json": json.dumps(entries)}, "record the stages")


def test_forced_colour_does_not_change_the_resolved_sets(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CI sets FORCE_COLOR even when capturing stdout for a machine reader.
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("CARGO_TERM_COLOR", "always")
    git(repo, "config", "color.ui", "always")
    git(repo, "config", "color.diff", "always")
    before, after = build_pair(repo, monkeypatch, "proptest")
    python = python_build()
    before["server/Dockerfile"] += python["server/Dockerfile"]
    record_standby_passes(repo, {**python, **before})
    commit(
        repo,
        {
            "uv.lock": python_build("django-stubs")["uv.lock"],
            "worker/Cargo.lock": after["worker/Cargo.lock"],
            "worker/crates/worker/Cargo.toml": after["worker/crates/worker/Cargo.toml"],
        },
        "update Python and Rust development tools",
    )
    monkeypatch.setattr(live_runs, "REPO", repo)
    verdicts = live_runs.due()
    assert len(verdicts) == 10
    for verdict in verdicts:
        assert not verdict.due, verdict.text()
        assert "django-stubs" in verdict.text()
        if verdict.label.endswith(" B"):
            assert "proptest" in verdict.text()


@pytest.mark.parametrize(
    ("bump", "watchers", "due"),
    [
        ("django-stubs", 10, False),
        ("httpx2", 10, True),
        ("proptest", 2, False),
        ("sha2", 2, True),
        ("@noble/hashes", 0, False),
    ],
)
def test_standby_stages_compare_only_the_locks_they_use(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bump: str,
    watchers: int,
    due: bool,
) -> None:
    before, after = build_pair(repo, monkeypatch, bump)
    record_standby_passes(repo, before)
    commit(repo, after, bump)
    monkeypatch.setattr(live_runs, "REPO", repo)
    verdicts = live_runs.due()
    assert len(verdicts) == 10
    changed = [v.label for v in verdicts if v.due]
    if bump == "sha2":
        assert changed == ["gcp B", "aws B"]
    else:
        assert len(changed) == (10 if due else 0)
    assert live_runs.main(["due", "--strict"]) == int(due)
    output = capsys.readouterr().out
    assert output.count(f"({'due' if due else 'ignored'}):") == watchers, output
    assert output.count(f"{bump} ") == watchers, output
    assert live_runs.main(["gate", "HEAD"]) == int(due)


@pytest.mark.parametrize(("tools", "driver"), [(True, False), (False, True), (True, True)])
def test_python_dev_update_can_also_change_the_server_driver(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tools: bool,
    driver: bool,
) -> None:
    # #787 raised a dev requirement on psycopg. The image also selects it
    # through the server's c extra. Keep the two sides of the update separable.
    def lock(playwright: bool, psycopg: bool) -> str:
        return (
            """version = 1
revision = 5
requires-python = ">=3.12"

[[package]]
name = "workspace"
version = "1"
source = { virtual = "." }
[package.dev-dependencies]
image = [{ name = "server", extra = ["c"] }]
dev = [{ name = "playwright" }, { name = "psycopg" }]

[[package]]
name = "server"
version = "1"
source = { editable = "server" }
[package.optional-dependencies]
c = [{ name = "psycopg", extra = ["c"] }]
"""
            + locked_python_package("playwright", playwright)
            + locked_python_package("psycopg", psycopg)
            + '[package.optional-dependencies]\nc = [{ name = "psycopg-c" }]\n'
            + locked_python_package("psycopg-c", psycopg)
        )

    files = python_workspace(lock(False, False), "c", ["playwright", "psycopg"])
    record_standby_passes(repo, files)
    commit(repo, {"uv.lock": lock(tools, driver)}, "update the development group")
    monkeypatch.setattr(live_runs, "REPO", repo)
    assert live_runs.main(["due", "--strict"]) == int(driver)
    output = capsys.readouterr().out
    if driver:
        assert output.count("psycopg 3.3.9 → 3.3.10") == 10
        assert output.count("psycopg-c 3.3.9 → 3.3.10") == 10
        assert "playwright" not in output
    else:
        assert output.count("playwright 1.65.3 → 1.66.0") == 10
        assert output.count(": current:") == 10


def test_ignored_lock_does_not_hide_a_changed_standby_path(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_standby_passes(repo, python_build())
    path = "server/src/iki_server/core/standby_drain.py"
    commit(repo, {**python_build("django-stubs"), path: "new"}, "change drain and dev tools")
    monkeypatch.setattr(live_runs, "REPO", repo)
    verdicts = live_runs.due()
    assert len(verdicts) == 10
    assert all(v.paths == [path] and "uv.lock (ignored)" in v.text() for v in verdicts)
    assert live_runs.main(["due", "--strict"]) == 1


def test_cargo_other_targets_and_wasm(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = repo.with_name(repo.name + "-cargo")
    monkeypatch.setenv("CARGO_HOME", str(home))
    for target, due in (("windows", False), ('target_arch = "wasm32"', True)):
        group = f"target.'cfg({target})'.dependencies"
        tested = commit(repo, cargo_build(home, group=group), "before")
        commit(repo, cargo_build(home, "proptest", group), "after")
        verdict = live_runs.verdict("gcp", "HEAD", [entry("gcp", tested)], repo)
        assert verdict.due == due, verdict.text()
        assert "proptest 1.9.0 → 1.12.0" in verdict.text()


@pytest.mark.parametrize("problem", ["invalid", "unknown", "group", "hash", "source"])
def test_lock_failures_and_same_version_changes_are_due(
    repo: Path, problem: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = python_build()
    if problem == "group":
        files["server/Dockerfile"] = files["server/Dockerfile"].replace(
            "group image", "group missing"
        )
    tested = commit(repo, files, "tested")
    lock = files["uv.lock"]
    changes = {
        "invalid": "not a lock",
        "unknown": lock.replace("revision = 5", "revision = 99"),
        "group": python_build("django-stubs")["uv.lock"],
        "hash": lock.replace(PAIRS["httpx2"]["before"]["hash"], "sha256:" + "0" * 64),
        "source": lock.replace("pypi.org", "example.org"),
    }
    record = repo / "runs.json"
    for cloud in live_runs.CLOUDS:
        live_runs.append(entry(cloud, tested), record)
    commit(repo, {"uv.lock": changes[problem]}, problem)
    monkeypatch.setattr(live_runs, "REPO", repo)
    monkeypatch.setattr(live_runs, "RECORD", record)
    assert live_runs.main(["due", "--strict"]) == 1
    output = capsys.readouterr().out
    assert output.count("uv.lock (due)") == 2
    if problem in {"hash", "source"}:
        assert "httpx2" in output
    else:
        assert "could not resolve" in output


def test_each_receipt_compares_only_its_build_inputs(repo: Path) -> None:
    files = {**python_build(), **web_build()}
    files["server/Dockerfile"] += python_build()["server/Dockerfile"]
    tested = commit(repo, files, "tested")
    commit(
        repo,
        {
            "uv.lock": python_build("django-stubs")["uv.lock"],
            "pnpm-lock.yaml": web_build("@noble/hashes")["pnpm-lock.yaml"],
        },
        "two bumps",
    )
    python_only = live_runs.changed(tested, "HEAD", ("uv.lock",), repo)
    assert not python_only.paths
    assert len(python_only.notes) == 1 and "django-stubs" in python_only.notes[0]
    serving = live_runs.changed(tested, "HEAD", ("uv.lock", "pnpm-lock.yaml"), repo)
    assert serving.paths == ["pnpm-lock.yaml"]
    assert len(serving.notes) == 2
    assert any("@noble/hashes" in note for note in serving.notes)


def test_the_same_package_can_ship_from_another_group(repo: Path) -> None:
    files = python_build()
    files["server/Dockerfile"] = files["server/Dockerfile"].replace("group image", "group dev")
    tested = commit(repo, files, "image selects dev")
    bumped = commit(repo, {"uv.lock": python_build("pandas")["uv.lock"]}, "pandas")
    commit(repo, {"uv.lock": files["uv.lock"]}, "reverted")
    # The comparison must use the requested Git objects even after checkout moves on.
    verdict = live_runs.verdict("aws", bumped, [entry("aws", tested)], repo)
    assert verdict.due and "pandas 3.1.1 → 3.1.2" in verdict.text()
    assert not live_runs.verdict("aws", "HEAD", [entry("aws", tested)], repo).due


@pytest.mark.parametrize("platform", ["win_amd64", "manylinux_2_28_aarch64"])
def test_wheel_hash_changes_only_count_for_image_targets(repo: Path, platform: str) -> None:
    files = python_build()
    wheel = f"https://example.org/httpx2-2.16.2-cp314-cp314-{platform}.whl"
    lock = files["uv.lock"] + f'wheels = [{{ url = "{wheel}", hash = "sha256:{"1" * 64}" }}]\n'
    tested = commit(repo, {**files, "uv.lock": lock}, "wheel")
    commit(repo, {"uv.lock": lock.replace("1" * 64, "2" * 64)}, "changed wheel")
    verdict = live_runs.verdict("gcp", "HEAD", [entry("gcp", tested)], repo)
    assert verdict.due == platform.startswith("manylinux")
    assert "could not resolve" not in verdict.text()
