"""The iki/v1 JSON Schemas, and checking documents against them with readable messages.

Each schema lives at `<name>/<version>.json` here and is published at
`https://ikisci.org/schemas/<name>/<version>`: `v1`, or the version `VERSIONS` gives a
stored format that has had another (`bundle/v2`, ADR 0397). They reference each other by
those URLs; the registry below resolves them locally, so nothing is fetched.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Iterator
from functools import cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from iki_spec.problems import Path, describe_path

__all__ = [
    "MARKS",
    "NAMES",
    "VERSIONS",
    "Mark",
    "SchemaIssue",
    "check",
    "load",
    "marks",
    "registry",
    "url",
    "version_of",
]

#: Every published schema, by name.
NAMES = (
    "manifest",
    "plugin",
    "entity-type",
    "entity-type-extension",
    "list",
    "field-group",
    "field",
    "rule",
    "settings",
    "unit",
    "plugin-lock",
    "action",
    "environment",
    "workflow",
    "trigger",
    "review-procedure",
    "starter",
    "component",
    "compute",
    "compute-template",
    "environment-binding",
    "environment-image-binding",
    "api-price",
    "run-input",
    "run-output",
    "run-spec",
    "setup-input",
    "action-test",
    "record-test",
    "bundle",
    "move",
)

#: The schemas whose current version isn't `v1`: a stored format whose layout changed.
VERSIONS = {"bundle": "v2"}

BASE_URL = "https://ikisci.org/schemas"


def version_of(name: str) -> str:
    """A schema's current version, such as `v1`."""
    return VERSIONS.get(name, "v1")


def url(name: str, version: str | None = None) -> str:
    return f"{BASE_URL}/{name}/{version or version_of(name)}"


def load(name: str, version: str | None = None) -> dict[str, Any]:
    """A schema as published, by name (for example `entity-type`): its current version,
    or ``version``."""
    return _load(name, version or version_of(name))


@cache
def _load(name: str, version: str) -> dict[str, Any]:
    text = files("iki_spec.schemas").joinpath(name, f"{version}.json").read_text("utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema


@cache
def registry() -> Registry[Any]:
    resources = [(url(n), Resource.from_contents(load(n), DRAFT202012)) for n in NAMES]
    return Registry().with_resources(resources)


@cache
def _validator(name: str, part: str | None = None) -> Draft202012Validator:
    schema = load(name) if part is None else {"$ref": f"{url(name)}#/$defs/{part}"}
    return Draft202012Validator(schema, registry=registry())


#: The keywords a schema property says how it's versioned with (ADR 0293): the release it
#: came in, that it's deprecated (with `x-iki-deprecated-since` and `x-iki-use`), and that
#: it's provisional, so a minor release may change it. Source keys name their stored keys
#: where they differ (ADR 0447).
MARKS = (
    "x-iki-since",
    "deprecated",
    "x-iki-provisional",
    "x-iki-source-alias",
)


class Mark:
    """A key a document uses whose schema property carries one of `MARKS`."""

    def __init__(self, path: Path, keyword: str, schema: dict[str, Any]) -> None:
        self.path = path  # the key's path in the document
        self.keyword = keyword
        self.schema = schema  # the property's schema, with the mark and its details

    def __repr__(self) -> str:
        return f"Mark({self.path!r}, {self.keyword!r})"


def _marked(keyword: str) -> Any:  # noqa: ANN401 - a jsonschema keyword function
    def check(validator: Any, value: Any, instance: Any, schema: dict[str, Any]) -> Any:  # noqa: ANN401
        if value is not False:
            yield ValidationError(keyword, validator=keyword, schema=schema)

    return check


_Marking = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator, {k: _marked(k) for k in MARKS}
)


@cache
def _alias_registry() -> Registry[Any]:
    # A referenced schema's explicit dialect makes jsonschema select its stock
    # validator, dropping custom keywords. Use the same dialect implicitly here.
    resources = [
        (url(n), DRAFT202012.create_resource({k: v for k, v in load(n).items() if k != "$schema"}))
        for n in NAMES
    ]
    return Registry().with_resources(resources)


@cache
def _marking(name: str, *, aliases: bool = False) -> Any:  # noqa: ANN401 - a jsonschema validator
    return _Marking(load(name), registry=_alias_registry() if aliases else registry())


def marks(name: str, document: Any) -> list[Mark]:  # noqa: ANN401 - manifest data is JSON-shaped
    """The keys `document` uses that its schema marks as versioned (`MARKS`), in reading order.

    A property's marks apply wherever its key is used, so they're found by validating the
    document with a validator for which every mark "fails" where it applies.
    """
    found: dict[tuple[Path, str], Mark] = {}

    def collect(errors: Any, *, aliases_only: bool = False) -> None:  # noqa: ANN401 - jsonschema errors
        for error in errors:
            if error.validator in MARKS:
                path: Path = tuple(error.absolute_path)
                keyword = str(error.validator)
                if path and (
                    not aliases_only
                    or keyword == "x-iki-source-alias"
                    or (keyword == "x-iki-since" and "x-iki-source-alias" in error.schema)
                ):
                    found.setdefault((path, keyword), Mark(path, keyword, error.schema))
            if error.context:
                collect(error.context, aliases_only=aliases_only)

    collect(_marking(name).iter_errors(document))
    # Follow references for aliases without applying earlier release cutoffs
    # in places where existing plugins did not previously encounter them.
    collect(_marking(name, aliases=True).iter_errors(document), aliases_only=True)
    return sorted(found.values(), key=lambda m: (list(map(str, m.path)), m.keyword))


class SchemaIssue:
    """One way a document doesn't match its schema, said plainly."""

    def __init__(
        self,
        path: Path,
        message: str,
        *,
        hint: str | None = None,
        at_key: bool = False,
        code: str | None = None,
    ) -> None:
        self.path = path
        self.message = message
        self.hint = hint
        self.at_key = at_key  # point at the key rather than the value
        self.code = code  # a problem code more specific than `schema`, if there is one

    def __repr__(self) -> str:
        return f"SchemaIssue({self.path!r}, {self.message!r})"


def check(name: str, document: Any, *, part: str | None = None) -> list[SchemaIssue]:  # noqa: ANN401 - manifest data is JSON-shaped
    """Check a document against a schema (or one of its ``$defs``, ``part``), returning the
    problems in reading order."""
    issues: list[SchemaIssue] = []
    seen: set[tuple[Path, str]] = set()
    validator = _validator(name, part)
    errors = sorted(validator.iter_errors(document), key=lambda e: list(map(str, e.path)))
    for error in errors:
        for issue in _explain(error, document):
            key = (issue.path, issue.message)
            if key not in seen:
                seen.add(key)
                issues.append(issue)
    return _drop_redundant(issues)


def _drop_redundant(issues: list[SchemaIssue]) -> list[SchemaIssue]:
    # An unknown option is reported once as "isn't an option for X fields";
    # drop the generic "isn't allowed here" for the same key.
    specific = {i.path for i in issues if "isn't an option" in i.message}
    # A list of lists is reported as such, not also as a list missing its items.
    nested = {i.path[:-1] for i in issues if i.message.startswith("List items can't be")}
    return [
        i
        for i in issues
        if not (i.path in specific and "isn't allowed here" in i.message)
        and not (i.path in nested and "is missing" in i.message)
    ]


def _rewrite(path: Path, key: str, value: object) -> SchemaIssue:
    """Show the authored line using the source key, preserving its stored meaning."""
    if key.endswith("_template") and isinstance(value, str):
        value = value.replace("{{", "[[").replace("}}", "]]")
    if key == "literal_params" and isinstance(value, dict):
        value = {
            k: v[1:] if isinstance(v, str) and v.startswith("$$") else v for k, v in value.items()
        }
    line = f"{key}: {json.dumps(value, ensure_ascii=False)}"
    return SchemaIssue(
        path,
        f"Use `{key}` for `{describe_path(path)}`.",
        hint=f"Write `{line}`.",
        at_key=True,
        code="legacy-source-spelling",
    )


def _replaced(schema: object, name: str) -> str | None:
    """A stored key is only a spelling hint in source (ADR 0447)."""
    if not isinstance(schema, dict):
        return None
    for key, prop in schema.get("properties", {}).items():
        if (
            isinstance(prop, dict)
            and prop.get("x-iki-source-alias", prop.get("x-iki-replaces")) == name
        ):
            return str(key)
    return None


def _explain(error: ValidationError, document: Any) -> Iterator[SchemaIssue]:  # noqa: ANN401 - manifest data is JSON-shaped
    # if/then and allOf wrap the real errors; report the leaves.
    if error.validator in ("allOf", "anyOf", "oneOf") and error.context:
        issues = [issue for sub in error.context for issue in _explain(sub, document)]
        # A spelling identifies the intended branch of a choice. Other branches
        # would ask e.g. for "all" and "not" on a single field comparison.
        if error.validator == "oneOf":
            rewrites = [i for i in issues if i.code == "legacy-source-spelling"]
            if rewrites:
                yield from rewrites
                return
        yield from issues
        return
    path: Path = tuple(error.absolute_path)
    where = describe_path(path)
    validator = error.validator
    schema_path = list(error.absolute_schema_path)

    if "propertyNames" in schema_path:
        # The error is about a key, not a value.
        name = str(error.instance)
        key_path = (*path, name)
        parent = _at(document, path)
        if (
            validator == "enum"
            and isinstance(document, dict)
            and document.get("kind") == "Vocabulary"
            and len(path) == 2
            and path[0] == "fields"
        ):
            # A list's fields are its options' facts (ADR 0295): its schema allows a fact's
            # options only, besides what each kind of field allows. A field of a kind no fact
            # is is reported as such, not also for its kind's options.
            kinds = load("list")["$defs"]["fact"]["properties"]["type"]["enum"]
            if isinstance(parent, dict) and parent.get("type") not in kinds:
                return
            yield SchemaIssue(
                key_path,
                f"`{name}` isn't an option for a list's fields: they're its options' facts, "
                "which its curators give.",
                hint="A fact is never computed, and each of a list's fields is one already. "
                "Make it `immutable: true` for a fact fixed when the option is added.",
                at_key=True,
            )
            return
        if validator == "enum" and isinstance(parent, dict) and isinstance(parent.get("type"), str):
            allowed = [str(v) for v in _values(error)]
            if path[:1] == ("settings",):
                fields_only = (
                    "immutable",
                    "computed",
                    "registry",
                    "indexed",
                    "searchable",
                    "unique",
                )
                allowed = [a for a in allowed if a not in fields_only]
            yield SchemaIssue(
                key_path,
                f"`{name}` isn't an option for {parent['type']} fields.",
                hint=_did_you_mean(name, allowed) or "Options: " + _list(allowed) + ".",
                at_key=True,
            )
            return
        if validator == "pattern":
            rule = _PATTERN_MESSAGES.get(str(error.validator_value), "")
            example = " (such as `molecular_weight`)." if rule.endswith("letter.") else ""
            message = f"`{name}` isn't a valid name. {rule}".strip()
            yield SchemaIssue(key_path, message[:-1] + example if example else message, at_key=True)
            return
        yield SchemaIssue(key_path, f"`{name}` isn't a valid name here.", at_key=True)
        return

    if validator == "required":
        missing = _missing(error)
        if isinstance(error.instance, dict) and any(
            _replaced(error.schema, key) == missing for key in error.instance
        ):
            return  # The replacement already explains this missing key.
        yield SchemaIssue(
            path,
            f"`{missing}` is missing{_in(where)}.",
            hint=_required_hint(missing),
            code=_MISSING_CODES.get(missing) if not path else None,
        )
        return
    if (
        validator == "unevaluatedProperties"
        and isinstance(error.schema, dict)
        and ("if" in error.schema)
    ):
        yield from _outside_branch(error, path, where)
        return
    if validator in ("additionalProperties", "unevaluatedProperties"):
        allowed = sorted(_allowed_keys(error.schema))
        for name in _unexpected(error):
            if replacement := _replaced(error.schema, name):
                yield _rewrite((*path, name), replacement, _at(document, (*path, name)))
                continue
            refused = _REFUSED_KEYS.get((str(path[-1]) if path else "", name))
            if refused is not None:
                yield SchemaIssue((*path, name), refused[0], hint=refused[1], at_key=True)
                continue
            yield SchemaIssue(
                (*path, name),
                f"`{name}` isn't allowed here{_in(where)}.",
                hint=_did_you_mean(name, allowed),
                at_key=True,
            )
        return
    if validator == "const":
        yield SchemaIssue(
            path,
            f"`{where}` must be `{error.validator_value}`, not {_show(error.instance)}.",
        )
        return
    if validator == "enum":
        allowed = [str(v) for v in _values(error)]
        yield SchemaIssue(
            path,
            f"`{where}` can't be {_show(error.instance)}. Choose one of: {_list(allowed)}.",
            hint=_did_you_mean(str(error.instance), allowed),
        )
        return
    if validator == "type":
        if path[-1:] == ("computed",) and isinstance(error.instance, bool):
            yield _rewrite(path, "set_by_runs", error.instance)
            return
        expected = error.validator_value
        yield SchemaIssue(
            path,
            f"`{where}` must be {_type_name(expected)}, not {_show(error.instance)}.",
            hint=_type_hint(expected, error.instance),
        )
        return
    if (
        validator == "pattern"
        and len(path) == 3
        and path[0] == "dependencies"
        and path[2] == "version"
    ):
        yield SchemaIssue(
            path,
            f"`{where}` must compare stable plugin releases.",
            hint='Use comma-separated comparisons, such as `version: ">=1.2,<2"`.',
        )
        return
    if validator == "pattern":
        yield SchemaIssue(path, _bad_value(where, error.instance, str(error.validator_value)))
        return
    negated = error.validator_value
    if (
        validator == "not"
        and path[-1:] == ("value",)
        and isinstance(negated, dict)
        and "anyOf" in negated
    ):
        if isinstance(error.instance, list):
            condition = _at(document, path[:-1])
            token = _validator("component", "contextToken")
            alternatives = []
            for item in error.instance:
                comparison = {"field": condition.get("field"), "op": "eq"}
                if token.is_valid(item):
                    comparison["value_from"] = "".join(item.split()).strip("{}")
                else:
                    comparison["value"] = item
                alternatives.append(comparison)
            yield _rewrite(path, "any", alternatives)
        else:
            yield _rewrite(path, "value_from", "".join(str(error.instance).split()).strip("{}"))
        return
    if validator == "not" and isinstance(negated, dict) and set(negated) == {"required"}:
        names = " or ".join(f"`{n}`" for n in negated["required"])
        yield SchemaIssue(path, f"Give {names}{_in(where)}, not both.")
        return
    if (
        validator == "not"
        and isinstance(negated, dict)
        and negated.get("pattern") == _EXPRESSION_BRACES
        and isinstance(error.instance, str)
    ):
        rewritten = error.instance.replace("{{", "[[").replace("}}", "]]")
        yield SchemaIssue(
            path,
            f"`{where}` writes its parts as `[[ field ]]`, not `{{{{ field }}}}`.",
            hint=f"Write {json.dumps(rewritten, ensure_ascii=False)}.",
        )
        return
    if validator == "not" and path and path[-1] == "type":
        yield SchemaIssue(
            path,
            f"List items can't be {_show(error.instance)}.",
            hint="Use a json field for nested structures.",
        )
        return
    yield SchemaIssue(path, f"`{where}`: {_plain(error)}")


#: What display text refuses: CEL's `{{ }}`, where its own parts are `[[ ]]` (ADR 0388).
_EXPRESSION_BRACES = r"\{\{|\}\}"

#: Keys a manifest might reasonably try that are refused on purpose, by the key they'd be
#: under: what to say instead of "isn't allowed here", and the hint.
_REFUSED_KEYS = {
    ("setup", "apis"): (
        "Setup builds can't call outside APIs: a build belongs to the deployment, so there's "
        "no project to approve an API for, nobody to consent to what's sent, and no project "
        "to bill (ADR 0141).",
        "Drop it. A setup downloads its data, such as a model's weights, from the host that "
        "serves the files: list it under `network`.",
    ),
}


# --- Wording ---------------------------------------------------------------------------


def _values(error: ValidationError) -> list[Any]:
    value = error.validator_value
    return list(value) if isinstance(value, (list, tuple)) else []


def _at(document: Any, path: Path) -> Any:  # noqa: ANN401 - manifest data is JSON-shaped
    for part in path:
        try:
            document = document[part]
        except (KeyError, IndexError, TypeError):
            return None
    return document


def _in(where: str) -> str:
    return f" in `{where}`" if where else ""


def _missing(error: ValidationError) -> str:
    # jsonschema says "'x' is a required property".
    message = str(error.message)
    return message.split("'")[1] if message.count("'") >= 2 else message


def _outside_branch(error: ValidationError, path: Path, where: str) -> Iterator[SchemaIssue]:
    """Keys outside the branch a schema discriminated by ``if``/``then``/``else`` takes for
    the document, such as a trigger's by its ``event:`` (ADR 0311): each named with the
    branches it belongs to."""
    schema = error.schema
    if not isinstance(schema, dict) or not isinstance(error.instance, dict):  # pragma: no cover
        return
    # Explain the discriminant first. Only its corrected spelling can tell
    # which other keys belong to this branch.
    if (
        "event" not in error.instance
        and "on" in error.instance
        and _replaced(schema, "on") == "event"
    ):
        yield _rewrite((*path, "on"), "event", error.instance["on"])
        return
    taken, every = _branches(schema, error.instance)
    allowed = _allowed_keys(schema) | _allowed_keys(taken)
    for name in error.instance:
        if name in allowed or any(re.match(p, name) for p in schema.get("patternProperties", {})):
            continue
        if replacement := _replaced(schema, name):
            yield _rewrite((*path, name), replacement, error.instance[name])
            continue
        others = [str(b.get("title")) for b in every if name in _allowed_keys(b) and b.get("title")]
        if others and taken.get("title"):
            yield SchemaIssue(
                (*path, name),
                f"`{name}` isn't a key of {taken['title']}: it's for {' or '.join(others)}.",
                at_key=True,
            )
            continue
        yield SchemaIssue(
            (*path, name),
            f"`{name}` isn't allowed here{_in(where)}.",
            hint=_did_you_mean(name, sorted(allowed)),
            at_key=True,
        )


def _branches(schema: dict[str, Any], instance: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:  # noqa: ANN401 - manifest data is JSON-shaped
    """The branch of an ``if``/``then``/``else`` chain the instance takes, and every branch."""
    every: list[dict[str, Any]] = []
    taken: dict[str, Any] | None = None
    node: Any = schema
    while isinstance(node, dict) and "if" in node:
        then = node.get("then") or {}
        every.append(then)
        if taken is None and Draft202012Validator(node["if"], registry=registry()).is_valid(
            instance
        ):
            taken = then
        node = node.get("else") or {}
        if not (isinstance(node, dict) and "if" in node):
            every.append(node)
            if taken is None:
                taken = node
    return taken or {}, every


def _unexpected(error: ValidationError) -> list[str]:
    if isinstance(error.instance, dict) and isinstance(error.schema, dict):
        allowed = _allowed_keys(error.schema)
        patterns = error.schema.get("patternProperties", {})
        extra = [
            key
            for key in error.instance
            if key not in allowed and not any(re.search(pattern, key) for pattern in patterns)
        ]
        if extra:
            return extra
    return [error.message]  # pragma: no cover (always a mapping here)


def _allowed_keys(schema: Any) -> set[str]:  # noqa: ANN401 - manifest data is JSON-shaped
    if not isinstance(schema, dict):
        return set()
    keys = set(schema.get("properties", {}))
    ref = schema.get("$ref")
    if isinstance(ref, str):
        resolved = registry().resolver().lookup(ref if "://" in ref else url("field") + ref)
        keys |= _allowed_keys(resolved.contents)
    return keys


def _did_you_mean(name: str, options: list[str]) -> str | None:
    same_letters = [o for o in options if o.lower() == name.lower()]
    if same_letters:
        return f"Did you mean `{same_letters[0]}`?"
    close = difflib.get_close_matches(name, options, n=1, cutoff=0.6)
    return f"Did you mean `{close[0]}`?" if close else None


def _list(values: list[str]) -> str:
    return ", ".join(f"`{v}`" for v in values)


def _show(value: Any) -> str:  # noqa: ANN401 - manifest data is JSON-shaped
    if isinstance(value, bool):
        return "`true`" if value else "`false`"
    if value is None:
        return "empty"
    if isinstance(value, str):
        return f"`{value}`" if len(value) <= 60 else f"`{value[:57]}…`"
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    return f"`{value}`"


def _type_name(expected: Any) -> str:  # noqa: ANN401 - manifest data is JSON-shaped
    names = {
        "string": "text",
        "integer": "a whole number",
        "number": "a number",
        "boolean": "`true` or `false`",
        "object": "a mapping",
        "array": "a list",
    }
    if isinstance(expected, list):
        return " or ".join(names.get(str(e), str(e)) for e in expected)
    return names.get(expected, str(expected))


def _type_hint(expected: Any, instance: Any) -> str | None:  # noqa: ANN401 - manifest data is JSON-shaped
    if expected == "boolean" and isinstance(instance, str):
        return "Write `true` or `false`. (YAML 1.2 reads `yes`, `no`, `on` and `off` as text.)"
    if expected == "string" and isinstance(instance, (int, float, bool)):
        return "Quote it to make it text."
    if expected == "array" and isinstance(instance, str):
        return f"Write a list, such as `[{instance}]`."
    return None


#: Top-level keys whose absence has a problem code of its own.
_MISSING_CODES = {"iki": "missing-iki"}


def _required_hint(missing: str) -> str | None:
    return {
        "iki": 'Say which Iki releases the plugin works with, such as `iki: ">=0.1"` (ADR 0293).',
        "apiVersion": "Start each manifest with `apiVersion: iki/v1`.",
        "schema_version": "Start at `schema_version: 1`, and increase it when the fields change.",
        "unit": "Quantities need the UCUM unit their values are stored in, such as `unit: mg`.",
        "values": "List the allowed values, such as `values: [low, high]`.",
        "to": "Name the type it refers to, such as `to: iki/core.Entity`.",
        "items": "Say what each item is, such as `items: { type: string }`.",
    }.get(missing)


#: The pattern of a plugin's `iki:`, the Iki releases it works with (ADR 0095).
IKI_RELEASES = (
    r"^\s*(==|!=|>=|<=|>|<)\s*[0-9]+(\.[0-9]+){0,2}"
    r"(\s*,\s*(==|!=|>=|<=|>|<)\s*[0-9]+(\.[0-9]+){0,2})*\s*$"
)

_PATTERN_MESSAGES = {
    "^([a-z][a-z0-9]*(_[a-z0-9]+)*/[a-z][a-z0-9]*(_[a-z0-9]+)*\\.)?[a-z][a-z0-9]*(_[a-z0-9]+)*$": (
        "Roles are written `qa` for this plugin's own, or `namespace/plugin.role` (such as "
        "`acme/qms.qa`) for another's."
    ),
    "^[A-Z][A-Z0-9]{1,7}$": "HRID prefixes are 2 to 8 capital letters or digits, starting with a "
    "letter (such as `PRT`).",
    "^[a-z][a-z0-9]*(_[a-z0-9]+)*$": "Names use lower-case letters, digits and single "
    "underscores, starting with a letter.",
    "^[A-Z][A-Za-z0-9]*$": "Type names are PascalCase (such as `ProteinStructure`).",
    "^([a-z][a-z0-9]*(_[a-z0-9]+)*(/[a-z][a-z0-9]*(_[a-z0-9]+)*)?\\.)?[A-Z][A-Za-z0-9]*$": "Types "
    "are written `namespace/plugin.Type` (such as `iki/protein.Protein`), or `Type` for one in "
    "this plugin.",
    "^[a-z][a-z0-9]*(_[a-z0-9]+)*/[a-z][a-z0-9]*(_[a-z0-9]+)*\\.[A-Z][A-Za-z0-9]*$": "Types are "
    "written by their qualified name, `namespace/plugin.Type` (such as `iki/protein.Protein`).",
    "^(?=[a-z0-9_]{2,30}/[a-z0-9_]{2,30}$)[a-z][a-z0-9]*(_[a-z0-9]+)*/[a-z][a-z0-9]*(_[a-z0-9]+)*$": (  # noqa: E501 - a pattern, as the schema has it
        "Plugins are named `namespace/name`, such as `acme/assays`: a namespace and a name of 2 to "
        "30 lower-case letters, digits and single underscores each, starting with a letter."
    ),
    "^([a-z][a-z0-9]*(_[a-z0-9]+)*/)?[a-z][a-z0-9]*(_[a-z0-9]+)*$": "Plugins are named "
    "`namespace/name`, such as `acme/assays`, in lower-case letters, digits and single "
    "underscores.",
    "^[A-Za-z0-9][A-Za-z0-9_.+-]*$": "Enum values use letters, digits and `_ . + -`, starting with "
    "a letter or digit.",
    "^[\\x21-\\x7e]+$": "Units are UCUM codes in plain ASCII, with no spaces.",
    "^[1-9][0-9]*(B|KiB|MiB|GiB|TiB|kB|MB|GB|TB)$": "Sizes are a whole number and a unit, such as "
    "`100MiB` or `2GiB`.",
    "^[0-9]{4}-[0-9]{2}-[0-9]{2}$": "Dates are written YYYY-MM-DD.",
    "^https://[^\\s]+$": "Use an https:// address.",
    IKI_RELEASES: "It compares Iki release numbers, such as `>=0.1` or `>=0.1,<0.3`.",
}


def _bad_value(where: str, value: Any, pattern: str) -> str:  # noqa: ANN401 - manifest data is JSON-shaped
    explanation = _PATTERN_MESSAGES.get(pattern)
    if explanation is None:
        if "(==|!=|" in pattern:
            explanation = "Constraints compare whole schema versions, such as `>=2` or `>=2,<4`."
        elif pattern.startswith("^(0|[1-9]"):
            explanation = "Versions are semantic versions, such as `1.4.0`."
        elif "media_types" in where:
            explanation = (
                "Media types look like `application/json` or `image/*`. "
                "Fields can also name a format such as `iki/core.csv`."
            )
        else:
            explanation = "It doesn't have the expected form."
    return f"`{where}` can't be {_show(value)}. {explanation}"


def _plain(error: ValidationError) -> str:
    messages = {
        "minimum": f"must be at least {error.validator_value}",
        "maximum": f"must be at most {error.validator_value}",
        "minLength": f"must be at least {error.validator_value} characters long",
        "maxLength": f"must be at most {error.validator_value} characters long",
        "minItems": f"needs at least {error.validator_value} item(s)",
        "maxItems": f"can have at most {error.validator_value} items",
        "uniqueItems": "lists something twice",
        "minProperties": f"needs at least {error.validator_value} entry",
        "maxProperties": f"can have at most {error.validator_value} entries",
    }
    return messages.get(str(error.validator), str(error.message)) + "."
