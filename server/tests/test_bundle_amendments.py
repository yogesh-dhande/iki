"""A bundle's amendment chains must be the ones its signed history derives (ADR 0361)."""

import copy
from typing import Any

import pytest

from iki_server.bundles import amendments
from iki_server.bundles.reading import BundleError

SOURCE = "0192f6b0-0000-7000-8000-000000000001"
FIXED = "0192f6b0-0000-7000-8000-000000000002"
REASON = "The yield used the wrong dilution factor."


def change(number: int, to: str | None = None, *, signed: bool = False) -> dict[str, Any]:
    revision: dict[str, Any] = {"number": number, "kind": "state_changed" if to else "updated"}
    if to is not None:
        revision["state"] = {"field": "review", "from": "draft", "to": to}
    if signed:
        revision["signatures"] = [f"signature-{number}"]
    return revision


def notebook(
    key: str, revisions: list[dict[str, Any]], link: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": key,
        "type": amendments.NOTEBOOK,
        "revisions": revisions,
        "history": [
            {
                "table": amendments.NOTEBOOK,
                "revision": revision["number"],
                "values": {"amendment": [link] if link else []},
            }
            for revision in revisions
        ],
    }


def version(key: str, revision: int) -> dict[str, Any]:
    return {"id": key, "revision": revision}


def released_pair() -> dict[str, dict[str, Any]]:
    """A source released at revision 3, and an addendum released by two signed stages."""
    source = notebook(SOURCE, [change(1), change(2, "review"), change(3, "released", signed=True)])
    fixed = notebook(
        FIXED,
        [change(1), change(2, "approved", signed=True), change(3, "released", signed=True)],
        {"record_id": SOURCE, "record_revision": 3, "reason": REASON},
    )
    source["amendment_chain"] = {
        "amends": None,
        "amended_by": version(FIXED, 3),
        "pending": None,
        "current": version(FIXED, 3),
        "reason": None,
    }
    fixed["amendment_chain"] = {
        "amends": version(SOURCE, 3),
        "amended_by": None,
        "pending": None,
        "current": version(FIXED, 3),
        "reason": REASON,
    }
    return {SOURCE: source, FIXED: fixed}


def test_a_released_chain_matches_its_history() -> None:
    amendments.validate(released_pair().values())


def test_a_signed_review_stage_is_not_the_release() -> None:
    lines = released_pair()
    fixed = lines[FIXED]
    fixed["revisions"].pop()
    fixed["history"].pop()
    with pytest.raises(BundleError, match="disagrees with its signed history"):
        amendments.validate(lines.values())

    # The deployment states the addendum as pending at its latest revision.
    lines[SOURCE]["amendment_chain"].update(
        amended_by=None, pending=version(FIXED, 2), current=version(SOURCE, 3)
    )
    fixed["amendment_chain"].update(current=version(SOURCE, 3))
    amendments.validate(lines.values())


@pytest.mark.parametrize(
    "tamper",
    [
        lambda lines: lines[SOURCE].pop("amendment_chain"),
        lambda lines: lines[FIXED]["amendment_chain"].update(reason="A different reason."),
        lambda lines: lines[SOURCE]["amendment_chain"].update(current=version(SOURCE, 3)),
        lambda lines: lines[SOURCE]["amendment_chain"].update(
            amended_by=None, pending=version(FIXED, 3)
        ),
    ],
    ids=["stripped", "reason", "current", "pending"],
)
def test_a_tampered_chain_is_rejected(tamper: Any) -> None:
    lines = released_pair()
    tamper(lines)
    with pytest.raises(BundleError, match="disagrees with its signed history"):
        amendments.validate(lines.values())


def test_a_link_to_a_revision_before_the_release_is_rejected() -> None:
    lines = released_pair()
    for row in lines[FIXED]["history"]:
        row["values"]["amendment"][0]["record_revision"] = 2
    with pytest.raises(BundleError, match="signed release revision"):
        amendments.validate(lines.values())


def test_an_addendum_must_end_its_review_where_its_source_did() -> None:
    lines = released_pair()
    lines[FIXED]["revisions"][2]["state"]["field"] = "approval"
    with pytest.raises(BundleError, match="disagrees with its signed history"):
        amendments.validate(lines.values())


def test_an_inspection_copy_may_withhold_links_but_not_change_them() -> None:
    lines = released_pair()
    records = [{k: v for k, v in line.items() if k != "amendment_chain"} for line in lines.values()]
    shown = {
        "amends": version(SOURCE, 3),
        "amended_by": None,
        "pending": None,
        "current": None,
        "reason": REASON,
    }
    fixed_copy: dict[str, Any] = {"record": FIXED, "revision": 3, "amendment_chain": shown}
    amendments.validate(records[1:], partial=True, copies=[fixed_copy])

    withheld = copy.deepcopy(fixed_copy)
    withheld["amendment_chain"].update(amends=None, reason=None)
    amendments.validate(records, partial=True, copies=[withheld])

    for wrong in ({"amends": version(SOURCE, 2)}, {"reason": "Another reason."}):
        tampered = copy.deepcopy(fixed_copy)
        tampered["amendment_chain"].update(wrong)
        with pytest.raises(BundleError, match="disagrees with its history"):
            amendments.validate(records, partial=True, copies=[tampered])

    source_copy = {
        "record": SOURCE,
        "revision": 3,
        "amendment_chain": {**shown, "amends": None, "reason": None, "pending": version(SOURCE, 1)},
    }
    with pytest.raises(BundleError, match="wrong successor"):
        amendments.validate(records, partial=True, copies=[source_copy])
