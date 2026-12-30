"""Searching entities: typed conditions, subtypes, sorting and keyset pages, and limits."""

import re
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from api_client import Api, problem
from django.core import signing
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from org_world import World, build_world
from test_api_entities import api_as, create

from iki_server.api.pagination import cursor_after
from iki_server.core.ids import uuid_array
from iki_server.entities import access, registry, search
from iki_server.entities.models import Entity, ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_spec import conditions

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    return build_world()


def made(api: Api, project: Project, values: dict[str, Any], type_name: str) -> dict[str, Any]:
    response = create(api, project, values, type_name)
    assert response.status_code == 201, response.content
    return response.json()  # type: ignore[no-any-return]


@pytest.fixture
def lab(world: World) -> dict[str, dict[str, Any]]:
    """A few DNA sequences and proteins, by name."""
    api = api_as(world)
    out = {
        "puc19": made(
            api, world.project, {"bases": "ATGC", "name": "pUC19 kinase"}, "acme/dna.DNASequence"
        ),
        "lambda": made(
            api, world.project, {"bases": "GGCC", "topology": "circular"}, "acme/dna.DNASequence"
        ),
    }
    for name, values in {
        "abl1": {
            "sequence": "MKVL",
            "host": "Homo sapiens",
            "temperature_optimum": 37,
            "uniprot_ids": ["P00519"],
            "summary": "A tyrosine kinase; the active site binds ATP.",
        },
        "src": {
            "sequence": "MSTL",
            "host": "Homo sapiens",
            "temperature_optimum": 30,
            "encoded_by": out["puc19"]["id"],
        },
        "lacz": {
            "sequence": "MTMI",
            "host": "Escherichia coli",
            "temperature_optimum": 25,
            "summary": "A galactosidase fragment.",
        },
        "mystery": {"sequence": "MAAA"},
    }.items():
        out[name] = made(api, world.project, {"name": name, **values}, "acme/protein.Protein")
    return out


def find(world: World, body: dict[str, Any], principal: str = "viewer") -> list[str]:
    """The names (or HRIDs) of what the search finds, in order, across every page."""
    api = api_as(world, principal)
    names: list[str] = []
    cursor = None
    while True:
        response = api.post("/entities/search", {**body, "limit": 2, "cursor": cursor})
        assert response.status_code == 200, response.content
        page = response.json()
        names += [e["values"].get("name") or e["hrid"] for e in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            return names


def errors(world: World, body: dict[str, Any]) -> list[dict[str, str]]:
    response = api_as(world, "viewer").post("/entities/search", body)
    return problem(response, 422, "validation_failed")["errors"]  # type: ignore[no-any-return]


@pytest.mark.parametrize("scope", [{}, {"type": "acme/protein.Protein"}])
def test_search_promotes_the_exact_hrid_ahead_of_newer_title_matches(
    world: World, lab: dict[str, Any], scope: dict[str, str]
) -> None:
    api = api_as(world)
    hrid = lab["abl1"]["hrid"]
    older = f"Retest of {hrid}"
    newer = f"Second retest of {hrid}"
    made(api, world.project, {"name": older, "sequence": "MKVLK"}, "acme/protein.Protein")
    made(api, world.project, {"name": newer, "sequence": "MKVLA"}, "acme/protein.Protein")
    assert find(
        world,
        {
            "project": str(world.project.pk),
            **scope,
            "q": hrid.lower(),
            "sort": ["-updated_at"],
        },
    ) == ["abl1", newer, older]


@pytest.mark.parametrize("field", ["hrid", "host", "compound", "created_at"])
@pytest.mark.parametrize("descending", [False, True])
def test_id_mentions_have_the_same_pages_as_the_matching_titles(
    world: World, field: str, descending: bool
) -> None:
    editor, reader = api_as(world), api_as(world, "viewer")
    for n, residue in enumerate("ACDEFGHIK"):
        values = {"name": f"Review TAG-123 PRT- batch {n}", "sequence": f"MKVL{residue}"}
        # Both ties and blanks cross page boundaries.
        if n < 6:
            values["host"] = "human" if n < 3 else "mouse"
        made(editor, world.project, values, "acme/protein.Protein")
    query: dict[str, Any] = {
        "type": "acme/protein.Protein",
        "project": str(world.project.pk),
        "sort": [("-" if descending else "") + ("host" if field == "compound" else field)],
    }
    if field == "compound":
        query["sort"].append("name" if descending else "-name")
    whole = reader.post("/entities/search", query | {"q": "Review", "limit": 100}).json()
    expected = [row["id"] for row in whole["items"]]
    assert len(set(expected)) == len(expected) == 9 and whole["next_cursor"] is None
    for term in ("tag-123", "PRT-"):  # Title only, then the same keys in both branches.
        cursor = None
        for start in range(0, len(expected), 2):
            page = reader.post(
                "/entities/search", query | {"q": term, "limit": 2, "cursor": cursor}
            ).json()
            assert [row["id"] for row in page["items"]] == expected[start : start + 2]
            cursor = page["next_cursor"]
            assert bool(cursor) == (start + 2 < len(expected))


@pytest.mark.parametrize("purged", [False, True])
@pytest.mark.parametrize("descending", [False, True])
def test_an_id_search_can_continue_after_the_cursor_record_disappears(
    world: World, purged: bool, descending: bool
) -> None:
    editor, reader = api_as(world), api_as(world, "viewer")
    private = Project.objects.create(team=world.team, name="Other work")
    ProjectMembership.objects.create(
        project=private, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    grant = ProjectMembership.objects.create(
        project=private, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    kind = "acme/protein.Protein"
    for n, residue in enumerate("ACDEFG"):
        project = private if n == (4 if descending else 1) else world.project
        made(editor, project, {"name": f"TAG-123 batch {n}", "sequence": f"MKVL{residue}"}, kind)
    query = {"type": kind, "q": "TAG-123", "sort": [("-" if descending else "") + ("name")]}
    ordered = [r["id"] for r in reader.post("/entities/search", query).json()["items"]]
    assert len(ordered) == 6
    first = reader.post("/entities/search", query | {"limit": 2}).json()
    assert [r["id"] for r in first["items"]] == ordered[:2]
    if purged:
        Entity.objects.filter(pk=ordered[1]).update(purged_at=timezone.now())
    else:
        grant.delete()
    assert reader.get(f"/entities/{ordered[1]}").status_code == (410 if purged else 404)
    rest = reader.post("/entities/search", query | {"cursor": first["next_cursor"]}).json()
    assert [r["id"] for r in rest["items"]] == ordered[2:]
    assert rest["next_cursor"] is None
    again = reader.post("/entities/search", query | {"limit": 2}).json()
    assert [r["id"] for r in again["items"]] == [ordered[0], ordered[2]]
    counts = reader.get("/entities/counts").json()
    assert {row["type"]: row["count"] for row in counts["types"]}[kind] == 5


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("text", ["PRT", "PRT-"])
def test_text_hits_page_through_tied_hrids_and_changes_in_access(
    world: World, descending: bool, text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The window ends within a tied pair, and so does the first page.
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_NAME_WINDOW", 1)
    monkeypatch.setattr(search, "_HIT_BATCH", 2)
    editor, reader = api_as(world), api_as(world, "viewer")
    other = Project.objects.create(team=world.team, name="Other screens")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    grant = ProjectMembership.objects.create(
        project=other, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    kind = "acme/protein.Protein"
    for residue in "ACDE":
        values = {"sequence": f"MKVL{residue}", "name": f"PRT-screen {residue}"}
        # The same registry entry has a record in each project. Each record
        # matches both its HRID and its title.
        first = made(editor, world.project, values, kind)
        second = made(editor, other, values, kind)
        assert first["hrid"] == second["hrid"] and first["id"] != second["id"]

    query: dict[str, Any] = {
        "q": text,
        "sort": [("-" if descending else "") + ("hrid")],
    }
    user = world.users["viewer"]

    def reference() -> list[str]:
        sign = "-" if descending else ""
        found = search.queryset(user, search.Search(q=text))
        return [
            str(k) for k in found.order_by(sign + "hrid", sign + "pk").values_list("pk", flat=True)
        ]

    def walk(cursor: str | None = None) -> list[str]:
        seen: list[str] = []
        while True:
            result = reader.post("/entities/search", query | {"cursor": cursor, "limit": 3})
            assert result.status_code == 200, result.content
            data = result.json()
            seen.extend(row["id"] for row in data["items"])
            assert len(set(seen)) == len(seen)
            cursor = data["next_cursor"]
            if cursor is None:
                return seen

    expected = reference()
    assert len(expected) == 8
    assert walk() == expected
    page = reader.post("/entities/search", query | {"limit": 3}).json()
    assert [row["id"] for row in page["items"]] == expected[:3]
    grant.delete()
    current = reference()
    assert len(current) == 4
    assert walk(page["next_cursor"]) == [key for key in expected[3:] if key in current]
    assert walk() == current


def test_an_id_search_rejects_a_cursor_with_a_null_record_id(world: World) -> None:
    cursor = signing.Signer(salt=search._HRID_SALT).sign_object(["hrid", False, "PRT-1", None])
    body = {"q": "PRT-", "sort": ["hrid"], "cursor": cursor}
    assert errors(world, body) == [{"pointer": "#/cursor", "detail": "Not a cursor from this API."}]


# --- Conditions ---------------------------------------------------------------------------------


def test_a_parents_fields_find_its_subtypes(world: World, lab: dict[str, Any]) -> None:
    where: dict[str, Any] = {"field": "name", "op": "contains", "value": "KINASE"}
    # acme/dna.Sequence is abstract: its name is shared by DNA sequences and proteins.
    assert find(world, {"type": "acme/dna.Sequence", "where": where}) == ["pUC19 kinase"]
    where = {"field": "name", "op": "in", "value": ["abl1", "pUC19 kinase"]}
    assert find(world, {"type": "acme/dna.Sequence", "where": where}) == ["pUC19 kinase", "abl1"]
    assert find(world, {"type": "acme/dna.Sequence", "exact_type": True, "where": where}) == []
    assert find(world, {"type": "acme/protein.Protein", "where": where}) == ["abl1"]


def test_conditions_combine(world: World, lab: dict[str, Any]) -> None:
    human = {"field": "host", "op": "eq", "value": "Homo sapiens"}
    warm = {"field": "temperature_optimum", "op": "gt", "value": 35}
    body = {"type": "acme/protein.Protein"}
    assert find(world, {**body, "where": {"all": [human, warm]}}) == ["abl1"]
    assert find(
        world, {**body, "where": {"any": [warm, {"field": "name", "op": "eq", "value": "lacz"}]}}
    ) == ["abl1", "lacz"]
    # `ne` and `not` include entities without a value.
    assert find(world, {**body, "where": {"not": human}}) == ["lacz", "mystery"]
    assert find(
        world, {**body, "where": {"field": "host", "op": "ne", "value": "Homo sapiens"}}
    ) == ["lacz", "mystery"]
    assert find(world, {**body, "where": {"field": "host", "op": "is_set", "value": False}}) == [
        "mystery"
    ]


def test_quantities_compare_in_any_unit_of_their_kind(world: World, lab: dict[str, Any]) -> None:
    body = {"type": "acme/protein.Protein", "sort": ["temperature_optimum"]}
    # 300 K is 26.85 °C; 86 °F is 30 °C.
    over = {"field": "temperature_optimum", "op": "gte", "value": {"value": 300, "unit": "K"}}
    assert find(world, {**body, "where": over}) == ["src", "abl1"]
    exactly = {"field": "temperature_optimum", "op": "eq", "value": {"value": 86, "unit": "[degF]"}}
    assert find(world, {**body, "where": exactly}) == ["src"]


def test_text_and_strings(world: World, lab: dict[str, Any]) -> None:
    body = {"type": "acme/protein.Protein"}
    assert find(
        world, {**body, "where": {"field": "host", "op": "starts_with", "value": "homo"}}
    ) == ["abl1", "src"]
    # Words, as people type them into a search engine.
    assert find(
        world, {**body, "where": {"field": "summary", "op": "matches", "value": "kinase ATP"}}
    ) == ["abl1"]
    assert find(
        world, {**body, "where": {"field": "summary", "op": "matches", "value": '"active site"'}}
    ) == ["abl1"]
    assert find(
        world, {**body, "where": {"field": "summary", "op": "matches", "value": "-kinase"}}
    ) == ["lacz"]
    # Wildcards are just characters.
    assert find(world, {**body, "where": {"field": "name", "op": "contains", "value": "%"}}) == []
    assert find(world, {**body, "q": "_"}) == []


def too_many_words(text: str) -> bool:
    """Whether Postgres refuses ``text``'s words, all of them, as one tsvector."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT to_tsvector('simple', %s)", [text])
    except DatabaseError as error:
        assert "string is too long for tsvector" in str(error)
        return True
    return False


def test_long_text_saves_and_its_words_are_searched_from_its_start(world: World) -> None:
    """Postgres refuses a tsvector over 1 MiB, so a text field's full-text index of a whole
    long report, pasted into its notes, would fail its save (ADR 0233). Its words are
    indexed from its first 100,000 characters: it saves, and they're found there."""
    api = api_as(world)
    # 200,000 different words, as a pasted instrument report might have: 2.4 MB of them.
    report = " ".join(f"w{i:07d}" for i in range(200_000))
    assert too_many_words(report)
    values = {"name": "report", "sequence": "MKVLAA", "summary": report}
    made(api, world.project, values, "acme/protein.Protein")
    body = {"type": "acme/protein.Protein"}

    def words(value: str) -> list[str]:
        return find(world, {**body, "where": {"field": "summary", "op": "matches", "value": value}})

    # Each word and its space are 9 characters: the last whole one in the first 100,000.
    last = conditions.WORDS_SEARCHED // 9 - 1
    assert words("w0000000") == words(f"w{last:07d}") == ["report"]
    # Past them, its words aren't searched (the next is cut short), but its text is.
    assert words(f"w{last + 1:07d}") == words("w0199999") == []
    late = {"field": "summary", "op": "contains", "value": "w0199999"}
    assert find(world, {**body, "where": late}) == ["report"]


def test_machine_text_saves_whole_and_is_searched_only_for_what_it_contains(
    world: World,
) -> None:
    """A field that isn't `searchable` (ADR 0233), such as a structure's PDB text, has no
    full-text index: however many "words" it has, it saves, and a search finds text in it
    with `contains`, not `matches`."""
    api = api_as(world)
    atoms = "\n".join(
        f"ATOM  {i:5d}  CA  ALA A{i % 9999:4d}    {i * 0.001:8.3f}{i * 0.002:8.3f}{i * 0.003:8.3f}"
        for i in range(1, 36_001)
    )
    assert too_many_words(atoms)
    values = {"name": "1abc", "sequence": "MKVLGG", "pdb_text": atoms}
    made(api, world.project, values, "acme/protein.Protein")
    body = {"type": "acme/protein.Protein"}
    holds = {"field": "pdb_text", "op": "contains", "value": "35.999  71.998"}
    assert find(world, {**body, "where": holds}) == ["1abc"]
    wrong = errors(world, {**body, "where": {"field": "pdb_text", "op": "matches", "value": "CA"}})
    assert wrong == [
        {
            "pointer": "#/where/op",
            "detail": "`pdb_text` takes `is_set` or `contains`, not `matches`.",
        }
    ]
    fields = {f["name"]: f for f in api.get("/entity-types/acme/protein.Protein").json()["fields"]}
    assert (fields["summary"]["searchable"], fields["pdb_text"]["searchable"]) == (True, False)
    assert fields["host"]["searchable"] is None


def test_references_lists_and_enums(world: World, lab: dict[str, Any]) -> None:
    body = {"type": "acme/protein.Protein"}
    by_hrid = {"field": "encoded_by", "op": "eq", "value": lab["puc19"]["hrid"]}
    assert find(world, {**body, "where": by_hrid}) == ["src"]
    by_id = {"field": "encoded_by", "op": "in", "value": [lab["puc19"]["id"]]}
    assert find(world, {**body, "where": by_id}) == ["src"]
    assert find(
        world, {**body, "where": {"field": "uniprot_ids", "op": "has", "value": "P00519"}}
    ) == ["abl1"]
    assert find(
        world, {**body, "where": {"field": "uniprot_ids", "op": "is_set", "value": True}}
    ) == ["abl1"]
    circular = {"field": "topology", "op": "eq", "value": "circular"}
    assert find(world, {"type": "acme/dna.DNASequence", "where": circular}) == [
        lab["lambda"]["hrid"]
    ]


def test_lists_of_references_and_extension_fields(world: World, lab: dict[str, Any]) -> None:
    from scan_fixtures import clean_blob

    from iki_server.files.models import File

    blob = clean_blob(sha256="a" * 64, size=10, storage_uri="s3://iki/a")
    pdb = File.objects.create(
        blob=blob, name="1abc.pdb", media_type="chemical/x-pdb", project=world.project
    )
    api = api_as(world)
    values = {"structure": str(pdb.pk), "chains": [lab["abl1"]["id"]], "ranking": {"rank": 1}}
    one = made(api, world.project, {**values, "method": "xray"}, "acme/protein.ProteinStructure")
    two = made(
        api,
        world.project,
        {"structure": str(pdb.pk), "method": "nmr"},
        "acme/protein.ProteinStructure",
    )
    body = {"type": "acme/protein.ProteinStructure"}
    has = {"field": "chains", "op": "has", "value": lab["abl1"]["hrid"]}
    assert find(world, {**body, "where": has}) == [one["hrid"]]
    assert find(world, {**body, "where": {"field": "chains", "op": "is_set", "value": False}}) == [
        two["hrid"]
    ]
    # ranking is the structure_prediction plugin's: it's in another table.
    assert find(world, {**body, "where": {"field": "ranking", "op": "is_set", "value": True}}) == [
        one["hrid"]
    ]
    assert find(
        world, {**body, "where": {"field": "structure", "op": "eq", "value": str(pdb.pk)}}
    ) == [one["hrid"], two["hrid"]]
    assert find(
        world, {**body, "where": {"field": "method", "op": "in", "value": ["nmr", "cryo_em"]}}
    ) == [two["hrid"]]


def test_every_entity_has_its_own_columns(world: World, lab: dict[str, Any]) -> None:
    hrids = {"field": "hrid", "op": "in", "value": [lab["abl1"]["hrid"], lab["puc19"]["hrid"]]}
    assert find(world, {"where": hrids}) == ["pUC19 kinase", "abl1"]
    proteins = {"field": "type", "op": "eq", "value": "acme/protein.Protein"}
    assert len(find(world, {"where": proteins})) == 4
    mine = {"field": "created_by", "op": "eq", "value": str(world.users["editor"].pk)}
    assert len(find(world, {"where": mine})) == 6
    since = {"field": "created_at", "op": "gte", "value": "2026-01-01T00:00:00+01:00"}
    assert len(find(world, {"where": since})) == 6
    before = {"field": "updated_at", "op": "lt", "value": "2026-01-01T00:00:00Z"}
    assert find(world, {"where": before}) == []
    assert find(world, {"where": {"field": "archived_at", "op": "is_set", "value": True}}) == []


def test_only_entities_you_can_read(world: World, lab: dict[str, Any]) -> None:
    assert find(world, {"type": "acme/protein.Protein"}, "outsider") == []
    # Naming one you can't read reveals nothing about it.
    body = {
        "type": "acme/protein.Protein",
        "where": {"field": "encoded_by", "op": "eq", "value": lab["puc19"]["hrid"]},
    }
    response = api_as(world, "outsider").post("/entities/search", body)
    assert problem(response, 422, "validation_failed")["errors"] == [
        {"pointer": "#/where/value", "detail": "refers to no entity you can read."}
    ]


# --- Mistakes -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {
                "type": "acme/protein.Protein",
                "where": {"field": "colour", "op": "eq", "value": "red"},
            },
            [{"pointer": "#/where/field", "detail": "acme/protein.Protein has no field `colour`."}],
        ),
        (
            {"where": {"field": "name", "op": "eq", "value": "x"}},
            [
                {
                    "pointer": "#/where/field",
                    "detail": "every entity has no field `name`. Name a type to search its fields.",
                }
            ],
        ),
        (
            {
                "type": "acme/protein.Protein",
                "where": {
                    "all": [
                        {"field": "host", "op": "gt", "value": "x"},
                        {"field": "temperature_optimum", "op": "lt", "value": "warm"},
                        {
                            "field": "temperature_optimum",
                            "op": "lt",
                            "value": {"value": 1, "unit": "kg"},
                        },
                    ]
                },
            },
            [
                {
                    "pointer": "#/where/all/0/op",
                    "detail": "`host` takes `is_set`, `eq`, `ne`, `in`, `contains` or "
                    "`starts_with`, not `gt`.",
                },
                {
                    "pointer": "#/where/all/1/value",
                    "detail": 'must be a number in Cel, or {"value": …, "unit": …}.',
                },
                {
                    "pointer": "#/where/all/2/value",
                    "detail": "has a unit Iki can't use here: `kg` and `Cel` measure different "
                    "things, so values can't convert.",
                },
            ],
        ),
        (
            {
                "type": "acme/protein.Protein",
                # 10³⁹⁶ K is past what a float holds.
                "where": {
                    "field": "temperature_optimum",
                    "op": "lt",
                    "value": {"value": 1, "unit": "10*99.10*99.10*99.10*99.K"},
                },
            },
            [
                {
                    "pointer": "#/where/value",
                    "detail": "has a unit Iki can't use here: 1 `10*99.10*99.10*99.10*99.K` has "
                    "no value in `Cel`: it's beyond what a number can hold.",
                },
            ],
        ),
        (
            {
                "type": "acme/protein.Protein",
                # Refused before it's worked out: 10¹⁰⁰⁰⁰⁰⁰⁰⁰ would take hours and gigabytes.
                "where": {
                    "field": "temperature_optimum",
                    "op": "lt",
                    "value": {"value": 1, "unit": "10*1000000000.K"},
                },
            },
            [
                {
                    "pointer": "#/where/value",
                    "detail": "has a unit Iki can't use here: `1000000000` is too large an "
                    "exponent: a unit's are at most 99.",
                },
            ],
        ),
        (
            {
                "type": "acme/dna.DNASequence",
                "where": {"field": "topology", "op": "in", "value": ["round"]},
            },
            [{"pointer": "#/where/value/0", "detail": "must be one of `linear` or `circular`."}],
        ),
        (
            {
                "type": "acme/protein.Protein",
                "where": {"field": "summary", "op": "contains", "value": "  "},
            },
            [{"pointer": "#/where/value", "detail": "must be some text, up to 200 characters."}],
        ),
        (
            {"type": "acme/protein.Protein", "where": {"field": "name", "op": "eq"}},
            [{"pointer": "#/where/value", "detail": "is missing."}],
        ),
        (
            {"type": "acme/protein.Protein", "where": {"all": []}},
            [{"pointer": "#/where/all", "detail": "must be a list of conditions."}],
        ),
        (
            {
                "type": "acme/protein.Protein",
                "where": {"field": "name", "op": "eq", "value": "x", "all": []},
            },
            [{"pointer": "#/where", "detail": "has `all`, so it can't have anything else."}],
        ),
        (
            {"type": "acme/protein.Protein", "sort": ["uniprot_ids"]},
            [{"pointer": "#/sort/0", "detail": "`uniprot_ids` can't be sorted by."}],
        ),
        (
            {"type": "acme/protein.Protein", "sort": ["colour"]},
            [{"pointer": "#/sort/0", "detail": "There’s no field `colour` to sort by."}],
        ),
        (
            {"type": "acme/protein.Prion"},
            [{"pointer": "#/type", "detail": "There’s no entity type acme/protein.Prion."}],
        ),
    ],
)
def test_mistakes_point_at_the_condition(world: World, body: dict[str, Any], expected: Any) -> None:
    assert errors(world, body) == expected


def test_searches_have_bounds(world: World) -> None:
    leaf = {"field": "hrid", "op": "eq", "value": "PRT-000001"}
    many = {"any": [leaf] * (search.MAX_CONDITIONS + 5)}
    assert errors(world, {"where": many}) == [
        {
            "pointer": f"#/where/any/{search.MAX_CONDITIONS}",
            "detail": "is one condition too many: at most 50.",
        }
    ]
    deep: dict[str, Any] = leaf
    for _ in range(search.MAX_DEPTH):
        deep = {"not": deep}
    pointer = "#/where" + "/not" * search.MAX_DEPTH
    assert errors(world, {"where": deep}) == [
        {"pointer": pointer, "detail": "nests too deeply: at most 6 levels."}
    ]
    values = {"field": "hrid", "op": "in", "value": ["PRT-000001"] * 101}
    assert errors(world, {"where": values}) == [
        {"pointer": "#/where/value", "detail": "must be a list of 1 to 100 values."}
    ]


def test_searches_that_run_too_long_are_stopped(world: World) -> None:
    with pytest.raises(search.TooSlow), search.time_limit(10), connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(1)")


def test_the_api_says_when_a_search_ran_too_long(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: Any, **kwargs: Any) -> Any:
        raise search.TooSlow

    monkeypatch.setattr(search, "page", slow)
    body = problem(api_as(world, "viewer").post("/entities/search", {}), 422, "search_too_slow")
    assert body["detail"].startswith("This search took too long.")


@pytest.mark.parametrize(
    ("term", "scoped", "hint"),
    [("P1", False, "term"), ("protein", False, "project"), ("protein", True, "term")],
)
def test_a_text_timeout_only_discloses_how_to_narrow_it(
    world: World, term: str, scoped: bool, hint: str
) -> None:
    api = api_as(world, "viewer")
    params = {"q": term}
    if scoped:
        params["project"] = str(world.project.pk)
    with patch("iki_server.api.entities._search_out", side_effect=search.TooSlow):
        for response in (api.get("/entities", **params), api.post("/entities/search", params)):
            refusal = problem(response, 422, "search_too_broad")
            assert refusal["narrow_by"] == hint
            assert set(refusal) == {
                "type",
                "title",
                "detail",
                "code",
                "status",
                "request_id",
                "narrow_by",
            }


def test_hidden_hits_exhaust_the_candidate_budget_without_disclosing_counts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor, reader = api_as(world), api_as(world, "viewer")
    other = Project.objects.create(team=world.team, name="Hidden work")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_NAME_WINDOW", 1)
    monkeypatch.setattr(search, "_CONTINUATION_HITS", 2)
    query = {"q": "protein", "type": PROTEIN}
    made(editor, world.project, {"name": "protein one", "sequence": "MKVL"}, PROTEIN)
    made(editor, other, {"name": "protein two", "sequence": "MKVA"}, PROTEIN)
    # An exact fit still answers, even when the last candidate is hidden.
    assert find(world, query) == ["protein one"]
    refusals = []
    for residue in "CDE":
        made(editor, other, {"name": f"protein {residue}", "sequence": f"MKV{residue}"}, PROTEIN)
        for response in (reader.get("/entities", **query), reader.post("/entities/search", query)):
            refused = problem(response, 422, "search_too_broad")
            assert refused["narrow_by"] == "project"
            refusals.append({k: v for k, v in refused.items() if k != "request_id"})
    assert all(item == refusals[0] for item in refusals)
    assert find(world, query | {"project": str(world.project.pk)}) == ["protein one"]
    assert find(world, query | {"q": "protein one"}) == ["protein one"]


def test_short_terms_can_fill_the_ordered_window_and_continue(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor, reader = api_as(world), api_as(world, "viewer")
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_SHORT_LINKS", 3)
    # Each new protein also creates its registry entry in the ordered key space.
    monkeypatch.setattr(search, "_NAME_WINDOW", 4)
    params = {"type": PROTEIN, "project": str(world.project.pk), "q": "P1", "limit": 1}
    ids = []
    for i, residue in enumerate("ACDEFG"):
        record = made(
            editor,
            world.project,
            {"name": f"P1 {i}" if i < 3 else f"Other {i}", "sequence": f"MKV{residue}"},
            PROTEIN,
        )
        ids.append(record["id"])
    # Start just before the matching records, irrespective of the world's seed rows.
    page = reader.get("/entities", **params, cursor=cursor_after(ids[0])).json()
    assert [row["id"] for row in page["items"]] == ids[1:2], page
    assert page["next_cursor"] == cursor_after(ids[1])
    for response in (
        reader.get("/entities", **params, cursor=page["next_cursor"]),
        reader.post("/entities/search", params | {"sort": ["-hrid"]}),
    ):
        assert problem(response, 422, "search_too_broad")["narrow_by"] == "term"


# --- Sorting and pages --------------------------------------------------------------------------


def test_sorted_by_a_field_with_unset_values_last(world: World, lab: dict[str, Any]) -> None:
    body: dict[str, Any] = {"type": "acme/protein.Protein", "sort": ["host"]}
    # Ties (the two human proteins) keep the order they were made in, across pages.
    assert find(world, body) == ["lacz", "abl1", "src", "mystery"]
    # Descending reverses it, ties too, as an index reads backwards; unset values stay last.
    body["sort"] = ["-host"]
    assert find(world, body) == ["src", "abl1", "lacz", "mystery"]
    by_age = {"type": "acme/dna.Sequence", "sort": ["-created_at"]}
    assert find(world, by_age) == [
        "mystery",
        "lacz",
        "src",
        "abl1",
        lab["lambda"]["hrid"],
        "pUC19 kinase",
    ]


def test_a_sort_too_long_for_a_page_is_refused_at_once(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A field without an index sorts every match: past what a page can sort in time,
    the search says so before it starts, not when its time is up (ADR 0103)."""
    monkeypatch.setattr(search, "UNINDEXED_SORT_MAX", 0)
    api = api_as(world, "viewer")
    body = {"type": "acme/protein.Protein", "sort": ["temperature_optimum"]}
    refused = problem(api.post("/entities/search", body), 422, "search_too_slow")
    assert refused["detail"].startswith("Sorting about ")
    assert refused["detail"].endswith(
        " proteins by Temperature optimum would take too long: it isn't indexed. Narrow "
        "the search with conditions on indexed fields, or sort by an indexed field."
    )
    # An indexed field's index orders it, however many there are.
    indexed = {"type": "acme/protein.Protein", "sort": ["molecular_weight"]}
    assert api.post("/entities/search", indexed).status_code == 200


def test_cursors_belong_to_their_search(world: World, lab: dict[str, Any]) -> None:
    api = api_as(world, "viewer")
    body = {"type": "acme/protein.Protein", "sort": ["host"], "limit": 1}
    cursor = api.post("/entities/search", body).json()["next_cursor"]
    other = {**body, "sort": ["name"], "cursor": cursor}
    assert problem(api.post("/entities/search", other), 422, "validation_failed")["errors"] == [
        {"pointer": "#/cursor", "detail": "This cursor is from a search sorted another way."}
    ]
    forged = {**body, "cursor": cursor[:-2] + "xx"}
    assert problem(api.post("/entities/search", forged), 422, "validation_failed")["errors"] == [
        {"pointer": "#/cursor", "detail": "Not a cursor from this API."}
    ]


PROTEIN = "acme/protein.Protein"


def _numbered(world: World, hrids: list[str]) -> None:
    """Proteins with these HRIDs, as an import keeps them from where they were made."""
    api = api_as(world)
    for residue, hrid in zip("ACDEFGHIK", hrids, strict=False):
        record = made(api, world.project, {"sequence": f"MKW{residue}"}, PROTEIN)
        entity = Entity.objects.get(pk=record["id"])
        Entity.objects.filter(pk__in=[entity.pk, entity.entry_id]).update(hrid=hrid)


@pytest.mark.parametrize("type_name", [PROTEIN, None])
def test_hrids_sort_by_bytes_with_each_prefix_together(world: World, type_name: str | None) -> None:
    """Byte order (ADR 0103): a hyphen sorts before every digit and letter, so each prefix's
    IDs are together, ``AA1-`` after all of ``AA-``. Numbers past their padding sort by
    their digits, as text: ``PRT-1000000`` before ``PRT-999999``."""
    _numbered(world, ["AA-200", "AA1-000", "AA-100", "AA0-500", "PRT-999999", "PRT-1000000"])
    scope: dict[str, Any] = {"type": type_name} if type_name else {}
    every = ["AA-100", "AA-200", "AA0-500", "AA1-000", "PRT-1000000", "PRT-999999"]
    ids = find(world, scope | {"sort": ["hrid"], "q": None})
    assert [h for h in ids if h in every] == every
    down = find(world, scope | {"sort": ["-hrid"]})
    assert [h for h in down if h in every] == every[::-1]
    for q, expected in (("AA-", ["AA-100", "AA-200"]), ("aa1-", ["AA1-000"])):
        for descending in (False, True):
            body = scope | {"q": q, "sort": [("-" if descending else "") + ("hrid")]}
            assert find(world, body) == (expected[::-1] if descending else expected), body
    # By a field first, then by HRID: none has a name, so the HRIDs order them all.
    body = scope | {"q": "AA", "sort": ["name", "hrid"]}
    if type_name is not None:
        assert find(world, body) == every[:4]


def test_prefix_endpoints_and_literal_pattern_characters(world: World) -> None:
    _numbered(world, ["SMP-000099", "SMP-000100", "ZZ-999", "ZZ-9999", "ZZ0-999"])
    api = api_as(world)
    literal = made(api, world.project, {"sequence": "MDKG", "name": "SMP-00_%"}, PROTEIN)
    for q, expected in (
        ("smp-0000", ["SMP-000099"]),
        ("zz-", ["ZZ-999", "ZZ-9999"]),
        ("zz-99", ["ZZ-999", "ZZ-9999"]),
        ("SMP-00_", [literal["hrid"]]),
        ("SMP-00%", []),
    ):
        request = search.Search(type=PROTEIN, q=q, sort="hrid")
        found = search.queryset(world.users["viewer"], request).order_by("hrid")
        assert list(found.values_list("hrid", flat=True)) == expected
        body = {"type": PROTEIN, "q": q, "sort": ["hrid"]}
        page = api_as(world, "viewer").post("/entities/search", body).json()
        assert [item["hrid"] for item in page["items"]] == expected


def test_a_cursor_in_hrid_order_from_before_byte_order_starts_again(
    world: World, lab: dict[str, Any]
) -> None:
    """A cursor of a page in HRID order names a place in the order it was made in. One
    signed before HRIDs sorted by bytes (ADR 0103) is no cursor of this API's; cursors of
    other orders go on as before."""
    api = api_as(world, "viewer")
    sorts: list[dict[str, Any]] = [
        {"sort": ["hrid"]},
        {"sort": ["-hrid"]},
        {"sort": ["name", "hrid"]},
        {"sort": ["hrid"], "q": "PRT-"},
    ]
    for order in sorts:
        body = {"type": PROTEIN, "limit": 1, **order}
        cursor = api.post("/entities/search", body).json()["next_cursor"]
        assert cursor and api.post("/entities/search", body | {"cursor": cursor}).status_code == 200
        payload = signing.Signer(salt=search._HRID_SALT).unsign_object(cursor)
        before = signing.Signer(salt="iki.entities.search").sign_object(payload, compress=True)
        refused = problem(
            api.post("/entities/search", body | {"cursor": before}), 422, "validation_failed"
        )
        assert refused["errors"] == [
            {"pointer": "#/cursor", "detail": "Not a cursor from this API."}
        ]
    for order in ({"sort": ["name"]}, {"sort": ["created_at"]}, {}):
        body = {"type": PROTEIN, "limit": 1, **order}
        cursor = api.post("/entities/search", body).json()["next_cursor"]
        # Signed as before: it goes on.
        signing.Signer(salt="iki.entities.search").unsign_object(cursor)
        assert api.post("/entities/search", body | {"cursor": cursor}).status_code == 200


@pytest.mark.wasm
def test_validating_search_text_does_not_look_for_matches(world: World) -> None:
    from test_apps import GRID, app, with_props
    from test_collections import collection, make
    from test_component_places import PATH, PROTEIN
    from test_saved_searches import save

    editor = api_as(world)
    with patch.object(search, "matching", wraps=search.matching) as lookup:
        for bad in ("a" * 201, 42):
            query = {"type": PROTEIN, "q": bad}
            for response, pointer in (
                (save(editor, world, query=query), "#/query/q"),
                (make(editor, world, query, "search"), "#/search/q"),
                (collection(editor, world, search=query), "#/values/search"),
                (app(editor, world.project, with_props(GRID, q=bad)), "#/values/spec"),
                (editor.post(PATH, {"search": query}), "#/search/q"),
            ):
                errors = problem(response, 422, "validation_failed")["errors"]
                assert errors[0]["pointer"] == pointer, errors
        # q is literal text. Its schema checks the length and type, even when
        # no results are needed.
        text = "[]" * 100
        query = {"type": PROTEIN, "q": text}
        assert save(editor, world, query=query).status_code == 201
        assert app(editor, world.project, with_props(GRID, q=text)).status_code == 201
        made = collection(editor, world, search=query)
        assert made.status_code == 201
        lookup.assert_not_called()
        # A component validates the place first, then runs the refined query.
        # Only execution should look up its text and the collection's text.
        request = {"search": {**query, "collection": made.json()["id"]}}
        assert editor.post(PATH, request).status_code == 200
        assert lookup.call_count == 2


def test_scoped_word_only_counts_hits_after_link_overflow(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = world.users["viewer"]
    project = world.project
    n = ProjectLink.objects.filter(project=project).count()
    wanted = search.Search(type=PROTEIN, project=project.pk, q="abl1")
    with access.projects_read_now(user):
        for link_limit, hit_limit, probes, by_hit in (
            (n, 2, 0, False),  # An exact fit never counts hits.
            (n - 1, 2, 1, True),  # One hit. Use it to look up the record.
            (n - 1, 1, 1, False),  # Reaching the hit cap keeps the links plan.
        ):
            monkeypatch.setattr(search, "_LINK_LIMIT", link_limit)
            monkeypatch.setattr(search, "_HIT_LIMIT", hit_limit)
            for grid in (True, False):
                with CaptureQueriesContext(connection) as calls:
                    if grid:
                        items, after = search.result_page(user, wanted, None, 2)
                        assert after is None
                    else:
                        items = list(search.queryset(user, wanted))
                assert [str(row.pk) for row in items] == [lab["abl1"]["id"]]
                sql = [call["sql"] for call in calls]
                counts = [s for s in sql if "COUNT(*)" in s and "ILIKE" in s]
                assert len(counts) == probes
                if probes:
                    assert f"LIMIT {hit_limit}" in counts[0]
                    assert any(" = ANY(ARRAY(" in s and "ILIKE" in s for s in sql) is by_hit


def test_rare_word_rechecks_the_text_and_project_before_paging(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    user = world.users["outsider"]
    other = Project.objects.create(team=world.other_team, name="Shared proteins")
    ProjectMembership.objects.create(project=other, user=user, role=ProjectRole.VIEWER)
    wanted = search.Search(type=PROTEIN, project=other.pk, q="PRT", sort="hrid")
    links = [
        ProjectLink.objects.create(project=other, entity_id=lab[name]["id"])
        for name in ("src", "lacz", "mystery")
    ]
    # A lazy search must read current links. No private match can fill the page.
    found = search.queryset(user, wanted)
    links[0].delete()
    visible = [lab[name]["id"] for name in ("lacz", "mystery")]
    assert [str(pk) for pk in found.order_by("hrid").values_list("pk", flat=True)] == visible
    first, after = search.result_page(user, wanted, None, 1)
    assert after and [str(row.pk) for row in first] == visible[:1]
    last, after = search.result_page(user, wanted, after, 1)
    assert after is None and [str(row.pk) for row in last] == visible[1:]
    # A probe finding no hits is not an empty result cached across snapshots.
    new = search.queryset(user, search.Search(type=PROTEIN, project=other.pk, q="thiolase"))
    made_record = made(
        api_as(world), world.project, {"name": "thiolase", "sequence": "MAG"}, PROTEIN
    )
    ProjectLink.objects.create(project=other, entity_id=made_record["id"])
    assert str(new.get().pk) == made_record["id"]


def test_plain_text_starts_from_the_requested_links_and_rereads_them(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = world.users["outsider"]
    shared = Project.objects.create(team=world.other_team, name="Shared")
    other = Project.objects.create(team=world.other_team, name="Second copy")
    for project in (shared, other):
        ProjectMembership.objects.create(project=project, user=user, role=ProjectRole.VIEWER)
    # A project can be small even when the reader can open more elsewhere.
    for name in ("abl1", "src", "lacz"):
        ProjectLink.objects.create(project=shared, entity_id=lab[name]["id"])
    duplicate = ProjectLink.objects.create(project=other, entity_id=lab["src"]["id"])
    monkeypatch.setattr(search, "_LINK_LIMIT", 3)
    wanted = search.Search(type="acme/protein.Protein", q="s", sort="name")
    with access.projects_read_now(user):
        wide = search.queryset(user, wanted)
        assert "ANY(ARRAY(" not in str(wide.query)
        assert wide.count() == 1
        scoped = search.queryset(user, search.Search(q="s", project=shared.pk))
        assert "ANY(ARRAY(" in str(scoped.query)
        assert scoped.count() == 1
        # Even a reader of more than the cap gets a link-first page when
        # searching just this project. One type already has the project join.
        for kind in (None, "acme/protein.Protein"):
            request = search.Search(type=kind, project=shared.pk, q="s", sort="hrid")
            with CaptureQueriesContext(connection) as calls:
                items, cursor = search.result_page(user, request, None, 10)
            assert [str(row.pk) for row in items] == [lab["src"]["id"]]
            assert cursor is None
            sql = [call["sql"] for call in calls.captured_queries]
            probe_sql = "LIMIT 1 OFFSET 3" if kind is None else "HAVING count(*) <= 3"
            assert sum(probe_sql in query for query in sql) == 1
            assert not any("first_keys" in query for query in sql)
            # Both paths use ANY. Across types the array comes from links.
            # For one type it comes from UUIDs already bound by the probe.
            linked = r'ANY\(ARRAY\(SELECT [^ ]+\."entity_id"'
            assert any(re.search(linked, query) for query in sql) is (kind is None)
            assert any("SELECT unnest(" in q and "WITH authorized" in q for q in sql) is (
                kind is not None
            )
        monkeypatch.setattr(search, "_LINK_LIMIT", 4)
        assert search.queryset(user, wanted).count() == 1
        duplicate.delete()
        monkeypatch.setattr(search, "_LINK_LIMIT", 3)
        with CaptureQueriesContext(connection) as probe:
            found = search.queryset(user, wanted)
        assert any("LIMIT 1 OFFSET 3" in q["sql"] for q in probe.captured_queries)
        assert "ANY(ARRAY(" in str(found.query)
        # The duplicate is gone. Remove src's last readable link after the
        # probe. Execute the already-built query without probing again.
        ProjectLink.objects.filter(project=shared, entity_id=lab["src"]["id"]).delete()
        with CaptureQueriesContext(connection) as statement:
            assert not found.exists()
        assert len(statement) == 1
        assert "ANY(ARRAY(" in statement[0]["sql"]
        # A new link must also take effect with the same predicate.
        ProjectLink.objects.create(project=shared, entity_id=lab["mystery"]["id"])
        assert [str(row.pk) for row in found] == [lab["mystery"]["id"]]
    ProjectMembership.objects.filter(project=shared, user=user).delete()
    assert search.queryset(user, wanted).count() == 0


@pytest.mark.parametrize("sort", [None, "created_at", "hrid"])
@pytest.mark.parametrize("descending", [False, True])
def test_order_after_the_bounded_project_lookup(
    world: World, lab: dict[str, Any], sort: str | None, descending: bool
) -> None:
    query: dict[str, Any] = {
        "type": PROTEIN,
        "project": str(world.project.pk),
        "q": "PRT",
        "where": {"field": "host", "op": "is_set", "value": True},
    }
    if sort:
        query["sort"] = [("-" if descending else "") + sort]
    with CaptureQueriesContext(connection) as calls:
        names = find(world, query)
    expected = ["abl1", "src", "lacz"]
    assert names == (expected[::-1] if sort and descending else expected)
    pages = [c["sql"] for c in calls if "WITH authorized AS MATERIALIZED" in c["sql"]]
    assert len(pages) == 2
    for statement in pages:
        fetch, cut = statement.split("SELECT * FROM authorized")
        assert " = ANY(" in fetch and "ORDER BY" not in fetch
        assert "ORDER BY" in cut and "LIMIT 3" in cut


@pytest.mark.parametrize("order", [[], ["hrid"]])
@pytest.mark.parametrize("cap", [1, 1_001])
def test_scoped_word_above_the_link_limit_checks_only_the_project(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch, order: list[str], cap: int
) -> None:
    shared = Project.objects.create(team=world.team, name="Selected proteins")
    ProjectMembership.objects.create(
        project=shared, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    ProjectLink.objects.create(project=shared, entity_id=lab["src"]["id"])
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_HIT_LIMIT", cap)
    query = {"type": PROTEIN, "project": str(shared.pk), "sort": order}
    with CaptureQueriesContext(connection) as calls:
        assert find(world, query | {"q": "abl1"}) == []
        assert find(world, query | {"q": "src"}) == ["src"]
    assert not any("first_keys" in call["sql"] for call in calls)


def test_plain_text_pages_and_counts_match_across_the_link_limit(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    wanted = {"type": "acme/protein.Protein", "q": "PRT", "sort": ["name"]}
    user = world.users["viewer"]
    for limit in (50_000, 0):
        monkeypatch.setattr(search, "_LINK_LIMIT", limit)
        assert find(world, wanted) == ["abl1", "lacz", "mystery", "src"]
        assert search.queryset(user, search.Search(q="PRT")).count() == 4


# --- Indexes ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("where", "index"),
    [
        (search.Search(type="acme/protein.Protein", q="kin"), "iki_entity_hrid_trgm"),
        (
            search.Search(
                type="acme/protein.Protein",
                where={"field": "host", "op": "contains", "value": "sapi"},
            ),
            "host_trgm_",
        ),
        (
            search.Search(
                type="acme/protein.Protein",
                where={"field": "summary", "op": "matches", "value": "kinase"},
            ),
            "summary_fts_",
        ),
    ],
)
def test_text_searches_use_their_indexes(
    world: World, where: search.Search, index: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if index == "iki_entity_hrid_trgm":
        # Exercise the trigram index above the link limit.
        made(
            api_as(world),
            world.project,
            {"name": "kinase", "sequence": "MKVL"},
            "acme/protein.Protein",
        )
        monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    found = search.queryset(world.users["viewer"], where)
    with connection.cursor() as cursor:
        # Tables this small would be scanned: leave the planner only index-driven bitmaps.
        for scan in ("seqscan", "indexscan", "indexonlyscan"):
            cursor.execute(f"SET LOCAL enable_{scan} = off")
        sql, params = found.query.sql_with_params()
        cursor.execute(f"EXPLAIN {sql}", params)
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert index in plan, plan


def _index_scans(plan: dict[str, Any]) -> list[dict[str, Any]]:
    found = [plan] if "Index Name" in plan else []
    for child in plan.get("Plans", []):
        found += _index_scans(child)
    return found


def _load_ids(world: World, first: int) -> None:
    # A mix of imported HRIDs. Every tenth record of each half is a protein.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iki_entity (id, type, hrid, owner_project_id, revision)
            SELECT gen_random_uuid(),
                   CASE WHEN n %% 10 = 0 THEN %s ELSE 'acme/protein.Batch' END,
                   'PRT-' || (800000 + 2 * n + %s), %s, 1
            FROM generate_series(0, 9999) n
            """,
            [PROTEIN, first, world.project.pk],
        )


@pytest.mark.django_db(transaction=True)
def test_an_hrid_prefix_is_one_range_of_the_ordinary_index(
    world: World, subtests: pytest.Subtests
) -> None:
    """The typed and all-type indexes each bound both ends of a prefix (ADR 0103)."""
    from test_import_plans import _sample

    _load_ids(world, 0)
    committed = Entity.objects.count()
    with transaction.atomic():
        _load_ids(world, 1)
        # Include two real entries whose records share their IDs.
        _numbered(world, ["PRT-8051000", "PRT-8057000"])
        # Another session can see the new pages but only the first half of the rows.
        assert _sample("iki_entity") == committed
        for stale in (True, False):
            if not stale:
                with connection.cursor() as cursor:
                    cursor.execute("ANALYZE iki_entity")
            for typed in (True, False):
                for descending in (False, True):
                    with subtests.test(stale=stale, typed=typed, descending=descending):
                        _prefix_range(typed, descending)


def _prefix_range(typed: bool, descending: bool) -> None:
    prefix = "prt-805"
    found = Entity.objects.filter(search._hrid_match(prefix))
    if typed:
        found = found.filter(type=PROTEIN)
    # Explain the page and its look-ahead. Sorting every match can be
    # cheaper on this small table, especially after earlier writes.
    request = search.Search(
        type=PROTEIN if typed else None, q=prefix, sort="hrid", descending=descending
    )
    with CaptureQueriesContext(connection) as ran:
        page, more = search.page(found.only("hrid"), request, None, 50)
    (sql,) = (q["sql"] for q in ran if "LIMIT 51" in q["sql"])
    assert "LIKE" not in sql  # Even a literal can switch to a trigram scan.
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) {sql}")
        plan = cursor.fetchone()[0][0]["Plan"]
    (scan,) = plan["Plans"]
    assert scan["Node Type"] in ("Index Scan", "Index Only Scan"), plan
    assert scan["Index Name"] == ("iki_entity_hrid_sorted" if typed else "iki_entity_hrid_id"), plan
    bounds = scan["Index Cond"]
    assert ">= 'PRT-805'" in bounds and "< 'PRT-806'" in bounds, bounds
    expected = [f"PRT-{n}" for n in range(805000, 806000) if not typed or n % 20 in (0, 1)]
    expected.extend(["PRT-8051000", "PRT-8057000"] * 2)  # The record and its entry.
    assert scan["Actual Loops"] == 1, scan
    assert scan["Actual Rows"] == 51, scan
    assert not scan.get("Rows Removed by Filter") and not scan.get("Rows Removed by Index Recheck")
    expected.sort(reverse=descending)
    assert more and [e.hrid for e in page] == expected[:50]
    sign = "-" if descending else ""
    keys = found.order_by(f"{sign}hrid", f"{sign}pk").values_list("hrid", flat=True)
    assert list(keys) == expected


@pytest.mark.django_db(transaction=True)
def test_an_id_window_starts_at_the_cursor_even_with_ties(
    world: World, monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    from test_import_plans import _sample

    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_NAME_WINDOW", 8)
    # Three projects share one registry entry. Resume at its middle record.
    editor = api_as(world)
    projects = [world.project]
    for name in ("East", "West"):
        project = Project.objects.create(team=world.team, name=name)
        for user, role in (("editor", ProjectRole.EDITOR), ("viewer", ProjectRole.VIEWER)):
            ProjectMembership.objects.create(project=project, user=world.users[user], role=role)
        projects.append(project)
    rows = [made(editor, p, {"sequence": "MKVL"}, PROTEIN) for p in projects]
    assert len({row["hrid"] for row in rows}) == 1
    boundary = "PRT-8100010"
    records = Entity.objects.filter(pk__in=[r["id"] for r in rows])
    low, middle, high = records.order_by("pk").values_list("pk", flat=True)
    Entity.objects.filter(hrid=rows[0]["hrid"]).update(hrid=boundary)
    _load_ids(world, 0)
    committed = Entity.objects.count()
    with transaction.atomic(), connection.cursor() as cursor:
        _load_ids(world, 1)
        assert _sample("iki_entity") == committed
        for stale in (True, False):
            if not stale:
                cursor.execute("ANALYZE iki_entity")
            for descending in (False, True):
                with subtests.test(stale=stale, descending=descending):
                    after = search._encode(("hrid", descending), boundary, middle)
                    query = search.Search(
                        type=PROTEIN, q="PRT-8", sort="hrid", descending=descending
                    )
                    with CaptureQueriesContext(connection) as ran:
                        page, more = search.result_page(world.users["viewer"], query, after, 1)
                    assert [e.pk for e in page] == [low if descending else high]
                    assert more is None
                    (sql,) = (q["sql"] for q in ran if "WITH first_keys" in q["sql"])
                    cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) {sql}")
                    plan = cursor.fetchone()[0][0]["Plan"]
                    (scan,) = [
                        s for s in _index_scans(plan) if s["Index Name"] == "iki_entity_hrid_id"
                    ]
                    # Read in key order directly from the tie, even going backwards.
                    assert scan["Node Type"] in ("Index Only Scan", "Index Scan")
                    assert scan["Actual Loops"] == 1
                    assert scan["Actual Rows"] <= search._NAME_WINDOW
                    assert scan["Shared Hit Blocks"] + scan["Shared Read Blocks"] <= 32
                    # Counting the same boundary twice can make the planner sort
                    # half a million keys to supply the first window.
                    condition = scan["Index Cond"]
                    assert "uuid_send(id)" in condition and middle.hex in condition, condition
                    assert condition.count(boundary) == 1, condition


def test_a_window_looks_up_a_registrys_entries_only_for_its_own_records(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    editor = api_as(world)
    protein = made(editor, world.project, {"name": "Papain", "sequence": "MKVL"}, PROTEIN)
    # Newer records of another type that don't match: each is checked against
    # every title the search reads.
    sequences = [
        made(
            editor, world.project, {"bases": "ATGC" * n, "name": f"pUC {n}"}, "acme/dna.DNASequence"
        )
        for n in range(2, 14)
    ]
    # Each registry entry table whose fields title records, and the types it titles.
    tables: dict[str, set[str]] = {}
    for name, entity_type in registry.types().items():
        if entity_type.abstract or name == "iki/core.Entity":
            continue
        for model, _, entry in search._title_fields(name):
            if entry:
                tables.setdefault(model._meta.db_table, set()).add(name)
    assert tables
    reader = world.users["viewer"]
    wanted = search.Search(q="Papain", sort="created_at", descending=True)
    with CaptureQueriesContext(connection) as ran:
        rows, _ = search.result_page(reader, wanted, None, 10, keys_only=True)
    assert [str(row.pk) for row in rows] == [protein["id"]]
    (sql,) = (q["sql"] for q in ran if "WITH first_keys" in q["sql"])
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {sql}")
        plan = cursor.fetchone()[0][0]["Plan"]

    def nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
        return [node, *(n for child in node.get("Plans", []) for n in nodes(child))]

    # Only records of a registry's type have its entries: a DNA sequence's
    # key never reaches a protein entry's table, nor any other registry's.
    probes = [n for n in nodes(plan) if n.get("Relation Name") in tables]
    assert probes
    over = [
        (n["Relation Name"], n["Actual Loops"])
        for n in probes
        if n["Actual Loops"] > Entity.objects.filter(type__in=tables[n["Relation Name"]]).count()
    ]
    assert not over, (over, len(sequences))


def test_uuid_array_parameter_round_trips_through_postgres() -> None:
    first, last = UUID(int=0), UUID(int=2**128 - 1)
    with connection.cursor() as cursor:
        for keys in ((), (first,), (last, first, last)):
            # History and notebook readers pair each key with its own revision.
            numbers = list(range(1, len(keys) + 1))
            cursor.execute(
                "SELECT * FROM unnest(%s::uuid[], %s::integer[])",
                [uuid_array(iter(keys)), numbers],
            )
            assert cursor.fetchall() == list(zip(keys, numbers, strict=True))


def test_id_batches_need_a_readable_link_and_the_requested_project(
    world: World, lab: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reader can see only the shares from the source project. One
    # readable key from a different project must not pass the project filter.
    reader = world.users["outsider"]
    shared = Project.objects.create(team=world.other_team, name="Shared")
    ProjectMembership.objects.create(project=shared, user=reader, role=ProjectRole.VIEWER)
    other = Project.objects.create(team=world.other_team, name="Other")
    visible = Entity.objects.get(pk=lab["src"]["id"])
    hidden = Entity.objects.get(pk=lab["lacz"]["id"])
    extra = Entity.objects.create(type=PROTEIN, hrid="PRT-99999", owner_project=other)
    for row in (extra, visible):
        ProjectLink.objects.create(project=shared, entity=row)
    ProjectLink.objects.create(project=other, entity=extra)
    monkeypatch.setattr(search, "_NAME_WINDOW", 1)
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    with access.projects_read_now(reader):
        keys = (visible.pk, hidden.pk, extra.pk)
        source = world.project.pk
        assert not access.visible_of(reader, Entity, by_key=()).exists()
        assert set(access.visible_of(reader, Entity, by_key=keys)) == {visible, extra}
        assert list(access.visible_of(reader, Entity, by_key=keys, project=source)) == [visible]
        for text in ("PRT-", visible.hrid, hidden.hrid):
            wanted = search.Search(q=text, project=source, sort="hrid")
            rows, more = search.result_page(reader, wanted, None, 10)
            assert rows == ([] if text == hidden.hrid else [visible])
            assert more is None


def test_a_scoped_id_search_limits_both_branches_before_combining_them(world: World) -> None:
    user = world.users["viewer"]
    request = search.Search(type="acme/protein.Protein", project=world.project.pk, q="PRT-000123")
    with (
        access.projects_read_now(user),
        search.time_limit(indexed_joins=True),
        CaptureQueriesContext(connection) as queries,
        connection.cursor() as cursor,
    ):
        search.result_page(user, request, None, 20)
        # The exact lookup is followed by a page of prefix and title matches.
        (sql,) = (q["sql"] for q in queries if "PRT-000124" in q["sql"])
        cursor.execute(f"EXPLAIN {sql}")
        plan = "\n".join(row[0] for row in cursor.fetchall())
    # Even a tiny table must have independent limits for the two ordered
    # branches as well as the final page. Scale checks the index chosen at 10M.
    assert "Append" in plan and plan.count("Limit") >= 3, plan
    assert sql.count("LIMIT 21") == 3, sql
    assert "CROSS JOIN LATERAL" in sql, sql


@pytest.mark.parametrize(
    ("sort", "index"),
    [
        ({"sort": "hrid"}, "iki_entity_hrid_sorted"),
        ({"sort": "hrid", "descending": True}, "iki_entity_hrid_sorted"),
        # By type and when it changed, or when it changed across types (ADR 0176): on a test's
        # few rows Postgres may read either in order, filtering the other types out.
        ({"sort": "updated_at", "descending": True}, "iki_entity_updated|iki_entity_changed"),
    ],
)
def test_a_page_sorted_by_a_built_in_field_reads_it_in_order_from_an_index(
    world: World, lab: dict[str, Any], sort: dict[str, Any], index: str
) -> None:
    """A page sorted by ID or by when they last changed reads a page's worth of a type's
    entities in that order, however many there are (ADR 0103). A record shares its entry's
    ID, so the index holds every entity's, not only the ones kept unique."""
    wanted = search.Search(type="acme/protein.Protein", project=world.project.pk, **sort)
    found = search.queryset(world.users["viewer"], wanted)
    with CaptureQueriesContext(connection) as captured, search.time_limit():
        rows, _ = search.page(found, wanted, None, 2)
    assert rows
    (sql,) = [q["sql"] for q in captured.captured_queries if "ORDER BY" in q["sql"]]
    with connection.cursor() as cursor:
        # Tables this small would be scanned and sorted: leave the planner only an order
        # an index reads.
        for kind in ("seqscan", "sort", "incremental_sort"):
            cursor.execute(f"SET LOCAL enable_{kind} = off")
        cursor.execute("EXPLAIN " + sql.replace("%", "%%"))
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert re.search(index, plan), plan
    assert not re.search(rf"Sort Key: .*\b{sort['sort']}\b", plan), plan


@pytest.mark.django_db(transaction=True)
def test_bound_titles_and_record_fetch_share_a_snapshot(
    world: World, lab: dict[str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import closing

    viewer = api_as(world, "viewer")
    shared = Project.objects.create(team=world.team, name="Screens")
    grant = ProjectMembership.objects.create(
        project=shared, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    key = lab["abl1"]["id"]
    link = ProjectLink.objects.create(project=shared, entity_id=key)
    query = {"type": PROTEIN, "project": str(shared.pk), "q": "abl1", "sort": ["hrid"]}
    original = search._linked_titles

    def change(name: str, text: str, keys: tuple[Any, ...]) -> Any:
        hit = original(name, text, keys)
        # A concurrent rename, unlink and revocation after title matching.
        with closing(connection.copy()) as other, other.cursor() as writer:
            writer.execute("UPDATE iki__core_sequence SET name='changed' WHERE entity_id=%s", [key])
            writer.execute("DELETE FROM iki_entity_project WHERE id=%s", [link.pk])
            writer.execute(
                f'DELETE FROM "{ProjectMembership._meta.db_table}" WHERE id=%s',  # noqa: S608 - model metadata
                [grant.pk],
            )
        return hit

    with monkeypatch.context() as during:
        during.setattr(search, "_linked_titles", change)
        with CaptureQueriesContext(connection) as calls:
            response = viewer.post("/entities/search", query)
        assert response.status_code == 200, response.content
        [record] = response.json()["items"]
        assert (record["id"], record["values"]["name"]) == (key, "abl1")
        [title] = [
            c["sql"] for c in calls if "ILIKE" in c["sql"] and "iki__core_sequence" in c["sql"]
        ]
        assert " = ANY(" in title and "iki_entity" not in title
        assert sum(c["sql"].startswith("SET TRANSACTION") for c in calls) == 1
    # The next request sees the revocation. Restoring only membership
    # reveals the project again, but not the unlinked record.
    assert viewer.post("/entities/search", query).status_code == 404
    ProjectMembership.objects.create(
        project=shared, user=world.users["viewer"], role=ProjectRole.VIEWER
    )
    assert viewer.post("/entities/search", query | {"q": "changed"}).json()["items"] == []
    ProjectLink.objects.create(project=shared, entity_id=key)
    changed = viewer.post("/entities/search", query | {"q": "changed"}).json()
    assert [item["id"] for item in changed["items"]] == [key]


@pytest.mark.django_db(transaction=True)
def test_search_everything_opens_one_snapshot_for_all_groups(world: World) -> None:
    viewer = api_as(world, "viewer")
    with CaptureQueriesContext(connection) as calls:
        response = viewer.get("/search", q="protein")
    assert response.status_code == 200, response.content
    assert len(response.json()["groups"]) > 1
    assert sum(c["sql"].startswith("SET TRANSACTION") for c in calls) == 1
