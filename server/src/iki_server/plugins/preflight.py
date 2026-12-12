"""Compare a proposed plugin to the schema that stored the live records (ADR 0181)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from psycopg.errors import QueryCanceled

from iki_server.accounts.models import User
from iki_server.core.snapshots import snapshot
from iki_server.entities import access
from iki_server.org.models import Project
from iki_server.plugins import baseline, candidate, preflight_records, preflight_rules
from iki_server.plugins.preflight_records import Table, layout, records
from iki_server.plugins.preflight_sql import Scope
from iki_server.plugins.preflight_sql_fields import (
    field_checks,
    projection_inputs,
    sampled_fields,
    sampled_findings,
)
from iki_server.plugins.preflight_sql_relations import exact_relations
from iki_server.plugins.preflight_types import Finding, Report, TypeReport
from iki_server.plugins.preflight_values import amount_findings
from iki_server.runs.models import (
    ActionRun,
    RunStatus,
    StepState,
    WorkflowRun,
    WorkflowStatus,
    WorkflowStep,
)
from iki_spec import naming
from iki_spec.model import BUILTIN_TYPES, EntityType, Extension, Field, Plugin, Rule, plugin_to_dict

# Fetch one extra indexed key to distinguish a complete small type from a partial check.
SAMPLE_LIMIT = 500
#: The most examples a warning about waiting work names.
WAITING_EXAMPLES = 10


class PreflightError(ValueError):
    """The proposed declarative schema cannot be compared with this deployment."""


class NeedsEveryProject(PermissionDenied):
    """The caller lacks read access to part of the deployment-wide snapshot."""


@contextmanager
def read_snapshot() -> Iterator[None]:
    try:
        with snapshot(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            yield
    except DatabaseError as error:
        if isinstance(error.__cause__, QueryCanceled):
            raise PreflightError(
                "The database timed out during preflight. Retry the check."
            ) from error
        raise


def preview_manifest(user: User, name: str, data: dict[str, Any]) -> Report:
    with read_snapshot():
        # Authorize against the same snapshot as the deployment-wide comparison.
        if Project.objects.exclude(pk__in=access.readable_projects(user).values("pk")).exists():
            raise NeedsEveryProject(
                "Checking a proposed plugin reads every project's records, including archived "
                "projects. Ask each project's Admin to add you as a Viewer, or sign in as someone "
                "who can read them all."
            )
        state = baseline.current()
        if state is None:
            raise PreflightError(
                "Run sync_plugins to record the deployment's current schema first."
            )
        revision, current = state
        plugin = candidate.read(name, data, installed=current)
        # A manifest has no commit: any build of it may be a new one.
        return compare(current, {**current, plugin.name: plugin}, revision, plugin)


@dataclass
class _Shape:
    tables: list[Table]
    rules: dict[str, Rule]
    # Rules that compare different records have the scope of their declaring table.
    rule_tables: dict[str, str]
    retired: dict[str, Field]
    #: The units its records' ledgers can be kept in (ADR 0315).
    amount_units: tuple[str, ...] | None

    @cached_property
    def fields(self) -> dict[str, Field]:
        return {name: f for table in self.tables for name, f in table.fields.items()}


class _Schema:
    def __init__(self, plugins: Mapping[str, Plugin]) -> None:
        self.plugins = plugins
        self.types = {
            **BUILTIN_TYPES,
            **{k: t for p in plugins.values() for k, t in p.types.items()},
        }
        self.extensions = [e for p in plugins.values() for e in p.extensions]
        self._shapes: dict[str, _Shape] = {}

    def lineage(self, name: str) -> list[EntityType]:
        try:
            return preflight_records.lineage(name, self.plugins)
        except ValueError as error:
            raise PreflightError(str(error)) from error

    def shape(self, name: str) -> _Shape:
        if name not in self._shapes:
            chain = self.lineage(name)
            rules: dict[str, Rule] = {}
            scopes: dict[str, str] = {}
            retired: dict[str, Field] = {}
            names = {t.qualified_name for t in chain}
            declarations: list[EntityType | Extension] = [
                *reversed(chain),
                *(e for e in self.extensions if e.adds_to in names),
            ]
            for item in declarations:
                for rule in item.rules.values():
                    rules[rule.key] = rule
                    # A `within: registry` rule's fields are its entries' (ADR 0115).
                    scopes[rule.key] = (
                        naming.entry_table(item.table) if rule.within == "registry" else item.table
                    )
                retired.update(
                    {n: f for n, f in item.fields.items() if f.removed and f.type == "state"}
                )
            found = preflight_records.effective(name, self.plugins)
            amount = found.amount
            self._shapes[name] = _Shape(
                layout(name, self.plugins, chain=chain),
                rules,
                scopes,
                retired,
                amount.units(found.fields) if amount is not None else None,
            )
        return self._shapes[name]

    def ref_fields(self, name: str) -> tuple[str, Mapping[str, Field]] | None:
        if name not in self.types:
            return None
        if name == naming.ENTITY:
            return self.types[name].label, {}
        tables = self.shape(name).tables
        if preflight_records.effective(name, self.plugins).identity_owner is not None:
            tables = [t for t in tables if t.entry]
        return self.types[name].label, {n: f for t in tables for n, f in t.fields.items()}


def _touched(old: Plugin | None, new: Plugin) -> set[str]:
    """Types the candidate defines differently or extends differently, including removals."""
    old_types = old.types if old else {}
    names = {n for n in old_types.keys() | new.types.keys() if old_types.get(n) != new.types.get(n)}
    before = {e.adds_to: e for e in old.extensions} if old else {}
    after = {e.adds_to: e for e in new.extensions}
    return names | {n for n in before.keys() | after.keys() if before.get(n) != after.get(n)}


def _check_type(name: str, old: _Schema, new: _Schema, recheck: set[str]) -> TypeReport:
    before, after = old.shape(name), new.shape(name)
    proposed = {**after.fields, **after.retired}
    scope = Scope([name], before.tables)
    total = scope.population()
    findings = field_checks(scope, before.fields, proposed)
    findings.extend(amount_findings(before.amount_units, after.amount_units, name))
    # Reference targets may be changing in another type in this promotion.
    old_rules = {k: v for k, v in before.rules.items() if k not in recheck}
    rules = preflight_rules.checked_cel_rules(before.fields, proposed, old_rules, after.rules)
    fields = sampled_fields(before.fields, proposed)
    if not (fields or rules):
        return TypeReport(name, total, total, False, [], findings)

    reads = fields | {n for rule in rules.values() for n in rule.reads}
    rows, capped = records(
        name, old.plugins, SAMPLE_LIMIT, fields=projection_inputs(proposed, reads)
    )
    evaluated, projected = sampled_findings(before.fields, proposed, rows, reads=reads)
    ids = preflight_rules.reference_ids(after.fields, rules, projected)
    targets = preflight_records.referenced(ids, old.plugins, new.plugins) if ids else {}
    revision_keys = {
        (str(row.values[ref]), row.values[number])
        for rule in rules.values()
        for ref, number in rule.reference_revisions
        for row in projected
        if row.values.get(ref) is not None and isinstance(row.values.get(number), int)
    }
    evaluated.extend(
        preflight_rules.row_findings(
            after.fields,
            rules,
            projected,
            referenced=targets,
            pinned=preflight_records.historical(revision_keys, targets, old.plugins),
            ref_fields=new.ref_fields,
        )
    )
    findings.extend(replace(f, sampled=capped) for f in evaluated)
    labels = [*(f"field {n}" for n in sorted(fields)), *(f"rule {k}" for k in sorted(rules))]
    return TypeReport(name, total, len(rows), capped, labels if capped else [], findings)


def waiting(plugin: str, commit: str | None) -> list[Finding]:
    """Work pinned to another commit of `plugin` than `commit` that hasn't run yet: workflow
    steps still to start, and runs awaiting their person's approval. Each runs only the code
    it was asked for, so once the plugin moves to `commit` it fails with `action_changed`
    (ADR 0079's 2026-12-11 amendment). `commit` is None when it isn't known, as for a manifest
    checked before its build: then all of it, since any new build may be a new commit."""
    found: dict[tuple[str, str, str], list[str]] = {}
    runs = ActionRun.objects.filter(
        status=RunStatus.AWAITING_APPROVAL, action__startswith=f"{plugin}."
    )
    if commit is not None:
        runs = runs.exclude(plugin_sha=commit)
    for hrid, action, sha in runs.order_by("hrid").values_list("hrid", "action", "plugin_sha"):
        found.setdefault(("run_awaiting_approval", action, sha), []).append(hrid)
    started = WorkflowRun.objects.filter(
        status=WorkflowStatus.RUNNING, cancel_requested_at__isnull=True
    ).order_by("hrid")
    pins = {
        pk: (hrid, tiers or {})
        for pk, hrid, tiers in started.values_list("pk", "hrid", "spec__tiers")
    }
    steps = WorkflowStep.objects.filter(
        workflow__in=list(pins), state__in=(StepState.WAITING, StepState.AWAITING_APPROVAL)
    ).order_by("workflow__hrid", "position")
    for workflow, step, state in steps.values_list("workflow", "step", "state"):
        hrid, tiers = pins[workflow]
        pin = tiers.get(step) or {}
        if "sha" not in pin:  # started before steps were pinned: it runs the code installed
            continue
        action, sha = str(pin.get("action", "")), str(pin["sha"])
        if not action.startswith(f"{plugin}.") or (commit is not None and sha == commit):
            continue
        kind = (
            "step_awaiting_approval" if state == StepState.AWAITING_APPROVAL else "step_not_started"
        )
        found.setdefault((kind, action, sha), []).append(f"{hrid} step {step}")
    return [
        Finding(
            kind,
            action,
            _waiting_message(kind, action, sha, len(examples)),
            False,
            len(examples),
            examples[:WAITING_EXAMPLES],
        )
        for (kind, action, sha), examples in sorted(found.items())
    ]


def _waiting_message(kind: str, action: str, sha: str, count: int) -> str:
    at = f"commit {sha[:12]}" if sha else "local code"
    if kind == "run_awaiting_approval":
        return (
            f"{_count(count, 'run')} of `{action}` awaiting approval, asked for at {at}. "
            "Approved after this plugin's commit changes, a run ends with `action_changed`, "
            "to be launched again."
        )
    if kind == "step_awaiting_approval":
        return (
            f"{_count(count, 'workflow step')} awaiting approval to run `{action}` at {at}. "
            "Approved after this plugin's commit changes, a step fails with `action_changed`, "
            "and its workflow is re-run."
        )
    return (
        f"{_count(count, 'workflow step')} still to run `{action}`, pinned at {at} when the "
        "workflow started. After this plugin's commit changes, a step fails with "
        "`action_changed` when its turn comes, and its workflow is re-run."
    )


def _count(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def compare(
    current: Mapping[str, Plugin],
    proposed: Mapping[str, Plugin],
    revision: str,
    plugin: Plugin,
    *,
    commit: str | None = None,
) -> Report:
    """Read only from the old schema. The caller supplies one read-only transaction.
    `commit` is the candidate plugin's, or None when it isn't known (see :func:`waiting`)."""
    digest = hashlib.sha256(
        json.dumps(
            plugin_to_dict(plugin), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    touched = _touched(current.get(plugin.name), plugin)
    report = Report(plugin.name, plugin.version, revision, digest, [], waiting(plugin.name, commit))
    if not touched:
        return report
    old, new = _Schema(current), _Schema(proposed)
    scopes: dict[str, tuple[_Shape, _Shape]] = {}
    checked: dict[str, TypeReport] = {}
    for name, t in sorted(old.types.items()):
        if t.abstract or name == naming.ENTITY:
            continue
        target = new.types.get(name)
        if target is None or target.abstract:
            if name in touched:
                count, examples = Scope([name], []).count_examples()
                findings = []
                if count:
                    findings.append(
                        Finding(
                            "type",
                            name,
                            "Review the migration removing this concrete type.",
                            True,
                            count,
                            examples,
                        )
                    )
                report.types.append(TypeReport(name, count, count, False, [], findings))
            continue
        before, after = old.shape(name), new.shape(name)
        scopes[name] = before, after
        recheck = preflight_rules.changed_reference_rules(
            after.fields, after.rules, old.ref_fields, new.ref_fields
        )
        lineage = (t.qualified_name for t in [*old.lineage(name), *new.lineage(name)])
        if not recheck and (
            not touched.intersection(lineage)
            or (
                before.tables == after.tables
                and before.rules == after.rules
                and before.amount_units == after.amount_units
            )
        ):
            continue
        checked[name] = _check_type(name, old, new, recheck)
        report.types.append(checked[name])
    for name, findings in exact_relations(scopes, affected=set(checked)).items():
        if name not in checked:
            # A migration in a sibling can create a conflict with an unchanged type.
            total = Scope([name], []).population()
            checked[name] = TypeReport(name, total, total, False, [], [])
            report.types.append(checked[name])
        checked[name].findings.extend(findings)
    report.types.sort(key=lambda t: t.type)
    return report
