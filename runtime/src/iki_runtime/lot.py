"""What every lot calculation shares (ADR 0317): one lot's run, what it changes and says,
and how a value follows the reading it's worked out from. The oligo, plasmid, protein
and conjugate plugins use these checks from the installed runtime.

A concentration is worked out from an A260 or an A280 only while the lot's concentration
method, an option of the lab's list (ADR 0270), says it's that calculation's, or the lot
names none. The lab names its own methods; which of them Iki works out is the option's
``calculation``, so a lab's own A280 method, say one on a variable path length, is too.

What can't be worked out (a measurement left out, a mass not yet computed, a path length
or an extinction coefficient of 0) is left empty, and the run says why; a computed value
whose inputs are gone is emptied, so it never stays behind as if it followed from them.

A concentration or a DAR is an ordinary field: a pool changes a concentration (ADR 0157),
and either can be entered as measured. So what a measurement gives is kept beside it, in
a computed field (``a260_concentration``, ``a280_concentration``, ``distribution_dar``),
and the field follows it: when the measurement gives something new, the field is that;
when it gives nothing any more, the field is emptied if it was what it gave. Otherwise
the field was set since, by a pool or by hand, and is kept, rather than put back to what
an older measurement, of what was there before, gave.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any


def number(value: Any) -> float | None:  # noqa: ANN401 - a value's JSON
    """A number or a quantity's value (in its field's unit), or None."""
    if isinstance(value, Mapping):
        value = value.get("value")
    if value is None or isinstance(value, bool):
        return None
    return float(value)


def included(entity: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    found = (entity.get("included") or {}).get(name) or []
    return found[0] if found else None


def calculated(lot: Lot, calculation: str) -> bool:
    """Whether Iki works the lot's concentration out by ``calculation`` (``a260`` or
    ``a280``): its concentration method, an option of the lab's list (ADR 0270) the run
    includes, says it's that calculation's; or it names none, so a reading gives it."""
    if lot.values.get("concentration_method") is None:
        return True
    method = included(lot.entity, "concentration_method")
    return method is not None and (method.get("values") or {}).get("calculation") == calculation


def trimmed(text: str) -> str:
    """``text`` without the zeros ending its decimals: only after a point, so 182,800
    stays 182,800."""
    return text.rstrip("0").rstrip(".") if "." in text else text


def shown(value: float, places: int = 2) -> str:
    """``value`` to at most ``places`` decimals, as a result is shown."""
    return trimmed(f"{value:,.{places}f}")


def exact(value: float | Decimal) -> str:
    """``value`` as it was given, to every decimal it has: a specification's 0.05001 Da
    isn't 0.05."""
    decimal = value if isinstance(value, Decimal) else Decimal(repr(value))
    return trimmed(f"{decimal:,f}")


class Lot:
    """One lot's run: its values, what it changes, and what it says."""

    def __init__(self, entity: Mapping[str, Any]) -> None:
        self.entity = entity
        self.values: Mapping[str, Any] = entity["values"]
        self.changes: dict[str, Any] = {}
        self.messages: list[dict[str, str]] = []

    @property
    def hrid(self) -> str:
        return str(self.entity.get("hrid") or self.entity["id"])

    def get(self, name: str) -> float | None:
        return number(self.values.get(name))

    def set(self, name: str, value: Any) -> None:  # noqa: ANN401 - a field's value
        """Changes ``name`` to ``value``, only if it differs, so nothing is written for
        nothing (an empty value stays empty)."""
        before = self.values.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            differs = number(before) != number(value)
        else:
            differs = before != value
        if differs:
            self.changes[name] = value

    def say(self, level: str, text: str) -> None:
        self.messages.append(
            {"level": level, "text": f"{self.hrid}: {text}", "entity": self.entity["id"]}
        )

    def follows(self, name: str, kept: str, result: float | None, what: str) -> None:
        """``name`` follows ``result``, what its measurement (``what``) gives now, which
        ``kept`` records (see the module's docstring)."""
        before = self.get(kept)
        current = self.get(name)
        self.set(kept, result)
        if result is not None and result != before:
            self.set(name, result)
        elif result is None and before is not None and current == before:
            self.set(name, None)
            self.say(
                "warning",
                f"its {name.replace('_', ' ')} is emptied: it was its {what}'s, which "
                "gives none now.",
            )
        elif result is not None and current != result:
            print(  # noqa: T201 - this goes to the action's log
                f"{self.hrid}: its {name.replace('_', ' ')} is kept as it is, "
                f"{'not known' if current is None else exact(current)}: it was set since "
                f"its {what} gave {exact(result)}, such as by a pool. Measure it again to "
                "work it out from a new reading."
            )


def path_length(lot: Lot) -> float | None:
    """Its path length in cm, which a concentration is worked out over, or None, saying
    why: left out, or not more than 0."""
    path = lot.get("path_length")
    if path is None:
        lot.say(
            "warning",
            "its concentration isn't worked out from its absorbance: it has no path length.",
        )
        return None
    if path <= 0:
        lot.say(
            "warning",
            f"its concentration isn't worked out from its absorbance: its path length is "
            f"{exact(path)} cm, and an absorbance is over a path longer than 0.",
        )
        return None
    return path


def by_a280(
    lot: Lot,
    molar: float | None,
    weight: float | None,
    of: str,
    *,
    note: str = "",
    basis: str | None = None,
    estimate: str = "",
) -> None:
    """Its concentration from its A280, with its measured ε280, or ``molar`` (L/(mol·cm))
    over ``weight`` (g/mol), which is in mL/(mg·cm). ``note``: how ``molar`` and ``weight``
    were worked out, said only if they're what's used. ``basis``: the cysteines' state
    they assume; ``estimate``: why they're only an estimate, if they are. Both are kept
    with the ε280 used, so a value that follows the reading says what it rests on."""
    given = lot.get("extinction_coefficient")
    if given is not None and given <= 0:
        epsilon: float | None = None
        how = ""
        lot.say(
            "warning",
            f"its concentration isn't worked out from its A280: its measured ε280 is "
            f"{exact(given)} mL/(mg·cm), and an absorbance gives a concentration only "
            "through an ε280 above 0.",
        )
    elif given is not None:
        epsilon = given
        how = "its measured ε280"
        basis, estimate = "measured", ""
    elif molar and weight:
        epsilon = molar / weight
        how = f"{of}'s ε280, {shown(molar, 0)} L/(mol·cm), over its {shown(weight)} g/mol"
        if note:
            print(f"{lot.hrid}: {note}")  # noqa: T201 - action log
        if estimate:
            lot.say("warning", f"its ε280 is an estimate: {estimate}")
            how += ", an estimate"
    else:
        epsilon = None
        how = ""
    if epsilon is None:
        basis, estimate = None, ""
    lot.set("a280_extinction", None if epsilon is None else round(epsilon, 4))
    lot.set("a280_basis", basis)
    lot.set("a280_estimate", None if epsilon is None else bool(estimate))
    if not calculated(lot, "a280"):
        lot.set("a280_concentration", None)
        return
    a280 = lot.get("a280")
    result: float | None = None
    if a280 is not None and epsilon is None and given is None:
        lot.say(
            "warning",
            f"its concentration isn't worked out from its A280: {of} has no ε280 and "
            "molecular weight computed, and the lot gives no measured ε280.",
        )
    elif a280 is not None and epsilon is not None and (path := path_length(lot)) is not None:
        dilution = lot.get("dilution_factor") or 1.0
        result = round(a280 * dilution / (epsilon * path), 4)
        print(  # noqa: T201 - this goes to the action's log
            f"{lot.hrid}: A280 {shown(a280, 4)} × {shown(dilution, 4)} / "
            f"({shown(epsilon, 4)} mL/(mg·cm) × {shown(path, 4)} cm) = "
            f"{shown(result, 4)} mg/mL, by {how}"
        )
    lot.follows("concentration", "a280_concentration", result, "A280")


def compute(calculation: Callable[[Lot], None], run: Mapping[str, Any]) -> dict[str, Any]:
    """Each of the run's lots, by ``calculation``: what it changes, and what it says."""
    updates: list[dict[str, Any]] = []
    messages: list[dict[str, str]] = []
    for entity in run["inputs"]["lot"]:
        lot = Lot(entity)
        calculation(lot)
        if lot.changes:
            updates.append({"entity": entity["id"], "values": lot.changes})
        messages.extend(lot.messages)
    return {"updates": {"lot": updates}, "messages": messages[:100]}
