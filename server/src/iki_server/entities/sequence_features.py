"""Check a sequence's annotations against the bases or residues they describe."""

from collections.abc import Callable, Collection
from typing import Any
from uuid import UUID

from jsonschema.exceptions import ValidationError

from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_spec.features import coordinate
from iki_spec.model import Export, Field

_COORDINATES = "Coordinates are 1-based and inclusive."
_STRANDS = ("forward", "reverse", "mixed", "none")
_PART_STRANDS = ("forward", "reverse", "none")


def sources(type_name: str) -> dict[str, tuple[Field, ...]]:
    """The sequence fields each annotation field describes, from viewers and exports."""
    declared = registry.effective(type_name)
    pairs = [
        (viewer.features, viewer.sequence)
        for viewer in declared.viewers
        if viewer.viewer == "sequence" and viewer.features
    ]
    pairs.extend(
        (export.features, export.sequence)
        for export in declared.exports
        if isinstance(export, Export) and export.features
    )
    if declared.is_a("iki/dna.DNASequence"):
        # The library track draws its matches along the same bases as the hand annotations.
        pairs.append(("library_features", "bases"))
    found: dict[str, tuple[Field, ...]] = {}
    for features, sequence in dict.fromkeys(pairs):
        annotation = declared.fields.get(features)
        bases = declared.fields.get(sequence)
        if (
            annotation is not None
            and not annotation.removed
            and bases is not None
            and not bases.removed
        ):
            found[features] = (*found.get(features, ()), bases)
    return found


def problems(
    type_name: str,
    get: Callable[[str], Any],
    *,
    changed: Collection[str] | None = None,
) -> dict[str, list[str]]:
    """Check a new record, or an edit of features, their sequence or its topology."""
    errors: dict[str, list[str]] = {}
    for name, sequences in sources(type_name).items():
        for sequence in sequences:
            if (
                changed is not None
                and name not in changed
                and sequence.name not in changed
                and sequence.topology not in changed
            ):
                continue
            features = get(name)
            if features is None or features == []:
                continue
            length, circular = _bounds(sequence, get)
            if issue := _list_problem(features, length, circular=circular):
                errors[name] = [issue]
                break
    return errors


def schema_problem(error: ValidationError, value: Any) -> str | None:  # noqa: ANN401 - JSON
    """The field schema's error, naming the feature (and part) it points to."""
    path = list(error.absolute_path)
    if not path or not isinstance(path[0], int) or not isinstance(value, list):
        return None
    index = path[0]
    where = path[1:]
    label = _label(value[index], index)
    if len(where) >= 2 and where[0] == "parts" and isinstance(where[1], int):
        label += f", part {where[1] + 1}"
        where = where[2:]
    property_name = f" ({'.'.join(map(str, where))})" if where else ""
    is_coordinate = bool(where and where[-1] in ("start", "end"))
    if (
        error.validator == "required"
        and isinstance(error.instance, dict)
        and isinstance(required := error.validator_value, list)
    ):
        is_coordinate = any(
            name in required and name not in error.instance for name in ("start", "end")
        )
    coordinates = f" {_COORDINATES}" if is_coordinate else ""
    return f"{label}{property_name} is invalid. {error.message}.{coordinates}"


def _bounds(sequence: Field, get: Callable[[str], Any]) -> tuple[int, bool]:
    """Read an inline sequence, or the sequence named by an export reference."""
    from iki_server.entities import services

    followed: set[UUID] = set()
    while sequence.type == "ref":
        ref = get(sequence.name)
        if not isinstance(ref, UUID) or ref in followed:
            return 0, False
        followed.add(ref)
        target = Entity.objects.filter(pk=ref, purged_at__isnull=True).first()
        if target is None:
            return 0, False
        declared = registry.effective(target.type)
        export = next((e for e in declared.exports if isinstance(e, Export)), None)
        if export is None:
            return 0, False
        sequence = declared.fields[export.sequence]
        get = services.Rows.of(services.specific(target)).get

    text = get(sequence.name)
    length = len(text) if isinstance(text, str) else 0
    circular = sequence.topology is not None and get(sequence.topology) == "circular"
    return length, circular


def _label(feature: object, index: int) -> str:
    if isinstance(feature, dict):
        for key in ("name", "type"):
            if isinstance(name := feature.get(key), str) and name.strip():
                return f"Feature {index + 1} ({name!r})"
    return f"Feature {index + 1}"


def _list_problem(features: object, length: int, *, circular: bool) -> str | None:
    if not isinstance(features, list):
        return "Give the sequence's features as a list."
    for index, feature in enumerate(features):
        label = _label(feature, index)
        if not isinstance(feature, dict):
            return f"{label} must be an object."
        if not isinstance(kind := feature.get("type"), str) or not kind:
            return f"{label} needs a feature type."
        if issue := _span_problem(feature, length, circular=circular, part=False):
            return f"{label} {issue}"
        if "parts" not in feature:
            continue
        parts = feature["parts"]
        if not isinstance(parts, list) or not parts:
            return f"{label} must give its parts as a nonempty list."
        for number, part in enumerate(parts, start=1):
            if not isinstance(part, dict):
                return f"{label}, part {number}, must be an object."
            if issue := _span_problem(part, length, circular=circular, part=True):
                return f"{label}, part {number}, {issue}"
    return None


def _span_problem(span: dict[str, Any], length: int, *, circular: bool, part: bool) -> str | None:
    start, end = coordinate(span.get("start")), coordinate(span.get("end"))
    if start is None or end is None:
        return f"needs whole-number start and end positions. {_COORDINATES}"
    if length == 0:
        return f"needs a sequence with a known, nonzero length. {_COORDINATES}"
    for name, at in (("start", start), ("end", end)):
        if not 1 <= at <= length:
            return f"has {name} {at} outside positions 1 through {length}. {_COORDINATES}"
    if end < start and not circular:
        return (
            f"has end {end} before start {start}. A feature can wrap the origin only on a "
            f"circular sequence. {_COORDINATES}"
        )
    if (
        part
        and span.get("between") is True
        and end != start + 1
        and not (circular and start == length and end == 1)
    ):
        return f"must name two neighbouring positions for a between-base site. {_COORDINATES}"
    strands = _PART_STRANDS if part else _STRANDS
    if "strand" in span and span["strand"] not in strands:
        return f"has strand {span['strand']!r}. Use {', '.join(strands[:-1])} or {strands[-1]}."
    return None
