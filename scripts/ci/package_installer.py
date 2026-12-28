"""Assemble the release installer's archive from the signed release inputs."""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import io
import json
import re
import sys
import tarfile
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote

VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?"
SHA256 = r"[0-9a-f]{64}"


def validate_lock(lock: bytes, now: datetime) -> None:
    data = json.loads(lock)
    k3s = data["k3s"]
    version = k3s["version"]
    if data["schema_version"] != 1 or not re.fullmatch(r"v1\.\d+\.\d+\+k3s\d+", version):
        raise ValueError("The installer must pin a k3s patch.")
    published = datetime.fromisoformat(k3s["published_at"])
    if published.utcoffset() is None or now - published < timedelta(days=3):
        raise ValueError("The pinned k3s patch must be at least 72 hours old.")
    if now.date() >= date.fromisoformat(k3s["support_ends_on"]):
        raise ValueError("The pinned k3s minor is outside its support window.")
    assets = {"amd64": "k3s", "arm64": "k3s-arm64"}
    if k3s["binaries"].keys() != assets.keys():
        raise ValueError("Pin a k3s binary for each supported architecture.")
    if k3s["images"].keys() != assets.keys():
        raise ValueError("Pin k3s's system images for each supported architecture.")
    for arch, asset in assets.items():
        binary = k3s["binaries"][arch]
        url = f"https://github.com/k3s-io/k3s/releases/download/{quote(version)}/{asset}"
        if binary["url"] != url or not re.fullmatch(SHA256, binary["sha256"]):
            raise ValueError(f"Invalid k3s pin for {arch}.")
        images = k3s["images"][arch]
        url = (
            f"https://github.com/k3s-io/k3s/releases/download/{quote(version)}/"
            f"k3s-airgap-images-{arch}.tar.zst"
        )
        if images["url"] != url or not re.fullmatch(SHA256, images["sha256"]):
            raise ValueError(f"Invalid k3s images pin for {arch}.")

    helm = data["helm"]
    helm_version = helm["version"]
    helm_published = datetime.fromisoformat(helm["published_at"])
    if helm_published.utcoffset() is None or now - helm_published < timedelta(days=3):
        raise ValueError("The pinned Helm release must be at least 72 hours old.")
    if not re.fullmatch(f"v{VERSION}", helm_version) or helm["archives"].keys() != assets.keys():
        raise ValueError("Pin a Helm archive for each supported architecture.")
    for arch, archive in helm["archives"].items():
        url = f"https://get.helm.sh/helm-{helm_version}-linux-{arch}.tar.gz"
        if archive["url"] != url or not re.fullmatch(SHA256, archive["sha256"]):
            raise ValueError(f"Invalid Helm pin for {arch}.")

    restic = data["restic"]
    restic_version = restic["version"]
    restic_published = datetime.fromisoformat(restic["published_at"])
    if restic_published.utcoffset() is None or now - restic_published < timedelta(days=3):
        raise ValueError("The pinned restic release must be at least 72 hours old.")
    pinned = restic["binaries"].keys() == assets.keys()
    if not re.fullmatch(f"v{VERSION}", restic_version) or not pinned:
        raise ValueError("Pin a restic binary for each supported architecture.")
    for arch, binary in restic["binaries"].items():
        number = restic_version[1:]
        url = (
            f"https://github.com/restic/restic/releases/download/{restic_version}/"
            f"restic_{number}_linux_{arch}.bz2"
        )
        if binary["url"] != url or not re.fullmatch(SHA256, binary["sha256"]):
            raise ValueError(f"Invalid restic pin for {arch}.")

    validate_laptops(data["laptops"], now)

    database = data["cloudnative_pg"]
    certificates = data["cert_manager"]
    if certificates["images"].keys() != {
        "controller",
        "webhook",
        "cainjector",
        "acmesolver",
        "startupapicheck",
    }:
        raise ValueError("Pin every cert-manager image.")
    for chart in (database["chart"], certificates["chart"]):
        if not re.fullmatch(rf"oci://[^@\s]+@sha256:{SHA256}", chart):
            raise ValueError("Pin installer charts by OCI digest.")
    # The previous PostgreSQL major, for an external database still on it (ADR 0359): its
    # dumps and restore tests use its own client and server.
    current = int(database["postgresql_version"].split(".")[0])
    previous = database["previous_postgresql"]
    if int(previous["version"].split(".")[0]) != current - 1:
        raise ValueError("Pin the PostgreSQL major before the bundled one as the previous one.")
    if not previous["image"].split("@")[0].endswith(f":{previous['version']}-standard-trixie"):
        raise ValueError("Pin the previous PostgreSQL image at its version.")
    images = (
        database["image"],
        database["postgresql_image"],
        previous["image"],
        data["seaweedfs"]["image"],
        *certificates["images"].values(),
    )
    for image in images:
        if not re.fullmatch(rf"[^@\s]+@sha256:{SHA256}", image):
            raise ValueError("Pin installer images by OCI digest.")


#: Where each laptop guest's pinned inputs come from (ADR 0376): Lima's own releases, and
#: Ubuntu's signed cloud images and WSL images.
LAPTOP_SOURCES = {
    "lima": (r"https://github\.com/lima-vm/lima/releases/download/(v[0-9.]+)/"
             r"lima-([0-9.]+)-Darwin-(arm64|x86_64)\.tar\.gz", ("arm64", "amd64")),
    "ubuntu_cloud_image": (r"https://cloud-images\.ubuntu\.com/releases/noble/"
                           r"(release-[0-9]{8})/ubuntu-24\.04-server-cloudimg-(arm64|amd64)\.img",
                           ("arm64", "amd64")),
    "ubuntu_wsl": (r"https://releases\.ubuntu\.com/noble/ubuntu-(24\.04\.[0-9]+)-wsl-amd64\.wsl",
                   ("amd64",)),
}  # fmt: skip


def validate_laptops(laptops: dict[str, Any], now: datetime) -> None:
    """The managed laptop guests' pins: Lima for macOS, Ubuntu's images for its guests and
    WSL, each from its publisher, by SHA-256, and published at least 72 hours ago."""
    for name, (pattern, arches) in LAPTOP_SOURCES.items():
        pin = laptops[name]
        published = datetime.fromisoformat(pin["published_at"])
        if published.utcoffset() is None or now - published < timedelta(days=3):
            raise ValueError(f"The pinned {name} must be at least 72 hours old.")
        files = pin["archives"] if name == "lima" else pin["images"]
        if set(files) != set(arches):
            raise ValueError(f"Pin {name} for each laptop architecture.")
        for arch, entry in files.items():
            found = re.fullmatch(pattern, entry["url"])
            if not found or not re.fullmatch(SHA256, entry["sha256"]):
                raise ValueError(f"Invalid {name} pin for {arch}.")
            release = pin["version"] if name == "lima" else pin["release"]
            if found.group(1) != release or (name == "lima" and found.group(2) != release[1:]):
                raise ValueError(f"The {name} pin for {arch} isn't from {release}.")
    if not all(
        re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", laptops["wsl"][key])
        for key in ("minimum_version", "qualified_version")
    ):
        raise ValueError("Name WSL's minimum and qualified versions.")


def proof_signs(source: Path, manifest: bytes, proof: bytes) -> bool:
    """The installer's own check (deploy/installer/preflight.py) that the bundle signs the
    manifest, so packaging and installing accept the same pair."""
    spec = importlib.util.spec_from_file_location(
        "iki_installer_preflight", source / "preflight.py"
    )
    assert spec is not None and spec.loader is not None  # noqa: S101 - a file of this checkout
    preflight = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = preflight  # Its dataclasses resolve their annotations there.
    spec.loader.exec_module(preflight)
    return bool(preflight.proof_signs(manifest, proof))


def package_installer(
    source: Path,
    chart: Path,
    manifest: Path,
    proof: Path,
    output: Path,
    *,
    tag: str,
    commit: str,
    repo: str,
    now: datetime,
) -> Path:
    if not re.fullmatch(f"v{VERSION}", tag):
        raise ValueError("Expected a version tag.")
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(
        r"[\w-]+/[\w.-]+",
        repo,
        re.ASCII,
    ):
        raise ValueError("Expected a pinned release commit and source repository.")
    version = tag[1:]
    manifest_payload = manifest.read_bytes()
    release = json.loads(manifest_payload)
    if (
        release["schema_version"] != 1
        or release["tag"] != tag
        or release["commit"] != commit
        or release["version"] != version
    ):
        raise ValueError("The release manifest must match the selected version and commit.")
    digest = release["migration_anchor"]["server_image_digest"]
    if not re.fullmatch(f"sha256:{SHA256}", digest) or digest == "sha256:" + "0" * 64:
        raise ValueError("The manifest must refer to a published server image by digest.")
    # The images the installer runs: the server and its backend worker, each with every
    # first-party plugin (ADRs 0400 and 0402).
    first_party = release.get("first_party")
    if not isinstance(first_party, dict):
        raise ValueError("The release manifest must name the first-party server image.")
    digests = {}
    for kind in ("server", "worker"):
        found = first_party.get(f"{kind}_image_digest")
        if (
            not isinstance(found, str)
            or not re.fullmatch(f"sha256:{SHA256}", found)
            or found == "sha256:" + "0" * 64
        ):
            raise ValueError(
                f"The manifest must refer to a published first-party {kind} image by digest."
            )
        digests[kind] = found
    lock_sha256 = first_party.get("plugin_lockfile_sha256")
    if not isinstance(lock_sha256, str) or not re.fullmatch(SHA256, lock_sha256):
        raise ValueError("The manifest must give the first-party image's plugin lock digest.")
    plugins = first_party.get("plugins")
    if (
        not isinstance(plugins, list)
        or not plugins
        or not all(isinstance(p, str) and re.fullmatch(r"iki/[a-z][a-z0-9_]*", p) for p in plugins)
        or plugins != sorted(set(plugins))
    ):
        raise ValueError("The manifest must list the first-party image's plugins.")
    # The installer's upgrade refuses a package whose manifest doesn't list them (ADR 0394).
    lines = release.get("lts_lines")
    if not isinstance(lines, list) or not all(
        isinstance(line, str) and re.fullmatch(r"[0-9]+\.[0-9]+", line) for line in lines
    ):
        raise ValueError("The release manifest must list the LTS lines.")
    # The bundle the release signed the manifest with travels and stays with it.
    proof_payload = proof.read_bytes()
    if proof.name != f"{manifest.name}.sigstore.json" or not proof_signs(
        source, manifest_payload, proof_payload
    ):
        raise ValueError("The manifest's Sigstore bundle must sign this manifest.")
    if chart.name != f"iki-{version}.tgz":
        raise ValueError("The chart must match the selected Iki version.")
    chart_payload = chart.read_bytes()
    lock = (source / "dependencies.json").read_bytes()
    validate_lock(lock, now)

    owner = repo.split("/")[0].lower()
    info = {
        "tag": tag,
        "chart": chart.name,
        "chart_sha256": sha256(chart_payload).hexdigest(),
        "server_image": f"ghcr.io/{owner}/iki-server-first-party@{digests['server']}",
        "worker_image": f"ghcr.io/{owner}/iki-worker-first-party@{digests['worker']}",
        "plugin_lockfile_sha256": lock_sha256,
        "plugins": plugins,
    }
    # Named one by one: drill_faults.py, the installer drill's fault injection, never ships.
    files = {
        chart.name: chart_payload,
        "dependencies.json": lock,
        "iki-release-manifest.json": manifest_payload,
        "iki-release-manifest.json.sigstore.json": proof_payload,
        "install.py": (source / "install.py").read_bytes(),
        "preflight.py": (source / "preflight.py").read_bytes(),
        "systemd.py": (source / "systemd.py").read_bytes(),
        "apt-lock.sh": (source / "apt-lock.sh").read_bytes(),
        "backup.py": (source / "backup.py").read_bytes(),
        "backup_pod.py": (source / "backup_pod.py").read_bytes(),
        "upgrade.py": (source / "upgrade.py").read_bytes(),
        "change_settings.py": (source / "change_settings.py").read_bytes(),
        "release.json": (json.dumps(info, indent=2) + "\n").encode(),
    }
    name = f"iki-installer-{version}"
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{name}.tar.gz"
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w|") as tar,
    ):
        for filename, payload in sorted(files.items()):
            entry = tarfile.TarInfo(f"{name}/{filename}")
            entry.size = len(payload)
            entry.mode = 0o644
            tar.addfile(entry, io.BytesIO(payload))
    archive.with_suffix(".gz.sha256").write_text(
        f"{sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n",
        encoding="ascii",
    )
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument(
        "--manifest-proof", type=Path, help="The manifest's .sigstore.json (default: beside it)."
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--repo", required=True)
    args = parser.parse_args()
    try:
        package_installer(
            Path(__file__).resolve().parents[2] / "deploy" / "installer",
            args.chart,
            args.manifest,
            args.manifest_proof or args.manifest.with_name(f"{args.manifest.name}.sigstore.json"),
            args.output,
            tag=args.tag,
            commit=args.commit,
            repo=args.repo,
            now=datetime.now(UTC),
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.exit(1, f"Could not package the installer: {exc}\n")


if __name__ == "__main__":
    main()
