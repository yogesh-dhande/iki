"""Check complete fenced manifests and wire messages against their published schemas."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from iki_spec import schemas
from iki_spec.yamlsource import parse_documents

ROOT = Path(__file__).parents[2]
REFERENCES = ("spec/README.md", "deploy/config-template/README.md")
FENCE = re.compile(
    r"^```(?P<language>yaml|json)\b(?P<meta>[^\n]*)\n(?P<body>.*?)^```[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
SCHEMAS = {
    **dict.fromkeys(schemas.load("manifest")["properties"]["kind"]["enum"], "manifest"),
    **dict.fromkeys(schemas.load("compute")["properties"]["kind"]["enum"], "compute"),
    "PluginLock": "plugin-lock",
    "RunInput": "run-input",
    "RunOutput": "run-output",
    "SetupInput": "setup-input",
    "Bundle": "bundle",
}


def _documents(
    match: re.Match[str], path: str, fence_line: int, failures: list[str]
) -> Iterator[tuple[Any, int]]:
    body = match["body"]
    if match["language"] == "json":
        try:
            yield json.loads(body), fence_line + 1
        except json.JSONDecodeError as error:
            failures.append(f"{path}:{fence_line + error.lineno}: {error.msg}")
        return

    documents, problems = parse_documents(body, path)
    for problem in problems:
        line = fence_line + (problem.location.line if problem.location else 1)
        failures.append(f"{path}:{line}: {problem.message}")
    for document in documents:
        if document.data is not None:
            yield document.data, fence_line + document.start.line


@pytest.mark.parametrize("path", REFERENCES)
def test_complete_fenced_examples_match_their_schemas(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    failures: list[str] = []
    checked = 0
    for fence in FENCE.finditer(text):
        line = text.count("\n", 0, fence.start()) + 1
        meta = fence["meta"].strip()
        if meta == "partial":
            continue
        if meta:
            failures.append(f"{path}:{line}: unknown example marker {meta!r}")
            continue
        for data, start in _documents(fence, path, line, failures):
            kind = data.get("kind") if isinstance(data, dict) else None
            schema = SCHEMAS.get(kind) if isinstance(kind, str) else None
            if schema is None:
                failures.append(
                    f"{path}:{start}: no schema for kind {kind!r}. Declare a supported kind "
                    "or mark the fence partial."
                )
                continue
            checked += 1
            failures.extend(
                f"{path}:{start}: {kind}: {issue.message}" for issue in schemas.check(schema, data)
            )

    assert checked, f"{path} has no complete examples to check"
    assert not failures, "\n" + "\n".join(failures)
