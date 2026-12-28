"""Keep the published API usable through its deprecation window (ADR 0411).

`make client` writes the SDK document, our working baseline until the first
release. At each minor release it also saves that anchor's document once.
"""

import gzip
import json
from pathlib import Path
from typing import Any

from iki_spec import migration_api, releases

Document = dict[str, Any]
SDK = Path(__file__).resolve().parents[2] / "web/packages/sdk/openapi.json"
SNAPSHOTS = Path(__file__).with_name("openapi")


def freeze(document: Path, directory: Path) -> None:
    anchor = migration_api.anchors()[-1]
    if anchor.released_on is None:
        return
    snapshot = directory / f"{anchor.version}.json.gz"
    if snapshot.exists():
        return
    data = document.read_bytes()
    if json.loads(data)["info"]["version"] == f"{anchor.version}.0":
        directory.mkdir(exist_ok=True)
        with snapshot.open("xb") as output:
            output.write(gzip.compress(data, mtime=0))


def baselines(version: str, directory: Path) -> list[Path]:
    """Also check the preceding contract when sealing a new minor release."""
    anchors = migration_api.anchors()
    published = [a for a in anchors if a.released_on]
    if ".dev" not in version or releases.release(version)[2]:
        assert published == list(anchors), "Set released_on for the release and run make client."
    else:
        assert published == list(anchors[:-1]), "Only the minor in development is undated."
    files = [directory / f"{a.version}.json.gz" for a in published]
    assert set(directory.glob("*.json.gz")) == set(files), (
        "Keep one OpenAPI document per published anchor. Run make client at release."
    )
    if not files:
        return [SDK]
    return files[-2:] if version == f"{published[-1].version}.0" else files[-1:]


def _resolve(schema: Document, document: Document) -> Document:
    # Ninja emits local references, sometimes wrapped in a single allOf.
    if "allOf" in schema:
        (part,) = schema["allOf"]
        schema = {**part, **schema}
    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/components/schemas/")
        return {**document["components"]["schemas"][name], **schema}
    return schema


def _choices(schema: Document) -> list[Document]:
    return schema.get("anyOf") or schema.get("oneOf") or [schema]


def _limits(old: Document, new: Document) -> str | None:
    before, after = old.get("type"), new.get("type")
    if before != after and (before, after) != ("integer", "number"):
        return f"type changed from {before} to {after}"
    for key in ("format", "pattern", "multipleOf", "uniqueItems"):
        if key in new and old.get(key) != new[key]:
            return f"{key} changed"
    for key in ("minimum", "minLength", "minItems", "minProperties", "exclusiveMinimum"):
        if key in new and (key not in old or new[key] > old[key]):
            return f"{key} increased"
    for key in ("maximum", "maxLength", "maxItems", "maxProperties", "exclusiveMaximum"):
        if key in new and (key not in old or new[key] < old[key]):
            return f"{key} decreased"
    allowed = [new["const"]] if "const" in new else new.get("enum")
    values = [old["const"]] if "const" in old else old.get("enum")
    if allowed is not None and (values is None or any(v not in allowed for v in values)):
        return "values narrowed"
    return None


class Comparison:
    """Compare names on the wire. A schema can move between components or be inlined."""

    def __init__(self, old: Document, new: Document) -> None:
        self.old = old
        self.new = new
        self.version = new["info"]["version"]
        anchors = migration_api.anchors()
        self.published = {a.version for a in anchors if a.released_on}
        self.lines = migration_api.lts_lines(anchors)
        self.checked: set[tuple[str, str, bool]] = set()

    def expired(self, old: Document) -> bool:
        since = old.get("x-iki-deprecated-since")
        return bool(
            old.get("deprecated") is True
            and old.get("x-iki-use", "").strip()
            and since in self.published
            and releases.release(since) <= releases.release(self.old["info"]["version"])
            and releases.removal_problem(since, self.version, self.lines) is None
        )

    def notice(self, old: Document, new: Document) -> str | None:
        if not new.get("deprecated"):
            return None
        since = new.get("x-iki-deprecated-since")
        if not since or not new.get("x-iki-use", "").strip():
            return "a deprecation needs its release and replacement"
        if since != old.get("x-iki-deprecated-since") and (
            releases.release(since)[:2] != releases.release(self.version)[:2]
        ):
            return "a new deprecation starts with this release"
        return None

    def schema(self, old: Document, new: Document, *, request: bool) -> str | None:
        if self.expired(old):
            return None
        if error := self.notice(old, new):
            return error
        if old.keys() == new.keys() == {"$ref"}:
            pair = old["$ref"], new["$ref"], request
            if pair in self.checked:
                return None
            # Terminate recursive references. A failed match in one union arm
            # must still fail if the same pair occurs elsewhere.
            self.checked.add(pair)
            error = self.compare(_resolve(old, self.old), _resolve(new, self.new), request=request)
            if error:
                self.checked.remove(pair)
            return error
        return self.compare(_resolve(old, self.old), _resolve(new, self.new), request=request)

    def compare(self, old: Document, new: Document, *, request: bool) -> str | None:
        if any(key in part for part in (old, new) for key in ("anyOf", "oneOf")):
            for choice in _choices(old):
                errors = []
                for candidate in _choices(new):
                    error = self.schema(choice, candidate, request=request)
                    if not error:
                        break
                    errors.append(error)
                else:
                    return f"alternative {choice.get('$ref', choice.get('type'))}: {errors[0]}"
            return None
        if error := _limits(old, new):
            return error
        required = set(new.get("required", []))
        was_required = set(old.get("required", []))
        if request and (added := required - was_required):
            return f"{sorted(added)} now required"
        fields = new.get("properties", {})
        for name, field in old.get("properties", {}).items():
            if self.expired(field):
                continue
            if name not in fields:
                return f"{name} removed"
            if not request and name in was_required - required:
                return f"{name} no longer guaranteed"
            if error := self.schema(field, fields[name], request=request):
                return f"{name}: {error}"
        for key in ("items", "additionalProperties"):
            before, after = old.get(key, True), new.get(key, True)
            if before is False or after is True:
                continue
            if after is False or before is True:
                return f"{key} restricted"
            if error := self.schema(before, after, request=request):
                return f"{key}: {error}"
        return None

    def content(self, old: Document, new: Document, *, request: bool) -> str | None:
        if request and new.get("required") and not old.get("required"):
            return "body now required"
        for media, part in old.get("content", {}).items():
            if media not in new.get("content", {}):
                return f"{media} removed"
            schema = new["content"][media].get("schema", {})
            if error := self.schema(part.get("schema", {}), schema, request=request):
                return error
        return None

    def operation(self, old: Document, new: Document) -> str | None:
        if not new or old.get("operationId") != new.get("operationId"):
            return f"{old.get('operationId')} removed or renamed"
        if error := self.notice(old, new):
            return error
        params = {(p["in"], p["name"]): p for p in new.get("parameters", [])}
        for param in old.get("parameters", []):
            name = param["name"]
            other = params.pop((param["in"], name), None)
            if self.expired(param):
                continue
            if not other:
                return f"{name} parameter removed"
            if error := self.notice(param, other):
                return f"{name} parameter: {error}"
            if other.get("required") and not param.get("required"):
                return f"{name} parameter now required"
            if error := self.schema(param["schema"], other["schema"], request=True):
                return f"{name} parameter: {error}"
        for param in params.values():
            if param.get("required"):
                return f"{param['name']} parameter now required"
        if error := self.content(
            old.get("requestBody", {}), new.get("requestBody", {}), request=True
        ):
            return f"request: {error}"
        for status, response in old["responses"].items():
            if status not in new["responses"]:
                return f"status {status} removed"
            if error := self.content(response, new["responses"][status], request=False):
                return f"response {status}: {error}"
        return None

    def problems(self) -> list[str]:
        problems = []
        for section in ("paths", "webhooks"):
            for path, methods in self.old.get(section, {}).items():
                current = self.new.get(section, {}).get(path, {})
                for method, operation in methods.items():
                    if operation.get("x-iki-internal") or self.expired(operation):
                        continue
                    if current.get(method, {}).get("x-iki-internal"):
                        problems.append(f"{method.upper()} {path}: public operation made internal")
                    elif error := self.operation(operation, current.get(method, {})):
                        problems.append(f"{method.upper()} {path}: {error}")
        return problems


if __name__ == "__main__":
    freeze(SDK, SNAPSHOTS)
