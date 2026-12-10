"""ADR 0290: every problem the API answers is one its catalogue declares, and the OpenAPI
document describes each by its ``code``."""

import ast
import functools
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from api_client import Api, problem
from botocore.exceptions import BotoCoreError
from django.test import override_settings
from org_world import build_world

from iki_server.api.problem_codes import CODES, DEFAULT_CODES
from iki_server.api.problems import Problem, UndeclaredProblem, body
from iki_server.files import scan_state, storage
from iki_server.files.models import Blob, File

SOURCE = Path(__file__).parents[1] / "src" / "iki_server"

#: Exceptions that carry a problem's code as an argument, and which: the API answers them
#: with that code (entity exports, a component's place).
_CODE_ARGUMENT = {("entities", "Unexportable"): 1, ("components", "Refused"): 0}


def _codes(node: ast.Call) -> list[str] | None:
    """The codes a call's `code` keyword gives: a literal, or either of a conditional's
    literals; None if it has none, or one worked out as it runs."""
    for k in node.keywords:
        if k.arg != "code":
            continue
        v = k.value
        if isinstance(v, ast.Constant):
            return [str(v.value)]
        if (
            isinstance(v, ast.IfExp)
            and isinstance(v.body, ast.Constant)
            and isinstance(v.orelse, ast.Constant)
        ):
            return [str(v.body.value), str(v.orelse.value)]
        return None
    return None


def _problem_calls() -> list[tuple[ast.Call, str]]:
    """Each `Problem(...)` in the server's source, and where."""
    calls: list[tuple[ast.Call, str]] = []
    for path in SOURCE.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        tree = ast.parse(path.read_text(), str(path))
        imports_problem = any(
            isinstance(n, ast.ImportFrom)
            and (n.module or "").endswith("api.problems")
            and any(a.name == "Problem" for a in n.names)
            for n in ast.walk(tree)
        ) or path.name in ("problems.py", "preconditions.py")
        if not imports_problem:
            continue
        where = str(path.relative_to(SOURCE))
        calls.extend(
            (node, where)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", None)) == "Problem"
        )
    return calls


def _raised() -> dict[str, set[tuple[int | None, str]]]:
    """Each code the server's source gives a problem, with its status where it says one,
    and where: a `Problem(...)`'s `code`, or its status's default; a refusal's `code`
    attribute; a literal code given to an exception the API answers with it."""
    found: dict[str, set[tuple[int | None, str]]] = {}
    for node, where in _problem_calls():
        first = node.args[0] if node.args else None
        status = (
            first.value
            if isinstance(first, ast.Constant) and isinstance(first.value, int)
            else None
        )
        codes = _codes(node)
        dynamic = codes is None and any(k.arg == "code" for k in node.keywords)
        if codes is None and status is not None and not dynamic:
            codes = [DEFAULT_CODES.get(status, f"<no default for {status}>")]
        for code in codes or ():
            found.setdefault(code, set()).add((status, where))
    for path in SOURCE.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        tree = ast.parse(path.read_text(), str(path))
        where = str(path.relative_to(SOURCE))
        for each in ast.walk(tree):
            if isinstance(each, ast.Call):
                name = getattr(each.func, "id", getattr(each.func, "attr", None))
                literal = [a.value if isinstance(a, ast.Constant) else None for a in each.args]
                if (
                    (at := _CODE_ARGUMENT.get((path.parts[-2], name or ""))) is not None
                    and len(literal) > at
                    and isinstance(literal[at], str)
                ):
                    found.setdefault(str(literal[at]), set()).add((None, where))
            elif isinstance(each, ast.ClassDef):
                for item in each.body:
                    if (
                        isinstance(item, ast.Assign)
                        and [getattr(t, "id", None) for t in item.targets] == ["code"]
                        and isinstance(item.value, ast.Constant)
                        and any(getattr(b, "id", None) == "Refused" for b in each.bases)
                    ):
                        found.setdefault(str(item.value.value), set()).add((409, where))
    return found


def test_every_code_the_server_gives_a_problem_is_declared() -> None:
    raised = _raised()
    assert len(raised) > 50
    undeclared = {code: sorted(map(str, at)) for code, at in raised.items() if code not in CODES}
    assert undeclared == {}
    wrong = {
        code: sorted({s for s, _ in at if s is not None and s != CODES[code].status})
        for code, at in raised.items()
    }
    assert {code: s for code, s in wrong.items() if s} == {}
    # And nothing is declared that nothing gives: a code is declared because it's answered.
    # The status defaults are given by Iki's handlers for whatever answers that status.
    unused = set(CODES) - set(raised) - set(DEFAULT_CODES.values())
    assert unused == set()


def test_every_member_the_server_gives_a_problem_is_one_its_code_declares() -> None:
    """A member a `Problem(...)` names in its `extensions` is one its code carries, so a
    client reads it from the code's own schema."""
    given = 0
    undeclared: dict[str, list[str]] = {}
    for node, where in _problem_calls():
        extensions = next((k.value for k in node.keywords if k.arg == "extensions"), None)
        if not isinstance(extensions, ast.Dict):
            continue
        names = [str(k.value) for k in extensions.keys if isinstance(k, ast.Constant)]
        for code in _codes(node) or ():
            given += 1
            if code in CODES:
                for name in names:
                    if name not in CODES[code].members:
                        undeclared.setdefault(code, []).append(f"{name} ({where})")
    assert given > 10
    assert undeclared == {}


def test_every_problem_the_server_gives_carries_what_its_code_always_does() -> None:
    """A `Problem(...)` gives each member its code always carries: `errors` with a 422's
    `validation_failed`, say, whether named or the status's default."""
    missing: dict[str, list[str]] = {}
    for node, where in _problem_calls():
        if any(k.arg is None for k in node.keywords):
            continue  # **members: given as it runs
        given = {k.arg for k in node.keywords}
        extensions = next((k.value for k in node.keywords if k.arg == "extensions"), None)
        if isinstance(extensions, ast.Dict):
            given |= {str(k.value) for k in extensions.keys if isinstance(k, ast.Constant)}
        elif extensions is not None:
            continue  # built as it runs
        first = node.args[0] if node.args else None
        status = (
            first.value
            if isinstance(first, ast.Constant) and isinstance(first.value, int)
            else None
        )
        codes = _codes(node)
        if codes is None and not any(k.arg == "code" for k in node.keywords):
            codes = [DEFAULT_CODES[status]] if status in DEFAULT_CODES else []
        for code in codes or ():
            for member in CODES[code].required if code in CODES else ():
                if member not in given:
                    missing.setdefault(code, []).append(f"{member} ({where}:{node.lineno})")
    assert missing == {}


def test_a_problem_the_catalogue_doesnt_declare_fails_the_tests_and_is_logged_in_production(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(UndeclaredProblem, match="`no_such_code` isn't a declared problem code"):
        Problem(409, "Nope.", code="no_such_code")
    with pytest.raises(UndeclaredProblem, match="`stale` is declared as 412, not 409"):
        Problem(409, "Old.", code="stale")
    with pytest.raises(UndeclaredProblem, match="`guard_refused` always carries guard"):
        Problem(409, "Refused.", code="guard_refused")
    with pytest.raises(UndeclaredProblem, match="`refused` doesn't declare plan"):
        Problem(409, "Refused.", code="refused", extensions={"plan": {}})
    # `errors` may come with any problem: what was wrong, and where.
    Problem(409, "Refused.", code="refused", errors=[{"pointer": "#/name", "detail": "Taken."}])
    with override_settings(IKI_STRICT_PROBLEMS=False):
        answered = Problem(409, "Nope.", code="no_such_code")
    assert answered.code == "no_such_code"


@functools.cache
def _written() -> str:
    from iki_server.api.v1 import api

    return json.dumps(api.get_openapi_schema())


def _document() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(_written())
    return document


def _resolve(document: dict[str, Any], ref: str) -> dict[str, Any]:
    found: Any = document
    for part in ref.removeprefix("#/").split("/"):
        found = found[part]
    return found  # type: ignore[no-any-return]


def test_the_document_describes_each_problem_by_its_code() -> None:
    document = _document()
    schemas = document["components"]["schemas"]
    problem = schemas["Problem"]
    assert problem["discriminator"]["propertyName"] == "code"
    mapping = problem["discriminator"]["mapping"]
    assert set(mapping) == {c for c, d in CODES.items() if not d.worker}
    for code, ref in mapping.items():
        declared, schema = CODES[code], _resolve(document, ref)
        assert {"$ref": ref} in problem["oneOf"]
        assert code in schema["properties"]["code"]["enum"]
        assert schema["properties"]["status"]["enum"] == [declared.status]
        assert {"type", "title", "status", "code", "detail"} <= set(schema["required"])
        assert set(declared.required) <= set(schema["required"])
        assert set(declared.members) <= set(schema["properties"])
        # One schema per code that carries members; the rest share their status's.
        assert len(schema["properties"]["code"]["enum"]) == 1 or not declared.members
    # Every reference the problems make resolves, so a generator reads them all.
    text = json.dumps({k: v for k, v in schemas.items() if "Problem" in k or "Stale" in k})
    for ref in {part.split('"')[0] for part in text.split('"$ref": "')[1:]}:
        _resolve(document, ref)
    error = schemas["ProblemError"]["properties"]
    assert {"pointer", "parameter", "detail", "rule", "hold", "kind", "date_rule"} == set(error)


def test_each_operation_names_the_problems_its_shape_implies() -> None:
    """401 and 403 when it's signed in, 404 when its path names something, 409 when it
    changes something, 422 when it takes input, 412 and 428 when it takes If-Match: each
    with that status's problems, and `default` any problem."""
    document = _document()
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            responses = operation["responses"]
            at = (method, path)
            assert responses["default"] == {"$ref": "#/components/responses/Problem"}, at
            parameters = operation.get("parameters", [])
            implied = {"401", "403", "429"}
            if any(p["in"] == "path" for p in parameters):
                implied.add("404")
            if method != "get":
                implied.add("409")
            if parameters or "requestBody" in operation:
                implied.add("422")
            if any(p["name"] == "If-Match" and p["in"] == "header" for p in parameters):
                implied |= {"412"} | ({"428"} if method != "get" else set())
            assert implied <= set(responses), at
            for status, answer in responses.items():
                if status[0] not in "45":
                    continue
                schema = answer["content"]["application/problem+json"]["schema"]
                assert schema == {"$ref": f"#/components/schemas/Problem{status}"}, (at, status)
                for ref in _resolve(document, schema["$ref"])["oneOf"]:
                    member = _resolve(document, ref["$ref"])
                    assert member["properties"]["status"]["enum"] == [int(status)], (at, ref)
            if "412" in responses:
                assert "ETag" in responses["412"]["headers"], at
            for status, answer in responses.items():
                if status[0] not in "45":
                    continue
                headers = {
                    name: _resolve(document, h["$ref"]) if "$ref" in h else h
                    for name, h in answer.get("headers", {}).items()
                }
                those = [d for d in CODES.values() if str(d.status) == status and not d.worker]
                retried = [d for d in those if d.retry_after]
                if status == "401":
                    assert headers["WWW-Authenticate"]["required"] is True, at
                if retried:
                    # Required only where every code of the status carries it.
                    required = headers["Retry-After"].get("required", False)
                    assert required is (len(retried) == len(those)), (at, status)
                else:
                    assert "Retry-After" not in headers, (at, status)
                if status == "429":
                    assert {"RateLimit", "RateLimit-Policy"} <= set(headers), at


def test_a_stale_change_answers_the_problem_the_document_describes() -> None:
    """The document's `StaleProblem` is what a stale change gets."""
    document = _document()
    schema = document["components"]["schemas"]["StaleProblem"]
    answered = body(Problem(412, "Old.", code="stale", extensions={"stale": []}))
    assert set(answered) <= set(schema["properties"])
    assert set(schema["required"]) <= set(answered)


def _keyword(node: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in node.keywords if k.arg == name), None)


def test_retry_after_comes_with_exactly_the_codes_that_say_so() -> None:
    """A code the catalogue says carries Retry-After is never given a problem without it,
    and no other code is given one with it, so the document's headers are what's sent."""
    for node, where in _problem_calls():
        first = node.args[0] if node.args else None
        status = first.value if isinstance(first, ast.Constant) else None
        codes = _codes(node)
        if codes is None:
            if _keyword(node, "code") is not None or not isinstance(status, int):
                continue
            if (default := DEFAULT_CODES.get(status)) is None:
                continue
            codes = [default]
        headers = _keyword(node, "headers")
        sent = isinstance(headers, ast.Dict) and any(
            isinstance(k, ast.Constant) and k.value == "Retry-After" for k in headers.keys
        )
        for code in codes:
            assert sent is CODES[code].retry_after, (code, where, node.lineno)


# --- What the server sends is what the document says --------------------------------------------

#: The headers the document describes for problems. RateLimit and RateLimit-Policy come
#: with every counted response, as the API's description says (as GitHub's do): they're
#: declared with the 429 alone, where a client needs them.
_DESCRIBED = ("WWW-Authenticate", "Retry-After")


def answers_as_documented(response: Any, method: str, path: str) -> dict[str, Any]:
    """Checks a problem the API answered against the document's operation for ``method``
    and ``path`` (its template, under ``/api/v1``): its status is declared, with its
    code's schema, and it carries each header the document says it always does, and no
    challenge or Retry-After the document doesn't describe. The headers as described, for
    more checks."""
    document = _document()
    responses = document["paths"]["/api/v1" + path][method]["responses"]
    status = str(response.status_code)
    assert status in responses, (method, path, status)
    answer = responses[status]
    schema = _resolve(document, answer["content"]["application/problem+json"]["schema"]["$ref"])
    code = response.json()["code"]
    assert code in schema["discriminator"]["mapping"], (status, code)
    headers = {
        name: _resolve(document, h["$ref"]) if "$ref" in h else h
        for name, h in answer.get("headers", {}).items()
    }
    for name in _DESCRIBED:
        if name in response:
            assert name in headers, (method, path, status, name)
    for name, header in headers.items():
        if header.get("required"):
            assert name in response, (method, path, status, name)
    if "Retry-After" in response:
        assert int(response["Retry-After"]) >= 0
    return headers


@pytest.mark.django_db
def test_a_401_says_how_to_authenticate_as_the_document_does() -> None:
    anonymous = Api().get("/me")
    problem(anonymous, 401, "not_authenticated")
    answers_as_documented(anonymous, "get", "/me")
    assert anonymous["WWW-Authenticate"].startswith('Bearer realm="iki", resource_metadata=')
    wrong = Api().call("GET", "/me", headers={"Authorization": "Bearer not-one-iki-gave"})
    problem(wrong, 401, "invalid_token")
    answers_as_documented(wrong, "get", "/me")
    assert 'error="invalid_token"' in wrong["WWW-Authenticate"]


@pytest.mark.django_db
def test_a_429_says_when_to_ask_again_as_the_document_does(settings: Any) -> None:
    settings.IKI_API_RATE_LIMIT_PER_MINUTE = 1
    api = Api(build_world().browser("viewer"))
    assert api.get("/me").status_code == 200
    refused = api.get("/me")
    problem(refused, 429, "rate_limited")
    answers_as_documented(refused, "get", "/me")
    assert {"Retry-After", "RateLimit", "RateLimit-Policy"} <= set(refused.headers)


@pytest.mark.django_db
def test_a_file_that_isnt_ready_says_when_to_ask_again_as_the_document_does(
    settings: Any,
) -> None:
    """A file being scanned is 409 with Retry-After; storage that can't be reached is 503
    with it; storage that isn't set up is 503 without, as there's no use asking again."""

    world = build_world()
    blob = Blob.objects.create(
        sha256="0" * 64, size=12, storage_uri="s3://instrument/plate-reader.csv"
    )
    file = File.objects.create(
        blob=blob,
        project=world.project,
        name="plate-reader.csv",
        created_by=world.users["editor"],
        media_type="text/csv",
    )
    reader = Api(world.browser("viewer"))
    template = "/files/{file_id}/content-url"
    url = f"/files/{file.pk}/content-url"
    scanning = reader.get(url)
    problem(scanning, 409, "file_scanning")
    headers = answers_as_documented(scanning, "get", template)
    assert "Retry-After" in scanning and "Retry-After" in headers
    scan_state.record_result(blob, state="clean", scanner="test", signature_version="1")
    settings.IKI_FILES_BUCKET = ""
    missing = reader.get(url)
    problem(missing, 503, "storage_not_configured")
    answers_as_documented(missing, "get", template)
    assert "Retry-After" not in missing
    settings.IKI_FILES_BUCKET = "iki"
    with patch.object(storage, "download_url", side_effect=BotoCoreError()):
        away = reader.get(url)
    problem(away, 503, "storage_unavailable")
    answers_as_documented(away, "get", template)
    assert away["Retry-After"] == "30"


def test_an_export_refused_for_too_many_waiting_is_documented_as_a_429() -> None:
    """`POST /entity-exports` answers `too_many_exports` with Retry-After
    (test_record_exports checks the answer against this)."""
    document = _document()
    answer = document["paths"]["/api/v1/entity-exports"]["post"]["responses"]["429"]
    schema = _resolve(document, answer["content"]["application/problem+json"]["schema"]["$ref"])
    assert "too_many_exports" in schema["discriminator"]["mapping"]
    assert answer["headers"]["Retry-After"] == {"$ref": "#/components/headers/Retry-After"}
