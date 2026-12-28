"""Check the published index against the schema registry and the tags writers use."""

import re
from pathlib import Path

from iki_spec import API_VERSION, schemas
from iki_spec.bundles import reading

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
INDEX = (DOCS / "stored-formats.md").read_text()
ROWS = [
    [cell.strip() for cell in line.strip("|").split("|")]
    for line in INDEX.splitlines()
    if line.startswith("| ") and not line.startswith(("| Format |", "| ---"))
]
TAG = re.compile(r"\b(?:(?:iki[./][a-z0-9._-]+|bundle)/v[0-9]+)\b")


def linked(cell: str) -> Path:
    match = re.fullmatch(r"\[[^]]+\]\(([^)]+)\)", cell)
    assert match, cell
    path = (DOCS / match[1]).resolve()
    assert path.is_relative_to(ROOT) and path.is_file(), cell
    return path


def test_index_covers_the_published_schemas() -> None:
    directory = ROOT / "spec/src/iki_spec/schemas"
    published = set(directory.glob("*/*.json"))
    assert published == {directory / n / f"{schemas.version_of(n)}.json" for n in schemas.NAMES}
    for name, tags, version, source, doc, fixture in ROWS:
        linked(doc)
        linked(fixture)
        path = linked(source)
        if path.parent.parent != directory:
            continue
        published.remove(path)
        assert (name, version) == (path.parent.name, path.stem)
        schema = schemas.load(name)
        assert schema["$id"] == schemas.url(name, version)
        props = schema.get("properties", {})
        if "apiVersion" in props:
            assert props["apiVersion"]["const"] == API_VERSION
            kind = props["kind"]
            kinds = kind.get("enum") or [kind["const"]]
            expected = [API_VERSION, *kinds]
            if "format" in props:
                expected.append(props["format"]["const"])
            assert re.findall(r"`([^`]+)`", tags) == expected
    assert not published


def test_format_tags_match_the_code_that_writes_them() -> None:
    indexed = set()
    for name, tags, version, source, *_ in ROWS:
        for tag in TAG.findall(tags):
            assert tag.endswith("/" + version)
            text = linked(source).read_text()
            assert tag in text or (tag == reading.FORMAT and "reading.FORMAT" in text), name
            indexed.add(tag)
    # Include domain tags in seals, even when followed by a NUL escape.
    used = set()
    for folder in (
        "spec/src",
        "codegen/src",
        "server/src",
        "plugins",
        "deploy/installer",
        "scripts/ci",
    ):
        for path in (ROOT / folder).rglob("*.py"):
            if not {"migrations", "tests"}.intersection(path.parts):
                used.update(TAG.findall(path.read_text()))
    assert used == indexed


def test_numeric_layout_versions() -> None:
    # Check the actual declarations as text. This lane has no server or installer.
    versions = {
        "Compiled manifest": '"format_version": {}',
        "Deployment baseline": "FORMAT_VERSION = {}",
        "External effect receipt": "version: Literal[{}]",
        "Identity digest": "VERSION = {}",
        "Installation plan": "SCHEMA_VERSION = {}",
        "Installer recovery point and evidence": '"schema_version": {}',
        "Release manifest": '"schema_version": {}',
        "Webhook": "payload_version={}",
        "Plugin writer": "NEWEST = {}",
        "QA configuration": "schema_version: Literal[{}]",
        "Installer dependency pins": 'data["schema_version"] != {}',
        "Installer preflight": '"schema_version": {}',
        "Personal guest state": "state.schema_version = {}",
        "Installer settings": "schema_version: Literal[{}]",
        "Installer upgrades": "schema_version: Literal[{}]",
        "API description": '"openapi": "{}"',
        "Worker API description": '"openapi": "{}"',
    }
    for name, _, version, source, *_ in ROWS:
        if name in versions:
            declaration = versions.pop(name).format(version)
            assert re.search(re.escape(declaration) + r"(?!\d)", linked(source).read_text()), name
    assert not versions
