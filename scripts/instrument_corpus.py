"""Verify and seed the public instrument corpus through Iki's Python SDK."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from iki import Client, IkiError

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "testdata/instruments/MANIFEST.json"
LICENCES = frozenset(
    {
        "Apache-2.0",
        "BSD-3-Clause",
        "CC-BY-4.0",
        "CC0-1.0",
        "EUPL-1.2",
        "MIT",
        "LicenseRef-Biopython",
        "LicenseRef-INSDC",
    }
)


@dataclass(frozen=True)
class Sample:
    path: str
    sha256: str
    instrument: str
    vendor: str
    format: str
    description: str
    source: str
    license: str
    license_url: str
    license_file: str
    license_sha256: str
    attribution: str
    changes: str
    sidecar_sha256: str | None = None

    @property
    def name(self) -> str:
        return Path(self.path).name


def repo_file(path: str) -> Path:
    resolved = (ROOT / path).resolve()
    if Path(path).is_absolute() or not resolved.is_relative_to(ROOT) or not resolved.is_file():
        raise ValueError(f"Expected a file inside the repository: {path}")
    return resolved


def samples(manifest: Path = MANIFEST) -> list[Sample]:
    document = json.loads(manifest.read_text(encoding="utf-8"))
    if document["version"] != 1 or not document["files"]:
        raise ValueError("Expected a nonempty version 1 instrument manifest.")
    entries = [Sample(**entry) for entry in document["files"]]
    if len({s.name for s in entries}) != len(entries):
        raise ValueError("Instrument file names must be unique.")
    return entries


def verify(entries: Sequence[Sample]) -> None:
    for sample in entries:
        if sample.license not in LICENCES:
            raise ValueError(f"{sample.name}: unapproved redistribution licence {sample.license!r}")
        for url in (sample.source, sample.license_url):
            if (parsed := urlsplit(url)).scheme != "https" or not parsed.hostname:
                raise ValueError(f"{sample.name}: invalid provenance URL {url!r}")
        if not all(
            value.strip()
            for value in (
                sample.attribution,
                sample.description,
                sample.instrument,
                sample.format,
                sample.vendor,
                sample.changes,
            )
        ):
            raise ValueError(f"{sample.name}: provenance or instrument details are missing.")
        files = [
            (sample.path, sample.sha256),
            (sample.license_file, sample.license_sha256),
        ]
        if sample.sidecar_sha256 is not None:
            files.append((sample.path + ".license", sample.sidecar_sha256))
        for path, expected in files:
            local = repo_file(path)
            if local.stat().st_size == 0:
                raise ValueError(f"{path}: file is empty.")
            with local.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if not re.fullmatch(r"[0-9a-f]{64}", expected) or actual != expected:
                raise ValueError(f"{path}: SHA-256 is {actual}, expected {expected}.")


@dataclass(frozen=True)
class Seeded:
    sample: Sample
    id: str
    reused: bool


def seed(client: Client, project: str, entries: Sequence[Sample]) -> Iterator[Seeded]:
    verify(entries)
    destination = client.projects.get(project)
    if destination["archived"]:
        raise ValueError(f"Project {project!r} is archived.")
    for sample in entries:
        found = next(
            (
                row
                for row in client.files.list(project=destination, q=sample.name, limit=100)
                if row["project"] is not None
                and row["project"]["id"] == destination["id"]
                and not row["external"]
                and row["name"] == sample.name
                and row["sha256"] == sample.sha256
            ),
            None,
        )
        if found is not None:
            if not found["scan"]["usable"]:
                state = found["scan"]["state"]
                raise ValueError(
                    f"{sample.name}: existing file {found['id']} has scan state {state}."
                )
            yield Seeded(sample, found["id"], reused=True)
            continue
        added = client.files.upload(
            repo_file(sample.path),
            project=destination,
            timeout=90,
            poll=0.15,
        )
        if added["sha256"] != sample.sha256 or not added["scan"]["usable"]:
            raise ValueError(f"{sample.name}: Iki kept file {added['id']} but it is not usable.")
        yield Seeded(sample, added["id"], reused=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    action.add_parser("verify", help="Check paths, licences and SHA-256 values offline.")
    upload = action.add_parser("seed", help="Add instrument files to an existing project.")
    upload.add_argument("--project", required=True, help="Project slug or ID")
    upload.add_argument("--url", help="Iki deployment URL. Defaults to the SDK's active sign-in.")
    upload.add_argument(
        "--file", action="append", default=[], help="Exact file name. Repeat to select more."
    )
    args = parser.parse_args()

    try:
        entries = samples()
        if args.action == "verify":
            verify(entries)
            print(f"Verified {len(entries)} instrument files.")  # noqa: T201 - CLI output
            return
        if args.file:
            unknown = set(args.file) - {s.name for s in entries}
            if unknown:
                parser.error(f"Unknown instrument file names: {', '.join(sorted(unknown))}")
            entries = [s for s in entries if s.name in args.file]
        with Client(args.url) as client:
            for result in seed(client, args.project, entries):
                state = "reused" if result.reused else "uploaded"
                print(f"{state}\t{result.sample.name}\t{result.id}")  # noqa: T201 - CLI output
    except (IkiError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
