"""The release manifest covers source bytes, local module calls, and the built anchor."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import first_party_lock
import pytest
import yaml
from release_manifest import ANCHOR_TABLE, DRY_RUN_DIGEST, SERVER_PROJECT, generate, git, inventory

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
AWS = "deploy/aws/modules"
GCP = "deploy/gcp/modules"
TAG = "v0.2.0"
DIGEST = "sha256:" + "a" * 64
FIRST_PARTY = "sha256:" + "f" * 64
FIRST_PARTY_WORKER = "sha256:" + "e" * 64
#: The first-party server and worker images' digests (ADRs 0400 and 0402).
IMAGES: dict[str, Any] = {
    "first_party_server_image_digest": FIRST_PARTY,
    "first_party_worker_image_digest": FIRST_PARTY_WORKER,
}
SOURCE = "server/src/iki_server/anchors/migrations/0002_iki_0_2.py"
REPORT = {
    "version": "0.2.0",
    "app_label": "iki_anchors",
    "migration_name": "0002_iki_0_2",
    "sha256": hashlib.sha256(b"# anchor\n").hexdigest(),
    "after": {"iki_core": "0002_more"},
    "lts_lines": ["0.1"],
}


def write(repo: Path, path: str, data: str | bytes) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data.encode() if isinstance(data, str) else data)


def commit(repo: Path) -> None:
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "Release sources")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "config", "user.name", "CI")
    git(tmp_path, "config", "user.email", "ci@example.com")
    git(tmp_path, "config", "commit.gpgsign", "false")
    write(tmp_path, SERVER_PROJECT, '[project]\nversion = "0.2.0"\n')
    write(
        tmp_path,
        ANCHOR_TABLE,
        json.dumps(
            {
                "anchors": [
                    {"release": "0.1", "migration": "0001_iki_0_1", "after": {}, "lts": True},
                    {
                        "release": "0.2",
                        "migration": REPORT["migration_name"],
                        "after": REPORT["after"],
                        "lts": False,
                    },
                ]
            }
        ),
    )
    write(tmp_path, SOURCE, b"# anchor\n")
    write(tmp_path, f"{AWS}/network/main.tf", 'resource "fake" "one" {}')
    write(tmp_path, f"{AWS}/network/tests/exact bytes.dat", b"\x00\r\n\xff")
    write(tmp_path, f"{GCP}/network/main.tf", "")
    # Two of Iki's plugins, and a directory with no manifest, which isn't one.
    write(tmp_path, "plugins/plasmid/plugin.yaml", "name: iki/plasmid\n")
    write(tmp_path, "plugins/dna/plugin.yaml", "name: iki/dna\n")
    write(tmp_path, "plugins/README.md", "Iki's plugins\n")
    commit(tmp_path)
    git(tmp_path, "tag", "--annotate", TAG, "-m", TAG)
    return tmp_path


def test_exact_bytes_and_sorted_paths_are_deterministic(repo: Path) -> None:
    first = generate(repo, REPORT, TAG, DIGEST, **IMAGES)
    write(repo, f"{AWS}/network/ignored.tf", "this file is untracked")
    write(repo, f"{AWS}/not-a-module/README.md", "this directory has no configuration")
    assert (
        generate(
            repo,
            dict(reversed(list(REPORT.items()))),
            TAG,
            DIGEST,
            **IMAGES,
        )
        == first
    )
    manifest = json.loads(first)
    lock = first_party_lock.lock_text(repo, manifest["commit"])
    assert manifest == {
        "schema_version": 1,
        "tag": TAG,
        "version": "0.2.0",
        "commit": git(repo, "rev-parse", "HEAD").decode().strip(),
        "migration_anchor": {
            "app_label": "iki_anchors",
            "migration_name": "0002_iki_0_2",
            "path": SOURCE,
            "sha256": REPORT["sha256"],
            "server_image_digest": DIGEST,
        },
        "first_party": {
            "server_image_digest": FIRST_PARTY,
            "worker_image_digest": FIRST_PARTY_WORKER,
            "plugin_lockfile_sha256": first_party_lock.sha256(lock),
            "plugins": ["iki/dna", "iki/plasmid"],
        },
        "lts_lines": ["0.1"],
        "modules": [
            {
                "path": f"{AWS}/network",
                "files": [
                    {
                        "path": path,
                        "sha256": hashlib.sha256(
                            (repo / AWS / "network" / path).read_bytes()
                        ).hexdigest(),
                    }
                    for path in ("main.tf", "tests/exact bytes.dat")
                ],
                "dependencies": [],
            },
            {
                "path": f"{GCP}/network",
                "files": [{"path": "main.tf", "sha256": hashlib.sha256(b"").hexdigest()}],
                "dependencies": [],
            },
        ],
    }
    assert first.endswith(b"\n")


def test_dependencies_come_from_effective_module_calls(repo: Path) -> None:
    base = f"{AWS}/network"
    write(
        repo,
        f"{base}/main.tf",
        """
      # module "ignored" { source = "../missing" }
      module "sibling" {
        source = "../sibling"
      }
      module "inside" { source = "./child" }
      module "remote" { source = "example/module/cloud" }
      module "overridden" { source = "../missing" }
      locals { source = "../not_a_module" }
      """,
    )
    write(repo, f"{base}/prefer.tf", 'module "wrong" { source = "../missing" }')
    write(repo, f"{base}/prefer.tofu", 'module "replaced" { source = "../sibling" }')
    write(
        repo,
        f"{base}/change_override.tf.json",
        '{"module": {"overridden": {"source": "../another"}}}',
    )
    write(repo, f"{base}/tests/fixture/main.tf", 'module "test_only" { source = "../missing" }')
    write(
        repo, f"{base}/child/main.tf.json", '{"module": {"peer":{"source":"../../another/child"}}}'
    )
    write(repo, f"{AWS}/sibling/main.tf", "")
    write(repo, f"{AWS}/another/main.tf", "")
    write(repo, f"{AWS}/another/child/main.tf", "")
    commit(repo)

    unsigned = json.loads(generate(repo, REPORT, None, None, dry_run=True))
    modules = {module["path"]: module for module in unsigned["modules"]}
    assert modules[base]["dependencies"] == [f"{AWS}/another", f"{AWS}/sibling"]
    assert f"{base}/child" not in modules
    assert unsigned["migration_anchor"]["server_image_digest"] == DRY_RUN_DIGEST
    assert unsigned["first_party"]["server_image_digest"] == DRY_RUN_DIGEST
    assert unsigned["first_party"]["worker_image_digest"] == DRY_RUN_DIGEST


@pytest.mark.parametrize(
    "source", ["../../production", "../../../../../outside", "/outside/module"]
)
def test_rejects_sources_outside_packaged_modules(repo: Path, source: str) -> None:
    write(repo, f"{AWS}/network/main.tf", f'module "outside" {{ source = {json.dumps(source)} }}')
    commit(repo)
    with pytest.raises(ValueError, match=r"outside the packaged modules|absolute or invalid"):
        generate(repo, REPORT, None, None, dry_run=True)


def test_rejects_dynamic_sources(repo: Path) -> None:
    write(repo, f"{AWS}/network/main.tf", 'module "dynamic" { source = var.module_source }')
    commit(repo)
    with pytest.raises(ValueError, match="literal string"):
        generate(repo, REPORT, None, None, dry_run=True)


@pytest.mark.parametrize("symlink_at", ["tracked file", "untracked file", "directory"])
def test_rejects_symlinks(repo: Path, symlink_at: str) -> None:
    module = repo / AWS / "network"
    if symlink_at == "directory":
        module.rename(repo / "other")
        module.symlink_to(repo / "other", target_is_directory=True)
    else:
        path = module / "main.tf"
        path.unlink()
        path.symlink_to(repo / GCP / "network/main.tf")
        if symlink_at == "tracked file":
            commit(repo)
    with pytest.raises(ValueError, match=r"mode 120000|without symlinks"):
        generate(repo, REPORT, None, None, dry_run=True)


def test_rejects_a_modified_checkout_even_with_an_unchanged_index(repo: Path) -> None:
    path = f"{AWS}/network/main.tf"
    git(repo, "update-index", "--assume-unchanged", "--", path)
    write(repo, path, "# modified\n")
    with pytest.raises(ValueError, match="differs from HEAD"):
        generate(repo, REPORT, TAG, DIGEST, **IMAGES)


def test_prerelease_uses_the_tag_spelling_and_accepts_normalized_image_metadata(repo: Path) -> None:
    version = "0.2.0-rc.1"
    tag = f"v{version}"
    write(repo, SERVER_PROJECT, f'[project]\nversion = "{version}"\n')
    commit(repo)
    git(repo, "tag", tag)
    manifest = json.loads(
        generate(
            repo,
            {**REPORT, "version": "0.2.0rc1"},
            tag,
            DIGEST,
            **IMAGES,
        )
    )
    assert manifest["version"] == version
    assert manifest["tag"] == tag


def test_rejects_a_tag_pointing_at_another_commit(repo: Path) -> None:
    write(repo, "README.md", "New commit")
    commit(repo)
    with pytest.raises(ValueError, match="does not point to HEAD"):
        generate(repo, REPORT, TAG, DIGEST, **IMAGES)


@pytest.mark.parametrize("digest", [None, "sha256:bad", DRY_RUN_DIGEST])
def test_tag_requires_a_real_digest(repo: Path, digest: str | None) -> None:
    with pytest.raises(ValueError, match="signed server OCI index"):
        generate(repo, REPORT, TAG, digest, **IMAGES)


@pytest.mark.parametrize("kind", ["server", "worker"])
@pytest.mark.parametrize("digest", [None, "sha256:bad", DRY_RUN_DIGEST])
def test_tag_requires_real_first_party_digests(repo: Path, kind: str, digest: str | None) -> None:
    with pytest.raises(ValueError, match=f"signed first-party {kind} OCI index"):
        generate(
            repo, REPORT, TAG, DIGEST, **{**IMAGES, f"first_party_{kind}_image_digest": digest}
        )


def test_the_first_party_lock_pins_every_plugin_to_the_release_commit(repo: Path) -> None:
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    lock = yaml.safe_load(first_party_lock.lock_text(repo, head))
    assert lock["apiVersion"] == "iki/v1" and lock["kind"] == "PluginLock"
    assert lock["plugins"] == [
        {
            "name": f"iki/{name}",
            "git": first_party_lock.REPOSITORY,
            "path": f"plugins/{name}",
            "sha": head,
            "state": "active",
        }
        for name in ("dna", "plasmid")
    ]
    with pytest.raises(ValueError, match="full commit"):
        first_party_lock.lock_text(repo, head[:12])


@pytest.mark.parametrize(
    "change",
    [
        {"after": {"iki_core": "0001_old"}},
        {"sha256": "b" * 64},
        {"migration_name": "0001_iki_0_1"},
        {"version": "0.2.1"},
        {"lts_lines": []},
        {"lts_lines": ["0.1", "0.2"]},
    ],
)
def test_rejects_a_different_anchor_in_the_release_build(
    repo: Path, change: dict[str, object]
) -> None:
    with pytest.raises(ValueError, match="Built server migration anchor does not match"):
        generate(repo, {**REPORT, **change}, TAG, DIGEST, **IMAGES)


def test_an_lts_release_lists_its_own_line_after_the_earlier_ones(repo: Path) -> None:
    data = json.loads((repo / ANCHOR_TABLE).read_bytes())
    data["anchors"][-1]["lts"] = True
    write(repo, ANCHOR_TABLE, json.dumps(data))
    commit(repo)
    git(repo, "tag", "--force", "--annotate", TAG, "-m", TAG)
    lines = ["0.1", "0.2"]
    manifest = json.loads(generate(repo, {**REPORT, "lts_lines": lines}, TAG, DIGEST, **IMAGES))
    assert manifest["lts_lines"] == lines
    with pytest.raises(ValueError, match="Built server migration anchor does not match"):
        generate(repo, REPORT, TAG, DIGEST, **IMAGES)


@pytest.mark.parametrize("lts", [None, "yes"])
def test_rejects_an_anchor_that_doesnt_say_whether_it_starts_an_lts_line(
    repo: Path, lts: str | None
) -> None:
    data = json.loads((repo / ANCHOR_TABLE).read_bytes())
    if lts is None:
        del data["anchors"][0]["lts"]
    else:
        data["anchors"][0]["lts"] = lts
    write(repo, ANCHOR_TABLE, json.dumps(data))
    commit(repo)
    with pytest.raises(ValueError, match="must say whether its release starts an LTS line"):
        generate(repo, REPORT, None, None, dry_run=True)


def test_rejects_an_anchor_table_from_a_previous_release(repo: Path) -> None:
    table = ANCHOR_TABLE
    data = json.loads((repo / table).read_bytes())
    data["anchors"].pop()
    write(repo, table, json.dumps(data))
    commit(repo)
    with pytest.raises(ValueError, match="needs its own latest anchor"):
        generate(repo, REPORT, None, None, dry_run=True)


def test_candidate_manifest_binds_the_dry_run_version_to_the_built_anchor(repo: Path) -> None:
    candidate = "0.0.0-dryrun.17"
    release = json.loads(generate(repo, REPORT, TAG, DIGEST, **IMAGES))
    manifest = json.loads(
        generate(
            repo,
            REPORT,
            None,
            DIGEST,
            candidate_version=candidate,
            **IMAGES,
        )
    )
    assert manifest == {**release, "tag": f"v{candidate}", "version": candidate}
    with pytest.raises(ValueError, match="installer dry-run version"):
        generate(
            repo,
            REPORT,
            None,
            DIGEST,
            candidate_version="0.2.0",
            **IMAGES,
        )
    with pytest.raises(ValueError, match="SHA-256 digest"):
        generate(
            repo,
            REPORT,
            None,
            DRY_RUN_DIGEST,
            candidate_version=candidate,
            **IMAGES,
        )


def test_manifest_signing_is_shared_by_releases_and_installer_dry_runs() -> None:
    jobs = yaml.safe_load((WORKFLOWS / "release.yml").read_text())["jobs"]
    assert jobs["version"]["needs"] == "live-tests"
    manifest = jobs["sign-release-manifest"]
    assert manifest["needs"] == ["version", "iki-wasm"]
    assert manifest["if"] == "needs.version.outputs.publish == 'true' || inputs.installer_dry_run"
    assert manifest["permissions"]["actions"] == "read"
    assert manifest["permissions"]["id-token"] == manifest["permissions"]["attestations"] == "write"
    steps = manifest["steps"]
    generate = next(
        step for step in steps if "scripts/ci/release_manifest.py" in step.get("run", "")
    )
    assert generate["env"]["SERVER_IDENTITY"].endswith("/publish.yml@${{ github.ref }}")
    assert generate["if"] == "needs.version.outputs.publish == 'true'"
    assert generate["run"].index("fetch-release-server.sh") < generate["run"].index("cosign verify")
    assert generate["run"].index("gh attestation verify") < generate["run"].index(
        "release_manifest.py"
    )
    assert '--source-ref "$REF" --source-digest "$commit"' in generate["run"]
    # The first-party server and worker images are verified as the server's is, before the
    # manifest names them (ADRs 0400 and 0402).
    run = generate["run"]
    assert run.count("cosign verify") == 2 and run.count("gh attestation verify") == 2
    assert "for kind in server worker; do" in run
    assert run.index("iki-$kind-first-party@") < run.rindex("cosign verify")
    assert run.rindex("gh attestation verify") < run.index("--first-party-server-image-digest")
    assert run.rindex("gh attestation verify") < run.index("--first-party-worker-image-digest")
    sign = next(step for step in steps if "cosign sign-blob" in step.get("run", ""))
    candidate = next(
        step for step in steps if '--candidate-version "$VERSION"' in step.get("run", "")
    )
    assert candidate["if"] == "inputs.installer_dry_run"
    assert candidate["run"].index("docker buildx build") < candidate["run"].index(
        "server-release-anchor.sh"
    )
    assert steps.index(candidate) < steps.index(sign)
    attest = next(
        step for step in steps if "actions/attest-build-provenance@" in step.get("uses", "")
    )
    verify = next(step for step in steps if "cosign verify-blob" in step.get("run", ""))
    upload = next(step for step in steps if step.get("with", {}).get("name") == "release-manifest")
    file = attest["with"]["subject-path"]
    assert file == "dist/iki-release-manifest.json"
    assert f"file={file}" in sign["run"] and f"file={file}" in verify["run"]
    assert f"{file}.sigstore.json" in upload["with"]["path"]
    assert steps.index(generate) < steps.index(sign) < steps.index(attest) < steps.index(verify)
    assert steps.index(verify) < steps.index(upload)
    release = jobs["github-release"]
    assert release["if"] == "needs.version.outputs.publish == 'true'"
    assert "sign-release-manifest" in release["needs"]
    assert "release-manifest" in release["steps"][0]["with"]["pattern"]
    assert "dist/*" in release["steps"][1]["run"]


def test_the_installer_carries_the_manifests_bundle_and_the_release_checks_the_pair() -> None:
    """The installation keeps the pair the archive carries, so the release checks that pair
    against its own workflow identity before it publishes the archive."""
    steps = yaml.safe_load((WORKFLOWS / "release.yml").read_text())["jobs"]["installer"]["steps"]
    package = next(s for s in steps if "package_installer.py" in s.get("run", ""))
    assert (
        "--manifest-proof inputs/manifest/iki-release-manifest.json.sigstore.json" in package["run"]
    )
    verify = next(s for s in steps if s.get("name") == "Verify installer provenance")
    run = verify["run"]
    extracted = run.index('"iki-installer-$VERSION/iki-release-manifest.json.sigstore.json"')
    checked = run.index('cosign verify-blob "$packaged/iki-release-manifest.json"')
    assert steps.index(package) < steps.index(verify) and extracted < checked
    assert '--certificate-identity "$IDENTITY"' in run[checked:]
    assert verify["env"]["IDENTITY"] == "${{ github.server_url }}/${{ github.workflow_ref }}"


def test_server_handoff_follows_native_graph_checks_and_index_verification() -> None:
    jobs = yaml.safe_load((WORKFLOWS / "publish.yml").read_text())["jobs"]
    build = jobs["build"]
    assert set(build["strategy"]["matrix"]["arch"]) == {"amd64", "arm64"}
    check = next(
        step for step in build["steps"] if "server-release-anchor.sh" in step.get("run", "")
    )
    assert check["if"] == "matrix.image == 'iki-server' && github.ref_type == 'tag'"
    assert check["env"]["REF"].endswith("@${{ steps.build.outputs.digest }}")
    assert 'docker pull --platform "$PLATFORM" "$REF"' in check["run"]
    publish = jobs["publish"]["steps"]
    verify_at = next(i for i, step in enumerate(publish) if "cosign verify" in step.get("run", ""))
    compare_at = next(
        i for i, step in enumerate(publish) if "cmp release-anchor" in step.get("run", "")
    )
    upload_at = next(
        i
        for i, step in enumerate(publish)
        if step.get("with", {}).get("name") == "verified-server-index"
    )
    assert verify_at < compare_at < upload_at
    assert publish[upload_at]["if"] == check["if"]
    # The first-party server's and worker's indexes, which the manifest names as the
    # installer's images.
    first_party = "endsWith(matrix.image, '-first-party') && github.ref_type == 'tag'"
    match_at = next(
        i
        for i, step in enumerate(publish)
        if step.get("if") == first_party and "imagetools inspect --raw" in step.get("run", "")
    )
    handoff_at = next(
        i
        for i, step in enumerate(publish)
        if step.get("with", {}).get("name") == "verified-${{ matrix.image }}-index"
    )
    assert verify_at < match_at < handoff_at
    assert publish[handoff_at]["if"] == first_party
    images = jobs["publish"]["strategy"]["matrix"]["image"]
    assert {"iki-server-first-party", "iki-worker-first-party"} <= set(images)
    assert set(jobs["publish"]["needs"]) == {"build", "build-first-party"}
    built = jobs["build-first-party"]
    assert set(built["needs"]) == {"server-wasm", "build"}
    matrix = built["strategy"]["matrix"]
    assert matrix["kind"] == ["server", "worker"] and set(matrix["arch"]) == {"amd64", "arm64"}
    assert {row["arch"] for row in matrix["include"]} == {"amd64", "arm64"}
    [script] = [s for s in built["steps"] if "scripts/ci/first-party-image.sh" in s.get("run", "")]
    assert "push-by-digest=true" in script["run"]
    assert '"$KIND" "$STOCK"' in script["run"]
    # Each starts from the stock image of its kind, built for its platform.
    [stock] = [s for s in built["steps"] if s.get("with", {}).get("path", "").endswith("/stock")]
    assert stock["with"]["name"] == "built-${{ matrix.arch }}-iki-${{ matrix.kind }}"


def test_pull_requests_generate_an_unsigned_manifest_from_the_ci_server() -> None:
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]
    job = jobs["server-image"]
    steps = job["steps"]
    draft = next(step for step in steps if "--dry-run --built-anchor" in step.get("run", ""))
    build = next(step for step in steps if "--tag iki-server:ci --load" in step.get("run", ""))
    assert steps.index(build) < steps.index(draft)
    assert "scripts/ci/server-release-anchor.sh iki-server:ci" in draft["run"]
    assert draft["if"] == "github.event_name == 'pull_request'"
    assert job["permissions"] == {"contents": "read"}
    assert "server-image" in jobs["ci-ok"]["needs"]


def test_handoff_only_downloads_from_the_matching_tag_and_commit(tmp_path: Path) -> None:
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == api ]]; then cat "$RUNS"; else printf "%s\\n" "$@" >> "$DOWNLOAD"; fi\n'
    )
    gh.chmod(0o755)
    sha = "b" * 40
    runs = tmp_path / "runs.json"
    runs.write_text(
        json.dumps(
            {
                "workflow_runs": [
                    {"id": 1, "head_branch": "main", "head_sha": sha},
                    {"id": 2, "head_branch": TAG, "head_sha": "c" * 40},
                    {"id": 3, "head_branch": TAG, "head_sha": sha},
                ]
            }
        )
    )
    download = tmp_path / "download"
    script = ROOT / "scripts/ci/fetch-release-server.sh"
    args = ["OWN/REPO", TAG, sha, str(tmp_path / "artifact")]
    subprocess.run(  # noqa: S603 - our script with the recording gh above
        [str(script), *args],
        check=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "RUNS": str(runs),
            "DOWNLOAD": str(download),
        },
    )
    # The server's index and graph, then the first-party server's and worker's indexes
    # (ADRs 0400 and 0402).
    fetched = [
        ("verified-server-index", args[3]),
        ("verified-iki-server-first-party-index", f"{args[3]}/first-party-server"),
        ("verified-iki-worker-first-party-index", f"{args[3]}/first-party-worker"),
    ]
    assert download.read_text().splitlines() == [
        word
        for name, folder in fetched
        for word in ("run", "download", "3", "--repo", args[0], "--name", name, "--dir", folder)
    ]


def test_aws_external_key_reader_is_packaged_with_its_callers() -> None:
    packaged = {str(module["path"]): module for module in inventory(ROOT)}
    reader = f"{AWS}/key-reference"
    assert reader in packaged
    assert isinstance(files := packaged[reader]["files"], list)
    assert {"main.tf", "check_plan.py"} <= {entry["path"] for entry in files}
    for caller in ("cluster", "database", "network", "storage"):
        assert isinstance(dependencies := packaged[f"{AWS}/{caller}"]["dependencies"], list)
        assert reader in dependencies
