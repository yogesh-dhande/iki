"""Check that release packaging binds the chart, manifest and installer together."""

import ast
import json
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest
from fake_sigstore import FakeSigstore, sign_release
from package_installer import package_installer, validate_lock

INSTALLER = Path(__file__).resolve().parents[3] / "deploy" / "installer"
RELEASE_TIME = datetime(2026, 12, 4, tzinfo=UTC)
TAG = "v0.1.0"
OWNER_PLACEHOLDER = "example"
COMMIT = "a" * 40
IMAGE_DIGEST = "sha256:" + "b" * 64
FIRST_PARTY_DIGEST = "sha256:" + "f" * 64
WORKER_DIGEST = "sha256:" + "e" * 64
LOCK_SHA256 = "c" * 64
PLUGINS = ["iki/dna", "iki/oligo", "iki/plasmid", "iki/samples"]


def inputs(tmp_path: Path) -> tuple[Path, Path]:
    manifest = tmp_path / "iki-release-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tag": TAG,
                "version": TAG[1:],
                "commit": COMMIT,
                "migration_anchor": {"server_image_digest": IMAGE_DIGEST},
                "first_party": {
                    "server_image_digest": FIRST_PARTY_DIGEST,
                    "worker_image_digest": WORKER_DIGEST,
                    "plugin_lockfile_sha256": LOCK_SHA256,
                    "plugins": PLUGINS,
                },
                "lts_lines": ["0.1"],
            }
        )
    )
    sign_release(manifest)
    chart = tmp_path / "iki-0.1.0.tgz"
    chart.write_bytes(b"chart artifact from release CI")
    return chart, manifest


def proof(manifest: Path) -> Path:
    return manifest.with_name(f"{manifest.name}.sigstore.json")


def test_package_contains_release_inputs_and_install_plan(tmp_path: Path) -> None:
    chart, manifest = inputs(tmp_path)
    archive = package_installer(
        INSTALLER,
        chart,
        manifest,
        proof(manifest),
        tmp_path,
        tag=TAG,
        commit=COMMIT,
        repo="example/iki",
        now=RELEASE_TIME,
    )
    original = archive.read_bytes()
    assert archive.name == "iki-installer-0.1.0.tar.gz"
    assert archive.with_suffix(".gz.sha256").read_text() == (
        f"{sha256(original).hexdigest()}  {archive.name}\n"
    )
    with tarfile.open(archive) as tar:
        files = {}
        for entry in tar:
            assert entry.isfile() and entry.uid == entry.gid == 0
            assert entry.mode == 0o644
            directory, filename = entry.name.split("/", 1)
            assert directory == "iki-installer-0.1.0"
            stream = tar.extractfile(entry)
            assert stream is not None
            files[filename] = stream.read()
    info = json.loads(files.pop("release.json"))
    assert info == {
        "tag": TAG,
        "chart": chart.name,
        "chart_sha256": sha256(chart.read_bytes()).hexdigest(),
        # The installer runs the server with every first-party plugin (ADR 0400), and its
        # backend worker with the same plugins (ADR 0402).
        "server_image": f"ghcr.io/{OWNER_PLACEHOLDER}/iki-server-first-party@{FIRST_PARTY_DIGEST}",
        "worker_image": f"ghcr.io/{OWNER_PLACEHOLDER}/iki-worker-first-party@{WORKER_DIGEST}",
        "plugin_lockfile_sha256": LOCK_SHA256,
        "plugins": PLUGINS,
    }
    # The drill's fault injection is beside the installer in the repository, never in a release.
    assert (INSTALLER / "drill_faults.py").is_file() and "drill_faults.py" not in files
    assert files == {
        chart.name: chart.read_bytes(),
        manifest.name: manifest.read_bytes(),
        # The bundle the release signed it with, which the installation keeps.
        f"{manifest.name}.sigstore.json": proof(manifest).read_bytes(),
        "dependencies.json": (INSTALLER / "dependencies.json").read_bytes(),
        "install.py": (INSTALLER / "install.py").read_bytes(),
        "preflight.py": (INSTALLER / "preflight.py").read_bytes(),
        "systemd.py": (INSTALLER / "systemd.py").read_bytes(),
        "apt-lock.sh": (INSTALLER / "apt-lock.sh").read_bytes(),
        "backup.py": (INSTALLER / "backup.py").read_bytes(),
        "backup_pod.py": (INSTALLER / "backup_pod.py").read_bytes(),
        "upgrade.py": (INSTALLER / "upgrade.py").read_bytes(),
        "change_settings.py": (INSTALLER / "change_settings.py").read_bytes(),
    }
    package_installer(
        INSTALLER,
        chart,
        manifest,
        proof(manifest),
        tmp_path,
        tag=TAG,
        commit=COMMIT,
        repo="example/iki",
        now=RELEASE_TIME,
    )
    assert archive.read_bytes() == original

    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path, filter="data")
    shown = subprocess.run(
        [sys.executable, "-IB", "-W", "error", "install.py", "backup", "configure", "--help"],
        cwd=tmp_path / "iki-installer-0.1.0",
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert "--recovery-kit-out" in shown.stdout


def test_installer_modules_leave_package_metadata_to_the_import_system() -> None:
    for module in INSTALLER.rglob("*.py"):
        assigned = [
            node.lineno
            for node in ast.walk(ast.parse(module.read_text(), filename=str(module)))
            if isinstance(node, ast.Name)
            and node.id == "__package__"
            and isinstance(node.ctx, ast.Store)
        ]
        assert not assigned, f"{module} assigns __package__ on lines {assigned}"


def test_package_refuses_a_manifest_without_the_lts_lines(tmp_path: Path) -> None:
    chart, manifest = inputs(tmp_path)
    data = json.loads(manifest.read_bytes())
    del data["lts_lines"]
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="must list the LTS lines"):
        package_installer(
            INSTALLER,
            chart,
            manifest,
            proof(manifest),
            tmp_path,
            tag=TAG,
            commit=COMMIT,
            repo="example/iki",
            now=RELEASE_TIME,
        )
    assert not list(tmp_path.glob("*.tar.gz"))


@pytest.mark.parametrize(
    ("first_party", "message"),
    [
        (None, "must name the first-party server image"),
        ({"server_image_digest": "sha256:" + "0" * 64}, "published first-party server image"),
        ({"worker_image_digest": None}, "published first-party worker image"),
        ({"worker_image_digest": "sha256:" + "0" * 64}, "published first-party worker image"),
        ({"plugin_lockfile_sha256": "not-a-digest"}, "plugin lock digest"),
        ({"plugins": []}, "list the first-party image's plugins"),
        ({"plugins": ["iki/plasmid", "iki/dna"]}, "list the first-party image's plugins"),
        ({"plugins": ["acme/assays"]}, "list the first-party image's plugins"),
    ],
)
def test_package_refuses_a_manifest_without_its_first_party_image(
    tmp_path: Path, first_party: dict[str, object] | None, message: str
) -> None:
    chart, manifest = inputs(tmp_path)
    data = json.loads(manifest.read_bytes())
    if first_party is None:
        del data["first_party"]
    else:
        data["first_party"] |= first_party
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=message):
        package_installer(
            INSTALLER,
            chart,
            manifest,
            proof(manifest),
            tmp_path,
            tag=TAG,
            commit=COMMIT,
            repo="example/iki",
            now=RELEASE_TIME,
        )
    assert not list(tmp_path.glob("*.tar.gz"))


@pytest.mark.parametrize("bundle", ["missing", "another manifest's", "unsigned"])
def test_package_refuses_a_manifest_without_the_bundle_that_signs_it(
    tmp_path: Path, bundle: str
) -> None:
    chart, manifest = inputs(tmp_path)
    signed = proof(manifest)
    if bundle == "missing":
        signed.unlink()
    elif bundle == "another manifest's":
        other = tmp_path / "other" / manifest.name
        other.parent.mkdir()
        other.write_bytes(manifest.read_bytes() + b" ")
        signed.write_bytes(FakeSigstore().sign(other, "https://example.org").read_bytes())
    else:
        found = json.loads(signed.read_bytes())
        found["verificationMaterial"]["tlogEntries"] = []
        signed.write_text(json.dumps(found))
    with pytest.raises((OSError, ValueError), match=r"sigstore|Sigstore bundle must sign"):
        package_installer(
            INSTALLER,
            chart,
            manifest,
            signed,
            tmp_path,
            tag=TAG,
            commit=COMMIT,
            repo="example/iki",
            now=RELEASE_TIME,
        )
    assert not list(tmp_path.glob("*.tar.gz"))


def test_package_refuses_a_manifest_for_another_commit(tmp_path: Path) -> None:
    chart, manifest = inputs(tmp_path)
    with pytest.raises(ValueError, match="manifest must match"):
        package_installer(
            INSTALLER,
            chart,
            manifest,
            proof(manifest),
            tmp_path,
            tag=TAG,
            commit="b" * 40,
            repo="example/iki",
            now=RELEASE_TIME,
        )
    assert not list(tmp_path.glob("*.tar.gz"))


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"published_at": "2026-12-01T00:00:01Z"}, "at least 72 hours old"),
        ({"support_ends_on": "2026-12-04"}, "outside its support window"),
        ({"binaries": {"amd64": {}}}, "for each supported architecture"),
        ({"images": {"amd64": {}}}, "system images for each supported architecture"),
        ({"version": "stable"}, "must pin a k3s patch"),
    ],
)
def test_lock_requires_qualified_k3s_pins(value: dict[str, object], message: str) -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["k3s"].update(value)
    with pytest.raises(ValueError, match=message):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


def test_lock_requires_k3s_images_from_the_same_release() -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["k3s"]["images"]["arm64"]["url"] = lock["k3s"]["images"]["arm64"]["url"].replace(
        "v1.36.6%2Bk3s1", "v1.36.5%2Bk3s1"
    )
    with pytest.raises(ValueError, match="Invalid k3s images pin for arm64"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


def test_lock_requires_qualified_helm_pins() -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["helm"]["published_at"] = RELEASE_TIME.isoformat()
    with pytest.raises(ValueError, match="Helm release must be at least 72 hours old"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


def test_lock_requires_qualified_restic_pins() -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["restic"]["published_at"] = RELEASE_TIME.isoformat()
    with pytest.raises(ValueError, match="restic release must be at least 72 hours old"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["restic"]["binaries"]["arm64"]["url"] = "https://example.org/restic.bz2"
    with pytest.raises(ValueError, match="Invalid restic pin for arm64"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


def test_lock_refuses_an_image_tag_without_a_digest() -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["seaweedfs"]["image"] = "docker.io/chrislusf/seaweedfs:4.57"
    with pytest.raises(ValueError, match="Pin installer images by OCI digest"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


@pytest.mark.parametrize(
    ("previous", "message"),
    [
        ({"version": "16.10"}, "major before the bundled one"),
        ({"image": "ghcr.io/cloudnative-pg/postgresql:17.10-standard-trixie@sha256:" + "0" * 64},
         "previous PostgreSQL image at its version"),
        ({"image": "ghcr.io/cloudnative-pg/postgresql:17.11-standard-trixie"},
         "Pin installer images by OCI digest"),
    ],
)  # fmt: skip
def test_lock_pins_the_previous_postgresql_major_for_external_databases(
    previous: dict[str, str], message: str
) -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["cloudnative_pg"]["previous_postgresql"] |= previous
    with pytest.raises(ValueError, match=message):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


@pytest.mark.parametrize(
    ("name", "change", "message"),
    [
        ("lima", {"published_at": "2026-12-01T00:00:01Z"}, "lima must be at least 72 hours old"),
        ("ubuntu_wsl", {"images": {}}, "ubuntu_wsl for each laptop architecture"),
        ("ubuntu_cloud_image", {"release": "release-20260101"}, "isn't from release-20260101"),
    ],
)
def test_lock_requires_qualified_laptop_pins(
    name: str, change: dict[str, object], message: str
) -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["laptops"][name].update(change)
    with pytest.raises(ValueError, match=message):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)


def test_lock_takes_laptop_images_only_from_their_publishers() -> None:
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["laptops"]["lima"]["archives"]["arm64"]["url"] = "https://example.org/lima.tar.gz"
    with pytest.raises(ValueError, match="Invalid lima pin for arm64"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)
    lock = json.loads((INSTALLER / "dependencies.json").read_bytes())
    lock["laptops"]["wsl"]["minimum_version"] = "latest"
    with pytest.raises(ValueError, match="WSL's minimum and qualified versions"):
        validate_lock(json.dumps(lock).encode(), RELEASE_TIME)
