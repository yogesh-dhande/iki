"""The real plugins' flows that the web app's flow diagram tests read
(web/app/src/flow-fixtures.json) are what Iki serves for them (ADR 0198).

The diagram's tests draw QC deliverables, samples and requests, lots, plate
assays' results, a stability measurement's two routes, a notebook entry's three, and a
proteomics result's three, so their states, roles, signatures, guards and transitions are
the plugins' own, not a hand-copied likeness.
When a plugin changes them, regenerate the file:

    uv run python server/tests/test_flow_fixtures.py
"""

import json
import sys
from pathlib import Path
from typing import Any

import django

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "web" / "app" / "src" / "flow-fixtures.json"

#: The plugins, and the types of each that the tests draw.
DRAWN = {
    "lab_roles": (),
    "requests": ("Deliverable", "Request"),
    "samples": ("ReviewedSample", "PlainSample"),
    "lots": ("Lot",),
    "plate_assays": ("AssayResult",),
    "stability": ("Measurement",),
    "core": ("NotebookEntry",),
    "proteomics": ("ProteomicsResult",),
}


def served() -> dict[str, Any]:
    """Each drawn type's flow as the API serves it, and its plugins' lab roles'
    labels, by role."""
    from first_party_dependencies import FIRST_PARTY, PLUGINS

    from iki_server.api.entities import _flow_field
    from iki_spec import effective, procedures
    from iki_spec.builtin import core_plugin
    from iki_spec.model import Starter, StarterSlot
    from iki_spec.validate import load_plugin

    types: list[dict[str, Any]] = []
    roles: dict[str, str] = {}
    core = core_plugin()
    installed = dict(core.procedures)
    for plugin, names in DRAWN.items():
        if plugin == "core":
            found_plugin = core
            starters = [
                Starter(
                    plugin="iki/core",
                    name="notebook_review",
                    version="1.0.0",
                    label="Notebook entry review",
                    governs="iki/core.NotebookEntry",
                    procedure="iki/core.notebook_review@1",
                    flows=("author_signed", "research", "regulated_qc"),
                    suggested="research",
                    slots={
                        role: StarterSlot(role=f"iki/core.notebook_{role}")
                        for role in ("author", "reviewer", "qa")
                    },
                )
            ]
        else:
            directory = PLUGINS / plugin
            loaded = load_plugin(directory, dependencies=list(FIRST_PARTY[directory]))
            assert loaded.problems == [], loaded.problems
            assert loaded.plugin is not None
            found_plugin = loaded.plugin
            starters = list(found_plugin.starters.values())
        installed.update(found_plugin.procedures)
        for role in found_plugin.roles.values():
            roles[role.qualified_name] = role.label
        for name in names:
            spec = found_plugin.types[f"iki/{plugin}.{name}"]
            found = effective.review_of({**core.types, **found_plugin.types}, spec)
            review = found[1] if found is not None else None
            drawn: dict[str, Any] = {
                "type": spec.qualified_name,
                "label": spec.label,
                "fields": [
                    _flow_field(field)
                    for field in spec.fields.values()
                    if field.type == "state"
                    and not field.removed
                    and (review is None or field.name != review.field)
                ],
                "review": None,
            }
            if review is not None:
                # Each flow its starter offers, played as the starter binds it (ADR 0306):
                # a follower's, the starter of the type that pins it.
                known = found_plugin.types
                governing = (
                    [spec.qualified_name] if review.by is None else list(spec.fields[review.by].to)
                )
                lineage: set[str] = set()
                for name in governing:
                    at: str | None = name
                    while at is not None and at in known:
                        lineage.add(at)
                        at = known[at].extends
                flows = []
                for starter in starters:
                    if starter.governs not in lineage:
                        continue
                    procedure = installed[starter.procedure]
                    binding = {
                        slot: (
                            given.role
                            if (given := starter.slots.get(slot)) and given.role
                            else f"{procedures.SHARED_ROLES}.{slot}"
                        )
                        for slot in procedure.slots
                    }
                    for flow in starter.flows:
                        # The opener has no review field; its followers do.
                        field = (
                            None
                            if review.opens
                            else _flow_field(
                                procedures.review_field(review, procedure, flow, binding=binding)
                            )
                        )
                        flows.append(
                            {
                                "procedure": starter.procedure,
                                "procedure_label": procedure.label,
                                "flow": flow,
                                "label": procedure.flows[flow].label,
                                "summary": starter.summaries.get(flow)
                                or procedure.flows[flow].summary,
                                "starter": starter.qualified_name,
                                "suggested": flow == starter.suggested,
                                "chosen": False,
                                "default": False,
                                "pinned": False,
                                "field": field,
                            }
                        )
                drawn["review"] = {
                    "field": None if review.opens else review.field,
                    "follows": review.by,
                    # A request is pinned as it's sent, by the service's choice (ADR 0305).
                    "on_send": review.opens and spec.service.request is not None,
                    "flows": flows,
                }
            types.append(drawn)
    return {"roles": dict(sorted(roles.items())), "types": types}


def test_the_web_apps_flow_fixtures_are_the_plugins_own() -> None:
    assert json.loads(FIXTURES.read_text()) == served(), (
        "Regenerate them: uv run python server/tests/test_flow_fixtures.py"
    )


if __name__ == "__main__":
    import os

    sys.path.insert(0, str(Path(__file__).parent))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "iki_test_settings")
    django.setup()
    FIXTURES.write_text(json.dumps(served(), indent=2, ensure_ascii=False) + "\n")
