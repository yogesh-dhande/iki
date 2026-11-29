"""A signed or locked record says when a lab list option it names has been relabelled
since (ADR 0322). The signature binds the option by its ID, its meaning, so it still
verifies; the record shows the option's label now, and what its signer read beside it."""

from typing import Any

import pytest
from org_world import World
from test_api_entities import api_as, create, patch
from test_lists import OPTIONS, option, registrar, scope
from test_runs import world
from test_signatures import lab, signed, standing
from test_states import set_

from iki_server.entities.models import Entity

pytestmark = pytest.mark.django_db

__all__ = ["lab", "world"]  # fixtures, from test_signatures and test_runs

LOT, SAMPLE = "acme/protein.Lot", "acme/protein.Sample"


def relabel(world: World, code: str, label: str, reason: str) -> None:
    curator = registrar(world)
    found = option(curator, None, code)
    done = curator.patch(
        f"{OPTIONS}/{code}",
        {"label": label, "reason": reason},
        headers={"If-Match": f'"{found["revision"]}"'},
        **scope(world),
    )
    assert done.status_code == 200, done.content


def read(world: World, ref: str, who: str = "viewer", revision: int | None = None) -> Any:
    path = f"/entities/{ref}" + (f"/revisions/{revision}" if revision else "")
    answer = api_as(world, who).get(path)
    assert answer.status_code == 200, answer.content
    return answer.json()


def lot(world: World, method: str) -> dict[str, Any]:
    """Lot 24-117 of a purified antibody, by the purification method ``method``."""
    found = option(api_as(world, "editor"), world.project, method)
    made = create(
        api_as(world, "editor"),
        world.project,
        {"label": "mAb-07 lot 24-117", "yield_mg": 412.5, "purification": found["id"]},
        LOT,
    )
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def test_a_signed_record_marks_an_option_relabelled_since_its_signature(lab: World) -> None:
    made = lot(lab, "sec")
    sec = option(api_as(lab, "editor"), lab.project, "sec")["id"]
    signed(lab, "editor", made["id"], "in_review")
    before = read(lab, made["id"])
    assert before["refs"][sec]["title"] == "Size exclusion"
    assert before["refs"][sec]["relabelled"] is None

    relabel(lab, "sec", "SEC (Superdex 200 Increase)", "Name the column the SOP uses")
    after = read(lab, made["id"])
    shown = after["refs"][sec]
    assert shown["title"] == "SEC (Superdex 200 Increase)"
    assert shown["relabelled"]["was"] == "Size exclusion"
    assert shown["relabelled"]["by"] == "signed"
    signature = standing(lab, made["id"])[0]
    assert shown["relabelled"]["since"] == signature["signed_at"]
    # What was signed is the option itself, so the signature still verifies.
    assert signature["verification"]["valid"] is True

    # The revision it was signed at says so too; the one before it was signed doesn't.
    signed_at = Entity.objects.get(pk=made["id"]).revision
    assert read(lab, made["id"], revision=signed_at)["refs"][sec]["relabelled"]["was"] == (
        "Size exclusion"
    )
    assert read(lab, made["id"], revision=1)["refs"][sec]["relabelled"] is None


def test_the_label_its_first_signer_read_is_the_one_shown(lab: World) -> None:
    """Relabelled before it was signed, and twice after: it was what its signer read."""
    relabel(lab, "sec", "Size exclusion (SEC)", "Say the abbreviation")
    made = lot(lab, "sec")
    sec = option(api_as(lab, "editor"), lab.project, "sec")["id"]
    signed(lab, "editor", made["id"], "in_review")
    relabel(lab, "sec", "SEC-HPLC", "As the method SOP names it")
    signed(lab, "admin", made["id"], "approved")
    relabel(lab, "sec", "SEC-HPLC (TSKgel G3000SWxl)", "Name the column")
    shown = read(lab, made["id"])["refs"][sec]["relabelled"]
    assert shown["was"] == "Size exclusion (SEC)"
    assert shown["since"] == min(s["signed_at"] for s in standing(lab, made["id"]))


def test_an_unsigned_record_isnt_marked_and_a_relabel_back_clears_it(lab: World) -> None:
    open_lot = lot(lab, "protein_a")
    signed_lot = lot(lab, "protein_a")
    affinity = option(api_as(lab, "editor"), lab.project, "protein_a")["id"]
    signed(lab, "editor", signed_lot["id"], "in_review")
    relabel(lab, "protein_a", "Protein A (MabSelect SuRe)", "Name the resin")
    assert read(lab, open_lot["id"])["refs"][affinity]["relabelled"] is None
    assert read(lab, signed_lot["id"])["refs"][affinity]["relabelled"]["was"] == (
        "Protein A affinity"
    )
    relabel(lab, "protein_a", "Protein A affinity", "The resin is in the SOP")
    assert read(lab, signed_lot["id"])["refs"][affinity]["relabelled"] is None


def test_a_record_corrected_after_signing_is_compared_from_its_next_signature(
    lab: World,
) -> None:
    """Returned for correction and edited, its earlier signature no longer binds what it
    shows: nothing is marked until it's signed again, from then."""
    made = lot(lab, "sec")
    sec = option(api_as(lab, "editor"), lab.project, "sec")["id"]
    signed(lab, "editor", made["id"], "in_review")
    signed(lab, "admin", made["id"], "approved")
    signed(lab, "viewer", made["id"], "approved")
    for who in ("admin", "viewer"):
        signed(lab, who, made["id"], "open", reason="The yield was transcribed wrongly")
    relabel(lab, "sec", "Size exclusion (SEC)", "Say the abbreviation")
    # Reversed, it no longer stands signed, though its reversal was signed.
    assert read(lab, made["id"])["refs"][sec]["relabelled"] is None
    edit = api_as(lab, "editor")
    fixed = patch(
        edit,
        made["id"],
        {"values": {"yield_mg": 421.5}, "reason": "Yield from the balance printout"},
        edit.get(f"/entities/{made['id']}")["ETag"],
    )
    assert fixed.status_code == 200, fixed.content
    relabel(lab, "sec", "SEC (Superdex 200 Increase)", "Name the column")
    assert read(lab, made["id"])["refs"][sec]["relabelled"] is None
    signed(lab, "editor", made["id"], "in_review")
    relabel(lab, "sec", "SEC-HPLC", "As the method SOP names it")
    shown = read(lab, made["id"])["refs"][sec]["relabelled"]
    assert shown["was"] == "SEC (Superdex 200 Increase)"
    assert shown["since"] == max(s["signed_at"] for s in standing(lab, made["id"]))


def test_a_record_locked_without_a_signature_is_compared_from_its_lock(lab: World) -> None:
    sec = option(api_as(lab, "editor"), lab.project, "sec")["id"]
    made = create(
        api_as(lab, "editor"),
        lab.project,
        {"label": "mAb-07 24-117 retain 3", "purification": sec},
        SAMPLE,
    )
    assert made.status_code == 201, made.content
    ref = made.json()["id"]
    for state in ("in_testing", "in_review"):
        set_(lab, "editor", ref, "status", state)
    relabel(lab, "sec", "Size exclusion (SEC)", "Say the abbreviation")
    assert read(lab, ref)["refs"][sec]["relabelled"] is None
    set_(lab, "admin", ref, "status", "reviewed")
    relabel(lab, "sec", "SEC-HPLC", "As the method SOP names it")
    shown = read(lab, ref)["refs"][sec]["relabelled"]
    assert (shown["was"], shown["by"]) == ("Size exclusion (SEC)", "locked")
