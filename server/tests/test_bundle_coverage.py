"""Every table that holds a project's work is classified: moved by a bundle, rebuilt by an
import, the deployment's own, or not carried yet (ADR 0378)."""

from collections import Counter

import pytest

from iki_server.bundles import coverage, members


def test_every_table_of_a_projects_work_is_classified() -> None:
    tracked = coverage.tracked()
    classified = coverage.classified()
    unclassified = coverage.unclassified()
    assert not unclassified, (
        f"Classify {', '.join(unclassified)} in iki_server/bundles/coverage.py: does a bundle "
        "carry it, does an import rebuild it, is it the deployment's own, or not carried yet? "
        f"(It's reached by {' and '.join(' / '.join(tracked[m]) for m in unclassified)}.)"
    )
    gone = sorted(set(classified) - set(tracked))
    assert not gone, (
        f"{', '.join(gone)} no longer hold a project's work (or no longer exist): take them "
        "out of iki_server/bundles/coverage.py."
    )
    twice = [
        label
        for label, n in Counter(
            label for labels in coverage.CLASSES.values() for label in labels
        ).items()
        if n > 1
    ]
    assert not twice, f"{', '.join(twice)} are in more than one class."


def test_a_table_nobody_classified_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nothing is left not carried, and a table added later is still a decision: one
    # unclassified is named until someone says what a bundle does with it.
    assert coverage.NOT_YET == {}
    monkeypatch.delitem(coverage.CARRIED, "iki_searches.SavedSearch")
    assert coverage.unclassified() == ["iki_searches.SavedSearch"]


def test_a_table_reached_through_another_is_classified_too() -> None:
    # A comment's mentions hang off its message, which hangs off its thread, which is pinned
    # to a revision: moving comments means moving them all.
    tracked = coverage.tracked()
    assert tracked["iki_entities.CommentMention"] == [
        "message -> iki_entities.CommentMessage",
        "thread -> iki_entities.CommentThread",
        "pin -> iki_entities.Revision",
    ]
    assert coverage.classified()["iki_entities.CommentMention"] == "carried"
    # A plugin's generated tables are its types' history, which entities.ndjson carries.
    assert not any(label.startswith("acme__") for label in tracked)


def test_activity_pages_belong_to_the_local_export() -> None:
    label = "iki_audit.ActivityBatch"
    assert coverage.tracked()[label] == ["export -> iki_entities.RecordExport"]
    assert coverage.classified()[label] == "deployment"


def test_each_member_carries_the_tables_it_says() -> None:
    # Each optional member is the member file of a table classified as carried.
    carried = {**coverage.CARRIED, **coverage.UNKEYED}
    carriers = {reason.split(":")[0] for reason in carried.values()}
    for member in members.registered():
        assert member.path in carriers, member.name


def test_what_a_member_carries_without_a_key_has_none() -> None:
    # Were it keyed to a project's work, the inventory would find it, and it'd be classified.
    assert not set(coverage.UNKEYED) & set(coverage.tracked())


@pytest.mark.django_db
def test_a_project_counts_its_rows_of_each_table_not_carried_yet() -> None:
    # Every not-yet table's way to its project is a lookup the database answers: a project
    # with none of them lists none.
    from iki_server.org.models import Project, Team

    team = Team.objects.create(name="Structural biology")
    project = Project.objects.create(team=team, name="Cryo-EM of GPCRs")
    assert coverage.not_carried(project) == {}


def test_every_kind_of_revision_can_travel() -> None:
    # A bundle's revision lines take every kind a revision may have here: a record put on
    # hold, or a request sent, moves with its project like any other.
    import json
    from pathlib import Path

    import iki_spec
    from iki_server.entities.models import RevisionKind

    schema = json.loads(
        (Path(iki_spec.__file__).parent / "schemas" / "bundle" / "v2.json").read_text()
    )
    kinds = schema["$defs"]["revision"]["properties"]["kind"]["enum"]
    assert sorted(kinds) == sorted(RevisionKind.values)


def test_every_column_of_a_carried_table_is_written_or_said_why_not() -> None:
    # A bundle's reader checks each line against its schema, unknown properties refused: a
    # column the schema writes is one a bundle carries, and every other is a decision.
    assert coverage.unaccounted() == []


def test_a_column_nobody_decided_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    import dataclasses

    job = coverage.COLUMNS["iki_runs.Job"]
    left = {k: v for k, v in job.left.items() if k != "priority"}
    monkeypatch.setitem(
        coverage.COLUMNS,
        "iki_runs.Job",
        dataclasses.replace(
            job,
            named={"lease_token": "lease/token"},
            left={**left, "secrets": "the names of its secrets"},
        ),
    )
    assert coverage.unaccounted() == [
        "iki_runs.Job.lease_token: bundle/v2.json has no lease/token at "
        "/$defs/run/properties/attempts/items",
        "iki_runs.Job.secrets: say whether it's rebuilt or the deployment's",
        "iki_runs.Job.secrets: it's written, so it isn't left",
        "iki_runs.Job.priority: write it in its line, or say why it's rebuilt or the "
        "deployment's own",
    ]
