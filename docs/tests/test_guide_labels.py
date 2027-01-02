"""The guides that walk a scientist through the app name its screens, buttons and states in
bold, as the app says them. Each bold label is checked against the app's source, and the
plugins' and core's manifests that name records, fields and states, so a renamed button
fails here rather than in a newcomer's first hour."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ["docs/guides/record-an-experiment.md", "docs/guides/review-assignments.md"]
BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)

#: Labels the app puts together from a record's own names, with the code that does it.
COMPOSED = {
    "Set Status": ("web/app/src/pages/entity-state.tsx", "{`Set ${f.label}`}"),
    "Review: Witnessed": (
        "web/app/src/pages/entity-signatures.tsx",
        "{change.field_label}: {change.to_label}",
    ),
    "Create plain sample": ("web/app/src/pages/entity-form.tsx", ": `Create ${label}`}"),
}


def sources() -> str:
    """What the app says: its pages and components, and the manifests' labels."""
    listed = subprocess.run(
        [  # noqa: S607 - git from the PATH
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "web/app/src",
            "server/src/iki_server/web/navigation.json",
            "spec/src/iki_spec/core",
            "plugins",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    wanted = [
        ROOT / name
        for name in listed
        if name.endswith((".ts", ".tsx", ".json", ".yaml"))
        and ".test." not in name
        and "/tests/" not in name
    ]
    return "\n".join(p.read_text(encoding="utf-8") for p in wanted if p.is_file())


def labels(guide: str) -> set[str]:
    text = (ROOT / guide).read_text(encoding="utf-8")
    return {" ".join(found.split()) for found in BOLD.findall(text)}


def test_each_bold_label_is_one_the_app_shows() -> None:
    said = sources()
    missing = {
        guide: sorted(label for label in labels(guide) - COMPOSED.keys() if label not in said)
        for guide in GUIDES
    }
    assert {guide: found for guide, found in missing.items() if found} == {}


def test_each_composed_label_is_made_as_listed() -> None:
    used = set().union(*(labels(guide) for guide in GUIDES))
    assert COMPOSED.keys() <= used, "Remove the labels no guide uses any more"
    for path, code in COMPOSED.values():
        assert code in (ROOT / path).read_text(encoding="utf-8"), (path, code)
