"""Sequence annotations are checked against the sequence the save will leave."""

from dataclasses import replace
from typing import Any

import pytest
from api_client import problem
from org_world import World
from test_api_entities import api_as, create, patch, world

from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.entities.values import shape
from iki_spec.model import Overlay

__all__ = ["world"]

pytestmark = pytest.mark.django_db

PLASMID = "acme/dna.Plasmid"
FEATURE = {"type": "custom_key", "name": "Site A", "start": 1, "end": 4}


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"start": 0}, "1-based and inclusive"),
        ({"start": 1.5}, "1-based and inclusive"),
        ({"start": 5}, "1 through 4"),
        ({"end": 5}, "1 through 4"),
        ({"start": 4, "end": 1}, "only on a circular sequence"),
        ({"strand": "sideways"}, "sideways"),
        ({"type": 7}, "type"),
        ({"parts": [{"start": 3, "end": 5}]}, "part 1"),
        ({"parts": [{"start": 2, "end": 3, "strand": "mixed"}]}, "part 1"),
        ({"parts": [{"start": 4, "end": 1}]}, "only on a circular sequence"),
        ({"parts": [{"start": 1, "end": 3, "between": True}]}, "neighbouring"),
    ],
)
def test_create_refuses_an_invalid_feature(world: World, changes: dict[str, Any], why: str) -> None:
    given = {"bases": "ACGT", "topology": "linear", "features": [{**FEATURE, **changes}]}
    refused = create(api_as(world), world.project, given, PLASMID)
    errors = problem(refused, 422, "validation_failed")["errors"]
    assert len(errors) == 1
    assert errors[0]["pointer"] == "#/values/features"
    assert "Site A" in errors[0]["detail"]
    assert why in errors[0]["detail"]
    assert not Entity.objects.filter(type=PLASMID).exists()


def test_feature_editor_patch_keeps_circular_and_mixed_features(world: World) -> None:
    api = api_as(world)
    made = create(api, world.project, {"bases": "ACGT"}, PLASMID)
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    features = [
        {"type": "custom_key", "start": 4, "end": 2},
        {
            "type": "CDS",
            "start": 4,
            "end": 2,
            "strand": "mixed",
            "parts": [
                {"start": 4, "end": 1, "strand": "none", "between": True},
                {"start": 2, "end": 2, "strand": "reverse", "partial_end": True},
            ],
        },
    ]
    saved = patch(api, ref, {"values": {"features": features}}, made["ETag"])
    assert saved.status_code == 200, saved.content
    assert saved.json()["values"]["features"] == features

    refused = patch(api, ref, {"values": {"features": [{**FEATURE, "end": 5}]}}, saved["ETag"])
    errors = problem(refused, 422, "validation_failed")["errors"]
    assert "Site A" in errors[0]["detail"]
    assert "1 through 4" in errors[0]["detail"]
    current = api.get(f"/entities/{ref}")
    assert current["ETag"] == saved["ETag"]
    assert current.json()["values"]["features"] == features


def test_shortening_checks_retained_features_and_can_save_a_correction_with_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Use the fixture's writable description column as a plugin's optional sequence.
    shape(PLASMID)  # Keep the fixture's actual storage declaration.
    effective = registry.effective
    declared = effective(PLASMID)
    mutable = replace(
        declared,
        fields={
            **declared.fields,
            "description": replace(declared.fields["description"], format="dna_sequence"),
        },
        viewers=(
            replace(
                declared.viewers[0],
                sequence="description",
                features="",
                overlays=(Overlay("features", label="Extra sites"),),
            ),
        ),
        exports=(),
    )
    monkeypatch.setattr(
        registry, "effective", lambda kind: mutable if kind == PLASMID else effective(kind)
    )
    api = api_as(world)
    made = create(
        api,
        world.project,
        {"bases": "ACGT", "description": "ACGT", "features": [FEATURE]},
        PLASMID,
    )
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    refused = patch(api, ref, {"values": {"description": "ACG"}}, made["ETag"])
    errors = problem(refused, 422, "validation_failed")["errors"]
    assert "Site A" in errors[0]["detail"]
    assert "1 through 3" in errors[0]["detail"]

    fixed = [{**FEATURE, "end": 3}]
    saved = patch(api, ref, {"values": {"description": "ACG", "features": fixed}}, made["ETag"])
    assert saved.status_code == 200, saved.content
    assert saved.json()["values"]["features"] == fixed
    assert saved.json()["values"]["description"] == "ACG"


def test_an_unrelated_edit_can_save_a_record_with_an_old_invalid_feature(world: World) -> None:
    api = api_as(world)
    made = create(api, world.project, {"bases": "ACGT"}, PLASMID)
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    old = [{**FEATURE, "end": 5}]
    registry.model(PLASMID)._default_manager.filter(pk=ref).update(features=old)

    saved = patch(api, ref, {"values": {"name": "Renamed"}}, made["ETag"])
    assert saved.status_code == 200, saved.content
    assert saved.json()["values"]["features"] == old
    assert saved.json()["values"]["name"] == "Renamed"


def test_an_export_annotation_is_checked_against_its_referenced_sequence(world: World) -> None:
    api = api_as(world)
    made = create(api, world.project, {"bases": "ACGT", "topology": "linear"}, PLASMID)
    assert made.status_code == 201, made.content
    refused = create(
        api,
        world.project,
        {"plasmid": made.json()["id"], "annotated_features": [{**FEATURE, "end": 5}]},
        "acme/dna.Vector",
    )
    errors = problem(refused, 422, "validation_failed")["errors"]
    assert errors[0]["pointer"] == "#/values/annotated_features"
    assert "Site A" in errors[0]["detail"]
    assert "1 through 4" in errors[0]["detail"]
