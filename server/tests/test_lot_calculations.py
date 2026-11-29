"""Every plugin that keeps lots works them out with one copy of what lot calculations share
(ADR 0317): each plugin runs on its own, so each has lot.py, and they're the same."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COPIES = sorted(ROOT.glob("plugins/*/scripts/lot.py"))
#: The plugins whose lots an action works out, which must each have the copy.
CALCULATORS = {"conjugate", "oligo", "plasmid", "protein"}


def test_every_plugin_that_works_out_lots_has_the_same_copy() -> None:
    assert {p.parents[1].name for p in COPIES} == CALCULATORS
    first = COPIES[0].read_bytes()
    assert [p.relative_to(ROOT) for p in COPIES if p.read_bytes() != first] == []
