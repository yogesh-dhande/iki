"""Regenerate the plugin version table from the published schemas."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "spec/README.md"
SCHEMAS = ROOT / "spec/src/iki_spec/schemas"
START = "<!-- plugin-version-table:start -->"
END = "<!-- plugin-version-table:end -->"

# Scope, schema, field. The descriptions come from the same contract the editor sees.
VERSIONS = (
    ("All source manifests", "plugin", "apiVersion"),
    ("Plugin", "plugin", "iki"),
    ("Plugin", "plugin", "version"),
    ("Starter", "starter", "version"),
    ("Review procedure", "review-procedure", "version"),
    ("Entity type", "entity-type", "schema_version"),
    ("Field group", "field-group", "schema_version"),
    ("Vocabulary", "list", "schema_version"),
)


def table() -> str:
    rows: list[tuple[str, ...]] = [("Scope", "Key", "What the version means")]
    for scope, schema, key in VERSIONS:
        document = json.loads((SCHEMAS / schema / "v1.json").read_text(encoding="utf-8"))
        description = document["properties"][key]["description"]
        rows.append((scope, f"`{key}`", description.replace("|", r"\|")))
    widths = [max(len(value) for value in column) for column in zip(*rows, strict=True)]
    rows.insert(1, tuple("-" * width for width in widths))
    return "\n".join(
        "| "
        + " | ".join(value.ljust(width) for value, width in zip(row, widths, strict=True))
        + " |"
        for row in rows
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if the version table is stale.")
    args = parser.parse_args()
    source = README.read_text(encoding="utf-8")
    before, section = source.split(START, 1)
    _, after = section.split(END, 1)
    expected = f"{before}{START}\n\n{table()}\n\n{END}{after}"
    if source == expected:
        return 0
    if args.check:
        sys.stderr.write(
            "Run python3 scripts/plugin_version_table.py to update the version table.\n"
        )
        return 1
    README.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
