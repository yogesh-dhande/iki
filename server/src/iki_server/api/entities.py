"""Entities of every type, through one typed API (ADR 0035).

- ``/entity-types`` lists the installed types, each with a JSON Schema of
  its values.
- ``/entities`` lists, creates, reads and changes entities. An entity is
  addressed by its ID or its HRID (``DNA-000042``).
- An entity of a type with an identity is a project's **record** of a registry
  entry (ADR 0115), with the entry's HRID: each project holding it has one. An
  HRID names the one you can read, or with ``?project=``, that project's;
  when you read several, it answers 409 (``choose_project``), listing them.
  Creating one registers its identity: ``registered`` says whether the entry is
  new, and ``reused`` that the project had a record of it already.
- Every read carries an ``ETag``, the entity's revision. A change must send
  it back as ``If-Match``. If someone else changed the entity since, the
  change is refused (412) rather than overwriting theirs. A change without
  ``If-Match`` is refused too (428).
- Entities you can't read answer 404, as if they didn't exist.
"""

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from functools import cache, cached_property
from typing import Annotated, Any, Literal
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import (
    Case,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
    prefetch_related_objects,
)
from django.db.models.functions import JSONObject
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.utils.cache import get_conditional_response
from ninja import Field, HeaderEx, P, Query, Router, Schema, Status
from pydantic import BaseModel, ValidationError, field_serializer

from iki_server.accounts.models import User
from iki_server.amounts import eligibility
from iki_server.amounts.models import DrawPurpose
from iki_server.api import common, csvs, notebook_document, preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    PageParams,
    cursor_after,
    cursor_key,
    page,
    page_by,
    page_sorted,
)
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import (
    AgentOut,
    CalendarDateOut,
    DateRuleOut,
    EventSelectorOut,
    NotebookAmendmentChain,
    NotebookSearchMatchOut,
    NotebookStepIn,
    Page,
    PersonRef,
    ProjectRef,
    RegistryRef,
    StatusWording,
    UserOut,
    agent_out,
)
from iki_server.audit import log as audit
from iki_server.entities import (
    access,
    assignments,
    checking,
    counts,
    exports,
    folders,
    holds,
    lists,
    notebook_amendments,
    notebook_search,
    notebooks,
    people,
    plugin_writers,
    registry,
    requests,
    resolve,
    schema,
    search,
    search_exports,
    services,
    standing,
    states,
    unique,
)
from iki_server.entities.history import FieldNames
from iki_server.entities.holding import (
    RoleNeeded,
    current_of,
    hold_roles,
    lift_refusal,
    lifters,
    spec_of,
)
from iki_server.entities.holding import hold as put_on_hold
from iki_server.entities.holding import lift as lift_hold
from iki_server.entities.models import (
    Entity,
    ProjectLink,
    Revision,
    RevisionKind,
    RuleBreach,
    RuleHold,
    RuleHoldOccurrence,
    RulesChecked,
)
from iki_server.entities.values import (
    Invalid,
    Shape,
    ids_in,
    redact_json_references,
    reference_ids,
    shape,
    subtypes,
    to_json,
)
from iki_server.notifications import declared
from iki_server.org import lab_roles, permissions
from iki_server.org.calendar import Evaluation
from iki_server.org.models import Project, Registry
from iki_server.org.permissions import Action
from iki_server.reviews import pins
from iki_server.runs.models import (
    EntityMaking,
    ExternalOrigin,
    MadeBy,
    ProjectCalculation,
    Recalculation,
    RunEffect,
)
from iki_server.runs.services import visible_runs
from iki_server.searches.schema import Condition, Sort, order
from iki_server.signatures import changes as sig_changes
from iki_server.signatures import entries as signed_entries
from iki_server.signatures import models as signing_models
from iki_server.signatures import services as sig_services
from iki_spec import conditions, titles, units, wasm
from iki_spec import rules as spec_rules
from iki_spec.model import (
    SIGNATURE_MEANINGS,
    AnyExport,
    CompoundExport,
    EntityType,
    PluginExport,
    ProteinExport,
    ReportExport,
    Rule,
    State,
    Track,
    Viewer,
    entered_unit_field,
    names_people,
    person_role,
)
from iki_spec.model import Field as SpecField

router = Router(tags=["entities"])

RegistryMark = Literal["identity", "derived", "fact"]


# --- Schemas -------------------------------------------------------------------------------------


class UnitOption(Schema):
    code: str = Field(description="UCUM, as the API takes it.")
    symbol: str = Field(description="As people write it.")
    scale: float | None = Field(
        None,
        description="A value in the field's unit, in this one: value * scale + offset. Null "
        "for a unit that doesn't convert by a scale and an offset, such as pH.",
    )
    offset: float | None = None


Meaning = Literal[
    "authorship",
    "review",
    "approval",
    "verification",
    "responsibility",
    "witness",
    "correction_return",
]


class WantedSignatureOut(Schema):
    """A signature setting a state needs (ADR 0126)."""

    meaning: Meaning = Field(description="What signing means (21 CFR 11.50).")
    meaning_label: str = Field(description="The meaning as people read it: Approval.")
    verb: str = Field(description="How its manifestation reads: “Approved by …”.")
    label: str = Field(description="How the plugin names it: “QA approval”.")
    statement: str = Field(description="What its signer attests to.")
    roles: list[str] = Field(
        description="The lab roles whoever gives it holds, any one: its own, or the state's "
        "`set_by`."
    )


class GuardOut(Schema):
    """A condition on setting a state field to a state (ADR 0128), in CEL."""

    name: str
    description: str | None = None
    check: str = Field(description="True when the change may be made.")
    when: str | None = Field(None, description="It applies only while this is true.")
    message: str = Field(description="What whoever's refused is told; `{{ }}` holds CEL.")
    standing: bool = Field(
        False,
        description="It holds for as long as a record's in the state, not only as it's set "
        "(ADR 0320): when a record referring to it changes so it doesn't, the record is "
        "flagged (`lapses`).",
    )
    added_by: str | None = Field(
        None,
        description="The plugin whose extension of the type added it (ADR 0320); null for "
        "the type's own.",
    )


class HoldRuleOut(Schema):
    reviewed_by: list[str] = Field(
        description="The lab roles (ADR 0116) whose holders review a record it holds."
    )


class OverlapOut(Schema):
    from_: str = Field(alias="from", description="The field its range starts at.")
    to: str = Field(description="The field its range ends at.")
    per: list[str] = Field(description="Ranges only clash with the same values of these.")
    unless_same: list[str] = Field(
        description="Ranges don't clash with the same values of these (ADR 0327): two pulls "
        "of one tube from the same storage may overlap."
    )


class WhileOut(Schema):
    field: str = Field(description="The state, enum or bool field it counts records by.")
    states: list[str] = Field(
        description="The values of `field` that count: states, an enum's values, or `true` "
        "or `false`."
    )


class RuleOut(Schema):
    """A rule its records keep at every save (ADR 0127): a CEL `check`, or one the
    database holds (`unique` together, ranges that don't overlap). A unique field is a
    one-field `unique` rule named for it (ADR 0082)."""

    name: str = Field(description="Its name; an extension's is `plugin:name`.")
    plugin: str
    label: str
    description: str | None = None
    kind: Literal["check", "unique", "no_overlap"]
    check: str | None = Field(None, description="CEL over `record`, `now` and `today`.")
    when: str | None = Field(None, description="It applies only while this is true.")
    message: str = Field(description="What a save that breaks it is told; `{{ }}` holds CEL.")
    fields: list[str] = Field(description="The fields its message points at.")
    reads: list[str] = Field(
        description="The fields it reads: an edit is checked against it only if it changes "
        "one of them."
    )
    needs_a_value: bool = Field(
        False,
        description="A record with every field it reads empty breaks it, such as a rule that "
        "one of two fields names the work: a save gives at least one of them a value, so a "
        "form marks none of them optional.",
    )
    review_required: HoldRuleOut | None = Field(
        None,
        description="A save that breaks this rule can stand with a `hold_reason`. The "
        "listed roles can review it before the record enters a locking state.",
    )
    unique: list[str] = Field(
        default_factory=list,
        description="No two of a project's records share these together, or with `within` "
        "`registry`, no two entries in a registry.",
    )
    within: Literal["project", "registry"] | None = Field(
        None,
        description="For `unique`: where no two share the values, a project's records or a "
        "registry's entries.",
    )
    key_field: str | None = Field(
        None,
        description="The field whose `unique: true` this rule is: a key, which lookups and "
        "a run's `match_on` use (ADR 0082).",
    )
    no_overlap: OverlapOut | None = None
    while_: WhileOut | None = Field(
        None,
        alias="while",
        description="For `unique` and `no_overlap`: only records whose `field` is in one of "
        "these `states` count.",
    )


class StateOut(Schema):
    """One of a state field's states (ADR 0125)."""

    name: str
    label: str
    description: str | None = None
    set_by: list[str] = Field(
        description="The lab roles (ADR 0116) whose holders may set the field to it, from any "
        "other state: any one, in the record's project. Empty for an initial state no one "
        "sets."
    )
    locks: bool = Field(
        description="Locks the record against value edits, archiving, restoring and moving. "
        "An unsigned lock may declare a reasoned correction through `on_edit`."
    )
    on_edit: str | None = Field(
        None,
        description="The state this field returns to on a value edit under an unsigned lock. The "
        "correction needs a reason and permission to enter this state (ADR 0179).",
    )
    blocks_amount: bool = Field(
        description="This state prevents draws, transfers and splits from the record's amount.",
    )
    reason: Literal["required", "optional"] | None = Field(
        description="Whether setting it asks why: required, optional, or not at all (null)."
    )
    signatures: list[WantedSignatureOut] = Field(
        description="The electronic signatures setting it needs (ADR 0126): it's set by the "
        "last of them, once they're all given on the same revision, never directly. Empty for "
        "a state set directly."
    )
    guards: list[GuardOut] = Field(
        default_factory=list,
        description="Conditions on setting the field to it, besides `set_by` (ADR 0128): each "
        "must be true. `can.states` says, for a record, whether one refuses you.",
    )


class FlowTransitionOut(Schema):
    from_: str = Field(alias="from", description="The possible preceding state.")
    to: str = Field(description="The state being set. Its roles, guards and signatures apply.")
    conditional: bool = Field(
        description="Whether a guard remains undecided from the field, origin and destination "
        "alone. A record's can.states supplies its current permissions, holds and guard decisions."
    )


class FlowFieldOut(Schema):
    name: str
    label: str
    initial: str
    states: list[StateOut]
    transitions: list[FlowTransitionOut] = Field(
        description="Possible explicit moves. A state's on_edit separately identifies "
        "where a reasoned value correction returns the record."
    )


class ComposedVersionOut(Schema):
    version: int
    project: UUID | None = Field(description="The project it's composed for; null: the deployment.")
    by: str = Field(description="Who saved it.")
    at: datetime
    reason: str


class ReviewFlowOut(Schema):
    procedure: str = Field(description="The review procedure, as `plugin.name@version`.")
    procedure_label: str
    flow: str = Field(description="The procedure's flow, such as `regulated_qc`.")
    label: str
    summary: str = Field(description="What the flow asks of people, in a sentence or two.")
    starter: str | None = Field(description="The installed starter that offers it, if one does.")
    suggested: bool = Field(description="Its starter's plugin suggests it.")
    chosen: bool = Field(description="The project's current choice for the type.")
    default: bool = Field(description="The deployment's default for the type.")
    pinned: bool = Field(description="The pin asked for with `procedure` and `flow`.")
    version: int = Field(description="The procedure's version number.")
    composed: ComposedVersionOut | None = Field(
        description="For a version an admin composed in the app (ADR 0370): who saved it, "
        "when and why. Null for a plugin's."
    )
    field: FlowFieldOut | None = Field(
        description="The review field as a record pinned to it has it: its states, who sets "
        "each, what they sign and who must be someone else, as the server enforces them. "
        "Null for a type that only opens work for others."
    )


class TypeReviewOut(Schema):
    field: str | None = Field(
        description="The state field its procedure drives; null for a type that only opens "
        "work for others."
    )
    follows: str | None = Field(
        description="The reference whose record's procedure it follows, if it's pinned by one."
    )
    on_send: bool = Field(
        description="Its procedure is chosen by the project it's sent to, such as a request's "
        "by the service, and pinned as it's sent, not when it's made (ADR 0305)."
    )
    flows: list[ReviewFlowOut] = Field(
        description="Each flow a record could be pinned to: offered by an installed starter, "
        "the project's choice, the deployment's default, or the pin asked for."
    )


class TypeFlowOut(Schema):
    type: str = Field(description="Qualified entity type name.")
    label: str
    fields: list[FlowFieldOut] = Field(
        description="The live state fields, including inherited ones, but not a reviewed "
        "type's review field: that's each of `review.flows`."
    )
    review: TypeReviewOut | None = Field(
        description="For a reviewed type (ADR 0306): the flows its records can follow."
    )


class RowRoleOut(Schema):
    name: str = Field(description="The role: a value of the row's `by` field.")
    label: str
    min: int | None = Field(description="The fewest rows with this role, or null for none.")
    max: int | None = Field(description="The most rows with this role, or null for any.")
    to: dict[str, list[str]] = Field(
        description="For each of the row's references, by name: the types a row with this "
        "role may refer to, each with its subtypes."
    )


class RowOut(Schema):
    fields: list["FieldOut"] = Field(description="Each row's fields, in order.")
    identity: list[str] = Field(
        description="For a list in its type's identity (ADR 0138): the row fields that tell "
        "two rows apart. Empty: all of them."
    )
    by: str | None = Field(
        description="The row field, an enum or a string, that holds each row's role."
    )
    closed: bool = Field(
        description="Whether each row's role must be one of `roles`: a subtype's, which "
        "refines its parent's rows (ADR 0164), or one held by a string field. Otherwise a "
        "role `roles` doesn't name takes any count."
    )
    roles: list[RowRoleOut] = Field(description="What each role's rows take, in order.")


# The catalog and action specs construct these as dictionaries. Validate directly
# from those dictionaries instead of resolving each field through Django's adapter.
class FieldOut(BaseModel):
    name: str
    label: str
    description: str | None
    type: str
    format: str | None = Field(
        None,
        description="A string's format, such as `dna_sequence`: a sequence's takes `motif` "
        "in a search (ADR 0175).",
    )
    plugin: str = Field(description="The plugin that defines the field.")
    group: str | None = Field(
        None,
        description="The field group it comes from (ADR 0313), such as `iki/qc.TestResult`, "
        "whose fields every type including it has under the same names. Null for the type's "
        "own field.",
    )
    group_label: str | None = Field(
        None, description="What people call that group, such as Test result."
    )
    made_by: str | None = Field(
        None,
        description=(
            "The capability Iki made it for (ADR 0314): `review`, `service.result`, "
            "`service.work_item` or `draws.received`. Null for a field the type or a group "
            "declares."
        ),
    )
    required: bool
    immutable: bool = Field(description="Can be set once, and can't change after.")
    computed: bool = Field(
        description="Set by Iki, never by a person: by actions' runs, or worked out from "
        "the record's own values at every save, by `cel` (ADR 0297)."
    )
    cel: str | None = Field(
        None,
        description="A computed field's CEL expression, which Iki works its value out by at "
        "every save, over `record` (ADR 0297). Null for a field people or runs set.",
    )
    cel_reads: list[str] = Field(
        default_factory=list,
        description="The record's fields `cel` reads: changing one changes this field.",
    )
    reason_on_clear: bool | None = Field(
        None, description="True when clearing this Boolean requires a reason."
    )
    unique: bool = Field(
        description="No two entities in a project have the same value, such as a LIMS record's ID."
    )
    searchable: bool | None = Field(
        None,
        description="Text: true when a search finds its words with `matches`, which reads "
        f"its first {conditions.WORDS_SEARCHED:,} characters (ADR 0233); false for machine "
        "text, such as a Molfile, which a search reads with `contains` only. Null for other "
        "kinds of field.",
    )
    detached: bool = Field(
        description="Its plugin is detached (ADR 0091): it keeps its value, which can't change.",
    )
    link: str | None = Field(
        description="Where a value leads in another system: an https URL with `{value}` in it, "
        "for the value, URL-encoded."
    )
    unit: str | None = Field(description="Quantities: the UCUM unit values are in.")
    unit_symbol: str | None = Field(description="The unit as people write it, such as Å for Ao.")
    display_unit: str | None
    display_unit_symbol: str | None
    display_scale: float | None = Field(
        description="With a display unit: shown as value * display_scale + display_offset."
    )
    display_offset: float | None
    input_units: list[UnitOption] = Field(
        description="Quantities: common units values can be given in. Any convertible UCUM "
        "unit works, unless the field has `entered_unit_field`: then these are the units it "
        "takes (ADR 0316)."
    )
    entered_unit_field: str | None = Field(
        None,
        description="Quantities entered in one of their own units (ADR 0316): the field Iki "
        "adds beside it, such as `concentration_unit`, which keeps the unit each value was "
        "entered in, to show it in. The value itself is in `unit`. Null for a quantity "
        "that keeps only `unit`.",
    )
    value_labels: dict[str, str] = Field(
        default_factory=dict,
        description="Enums, and lists of them: how people read each of `values`, in order, "
        "such as Out of specification for `oos`, Does not conform for `does_not_conform`, or "
        "µL for the unit `uL`. Show these, never the values themselves. Empty otherwise.",
    )
    to: list[str] = Field(
        description="References: the types they may refer to, any one of them or one of its "
        "subtypes (ADR 0136); `iki/core.Entity` for any entity. For a list, its items'. Empty "
        "otherwise."
    )
    values: list[str] = Field(
        description="Enums and lists of them: the allowed values (for a list, its items'). "
        "Procedure-driven states: the names this type requires of its procedure."
    )
    items: str | None = Field(description="Lists: the type of each item.")
    role: str | None = Field(
        description="For a field naming people (`person`, or a list of them): the lab role "
        "whoever it names must hold in the record's project (ADR 0116), or null for anyone "
        "who can read it.",
    )
    role_label: str | None = Field(description="What people call that role.")
    assignment: bool = Field(
        description="Whoever it names is assigned the record (ADR 0122): it's on their My work "
        "while the record's state field `assignment_field` is in one of `assignment_states`, "
        "and they're told.",
    )
    assignment_field: str | None = Field(
        description="The state field (ADR 0125) whose states say when it's their work. Null: "
        "it's their work in every state."
    )
    assignment_states: list[str] = Field(
        description="The states of `assignment_field` in which it's their work."
    )
    initial: str | None = Field(
        description="State fields (ADR 0125): the state new records start in. Null otherwise."
    )
    states: list[StateOut] = Field(
        description="State fields (ADR 0125): its states, in order. It's set on its own, with "
        "POST /entities/{ref}/states/{field}. A correction can also return it to the "
        "current state's `on_edit` destination. For a procedure-driven state field, read "
        "the states and their wording at GET /entity-types/{name}/flow.",
    )
    registry: RegistryMark | None = Field(
        None,
        description="Its registry entry's (ADR 0115), every holding project's: part of its "
        "identity, derived from it, or a fact its registrars curate. A fact is set while it's "
        "empty; after that only a registrar changes it. Null: each project's own.",
    )
    row: RowOut | None = Field(
        None,
        description="A list of rows (`items` is `row`, ADR 0137): each row's fields, and what "
        "each role takes. Its value is a list of objects, one per row. Null otherwise.",
    )


RowOut.model_rebuild()


class TrackOut(Schema):
    field: str = Field(description="The json field holding one number per residue, or null.")
    label: str = Field(description="What the track is called.")
    min: float | None = Field(
        description="The least value its field's schema allows, which the track's scale starts "
        "from, or null to fit the values."
    )
    max: float | None = Field(
        description="The greatest value its field's schema allows, or null to fit the values."
    )


class OverlayOut(Schema):
    field: str = Field(description="The json field holding regions along the sequence.")
    label: str = Field(description="What the overlay is called.")
    source: str | None = Field(description="The field naming the source of the regions, if any.")


class SequenceViewerOut(Schema):
    viewer: Literal["sequence"] = Field(
        description="`sequence`: the sequence, with its features and tracks along it."
    )
    label: str = Field(description="What its tab is called.")
    sequence: str = Field(description="The field holding the sequence.")
    alphabet: Literal["dna", "rna", "protein"] = Field(
        description="What it's a sequence of: DNA's bases, RNA's (U, not T) or amino acids."
    )
    strands: str | None = Field(
        description="For DNA or RNA: the enum field saying whether a record is double- or "
        "single-stranded (`double` or `single`), as its sequence field's `strands` names it, "
        "so its length is counted in bp or nt; null when it has none."
    )
    topology: str | None = Field(
        description="The enum field saying whether a record's sequence is circular "
        "(`circular`), as its sequence field's `topology` names it, so a search for bases "
        "reads across a circle's origin and not across a line's ends; null when it has none."
    )
    features: str | None = Field(
        description="A json field of regions along it (type, start, end, name, strand), or null."
    )
    tracks: list[TrackOut] = Field(description="Values along its residues, each a track.")
    overlays: list[OverlayOut] = Field(
        default_factory=list, description="Read-only overlays along the same sequence."
    )


class StructureViewerOut(Schema):
    viewer: Literal["structure"] = Field(description="`structure`: a 3D structure, in Mol*.")
    label: str = Field(description="What its tab is called.")
    structure: str = Field(
        description="The file field holding coordinates in a format that declares "
        "the structure-mmcif or structure-pdb viewer."
    )


class AlignmentViewerOut(Schema):
    viewer: Literal["alignment"] = Field(description="`alignment`: aligned sequences, a row each.")
    label: str = Field(description="What its tab is called.")
    alignment: str = Field(description="The file field holding the alignment, as FASTA.")
    rows: str | None = Field(
        description="A list field of references to the sequences in Iki it aligns, or null. A "
        "row whose FASTA header is one's HRID links to it; others, such as reads, are named by "
        "their headers."
    )
    reference: str | None = Field(
        description="A reference field naming the sequence the others were aligned to, which "
        "is shown first, or null."
    )


class GelViewerOut(Schema):
    viewer: Literal["gel"] = Field(description="`gel`: recorded fragment sizes on a virtual gel.")
    label: str = Field(description="What its tab is called.")
    fragments: str = Field(description="The field holding fragment rows, with part and length.")


ViewerOut = Annotated[
    SequenceViewerOut | StructureViewerOut | AlignmentViewerOut | GelViewerOut,
    Field(discriminator="viewer"),
]


#: A format a type exports: one of Iki's (genbank, fasta, protein-fasta, sdf, molfile,
#: signed-report-html, signed-report-json), or a plugin's writer's, by its qualified ID.
ExportFormat = Annotated[
    str,
    Field(
        min_length=1,
        max_length=200,
        pattern=r"^[a-z0-9][a-z0-9._/-]*$",
        examples=["genbank", "acme/liquid_handling.tecan_worklist"],
    ),
]


class FileFormatOut(Schema):
    format: str = Field(
        description="What `/entities/{ref}/export` takes: one of Iki's formats, such as "
        "`genbank`, or a plugin's writer's qualified ID (ADR 0230)."
    )
    label: str = Field(description="Its name, such as GenBank.")
    extension: str = Field(description="Its file name's, such as gb.")
    media_type: str = Field(description="Its media type, such as chemical/seq-na-genbank.")
    description: str = Field(description="What of a record it holds.")
    many: Literal["file", "one", "zip"] = Field(
        description="`file`: many records make one file of it, from `POST /entity-exports` "
        "(ADR 0229); `one`: it holds one record; `zip`: one record each, so many records "
        "make a ZIP of them."
    )
    plugin: str | None = Field(
        description="The plugin whose writer writes it, in the export sandbox (ADR 0230); "
        "null for Iki's own."
    )


class FileExportOut(Schema):
    export: Literal["sequence"] = Field(
        description="What it writes. `sequence`: a DNA or RNA sequence, with its features."
    )
    formats: list[FileFormatOut] = Field(description="The files it's written as.")
    sequence: str = Field(
        description="The field it's written from: a string field with a DNA or RNA format, "
        "or a reference to a record of a type that exports a sequence."
    )
    features: str | None = Field(
        description="A json field of features (type, start, end, name, strand) it adds "
        "along the sequence, or null. A record page draws them as a map."
    )


class ProteinExportOut(Schema):
    export: Literal["protein"] = Field(
        description="What it writes. `protein`: a protein's residues, as FASTA (ADR 0229)."
    )
    formats: list[FileFormatOut] = Field(description="The files it's written as.")
    sequence: str = Field(description="The protein sequence field it's written from.")


class CompoundExportOut(Schema):
    export: Literal["compound"] = Field(
        description="What it writes. `compound`: a compound's structure, as a Molfile, and "
        "as an SDF with its fields as data (ADR 0229)."
    )
    formats: list[FileFormatOut] = Field(description="The files it's written as.")
    structure: str = Field(description="The text field holding its Molfile.")
    data: list[str] = Field(
        description="The fields an SDF can carry as data, in order, which it carries unless "
        "`fields` names fewer: those of a kind SD holds as text (not files, people or JSON)."
    )


class PluginExportOut(Schema):
    export: Literal["plugin"] = Field(
        description="What it writes. `plugin`: a plugin's format, by its writer (ADR 0230)."
    )
    writer: str = Field(description="The writer, by its qualified ID.")
    formats: list[FileFormatOut] = Field(
        description="The file it's written as; none when this deployment can't write it."
    )
    fields: dict[str, str] = Field(description="The field each of the writer's roles reads.")


class SignedReportExportOut(Schema):
    export: Literal["signed_report"]
    formats: list[FileFormatOut] = Field(description="The files it's written as.")
    report: str = Field(description="The JSON field holding the report.")
    review: str = Field(description="The state field whose signed transitions issue the report.")
    issued: list[str] = Field(description="States in which a signed report has been issued.")


class TypeNotificationOut(EventSelectorOut):
    """A notification a type declares (ADR 0129), as its page previews it, with the events
    it's sent on as its manifest says them (ADR 0312)."""

    name: str
    kind: str = Field(
        description="Its kind, which people's notification settings choose by: "
        "plugin.Type.name, of the type that declares it."
    )
    label: str
    description: str | None
    declared_by: str = Field(description="The type it is declared on: this one or a parent.")
    extension_plugin: str | None = Field(
        None, description="The plugin adding it through a type extension (ADR 0387)."
    )
    when: str = Field(description="When it's sent, in words: its selector's events.")
    only_some: bool = Field(description="Whether only records its conditions find send it.")
    tells: list[str] = Field(description="Whom it tells, in words.")
    email: bool = Field(description="Whether it's emailed unless someone chooses otherwise.")
    required: bool = Field(description="Whether recipients always see it in Iki when it sends.")


class RequestTypeOut(Schema):
    """What makes a type's records requests between projects (ADR 0132)."""

    service_fields: list[str] = Field(
        description="The fields the service it's sent to changes, and the state fields it "
        "sets, with the lab roles its people hold in its project. The rest are the asking "
        "project's."
    )
    sends: list[str] = Field(
        description="Its references whose records go to the service with it, such as its "
        "samples: what the service can read of the asking project."
    )
    receives: str | None = Field(
        None,
        description="The reference whose records the service receives against what was "
        "sent, such as its tubes (ADR 0180).",
    )
    materials: list[str] = Field(
        default_factory=list,
        description="Its references to the physical material it sends: each sample they "
        "name, or a box or rack they name holds, is a line of its own once it's sent (ADR "
        "0335).",
    )
    received_by: list[str] = Field(
        default_factory=list,
        description="The lab roles in the service that receive it: any of its Editors, if none.",
    )


class ResultTypeOut(Schema):
    """What makes a type's records a request's results (ADR 0132)."""

    of: str = Field(description="Its reference to the request it's a result of.")
    released_field: str = Field(description="The service's state field that releases it.")
    released_states: list[str] = Field(
        description="The states that send it back to the asking project, where it stays."
    )


class TypeAmountOut(Schema):
    unit: str | None = Field(
        description="The UCUM unit it's kept in, such as uL, mg or {vial}: a count is always "
        "whole. None when each record keeps its own, in `unit_field` (ADR 0315)."
    )
    unit_field: str | None = Field(
        None, description="The enum field holding each record's unit, if not the type's one."
    )
    label: str = Field(description="What it's called, such as Volume.")
    description: str | None
    display_unit: str | None = Field(description="The unit it's shown in, if not `unit`.")
    concentration: str | None = Field(
        description="The quantity field giving how much of it each volume holds: an amount "
        "can then be drawn as a mass of a volume, or a volume of a mass."
    )
    aliquots: str | None = Field(
        description="The type its aliquots are: its own, or another such as an Aliquot."
    )
    aliquots_of: str | None = Field(
        description="For aliquots of another type, its reference naming the record each was "
        "split from."
    )
    material: str | None = Field(
        description="The reference field that identifies the material, or id if the record itself "
        "is the material. Transfers and aliquots retain that material identity."
    )
    follows: list[str] = Field(
        default_factory=list,
        description="The references, such as a tube's lot and sample, whose holds and draw "
        "guards apply to its draws (ADR 0180): the first set is each draw's source.",
    )


class TypeGridOut(Schema):
    rows: int | str = Field(description="A number, or the field each record's rows are in.")
    columns: int | str = Field(description="A number, or the field each record's are in.")
    labels: Literal["letter_number", "number"] = Field(
        description="`letter_number`: A1 to H12; `number`: 1 to 81, in its order."
    )
    order: Literal["by_row", "by_column"] = Field(
        description="The order positions are numbered and filled in."
    )


class TypeStorageOut(Schema):
    """Where its records are kept, and what they hold (ADR 0180)."""

    holds: list[str] = Field(description="The types it holds: none, if it holds nothing.")
    grid: TypeGridOut | None = Field(description="Its positions, if it has them.")
    barcode: str | None = Field(description="The field a scanner reads: its HRID, if none.")
    label: str | None = Field(description="The line its label shows, as a template.")
    confirm: list[Literal["draw", "move"]] = Field(
        description="What needs its barcode scanned first, so it's the right one."
    )


class EntityTypeOut(Schema):
    schema_version: int = Field(description="The installed type's schema version.")
    name: str = Field(description="Qualified: plugin.Type.")
    plugin: str
    label: str
    label_plural: str
    description: str | None
    extends: str | None
    abstract: bool = Field(description="Abstract types have no entities of their own.")
    sample: bool = Field(
        description="Its records are samples (ADR 0177): a project's files are found by them."
    )
    lab_list: bool = Field(
        False,
        description="Its entities are a lab list's options (ADR 0270): a reference to it is a "
        "dropdown of /lists/{type}/options, which its curators keep, and nobody creates one "
        "as a record.",
    )
    detached: bool = Field(
        description="Its plugin is detached (ADR 0091): its entities can be read, not changed, "
        "and no new ones can be made."
    )
    ancestors: list[str] = Field(
        description="The types it extends, nearest first, ending with `iki/core.Entity`: its "
        "records are each of theirs too (ADR 0282). A type is another when the other is it or "
        "among its ancestors."
    )
    subtypes: list[str] = Field(description="The types that extend it, at any depth.")
    roles: dict[str, Any] = Field(
        default_factory=dict,
        description="The field playing each role it has (ADR 0284), its own or a parent's, "
        "as a run's input gives them: `material` (what its amount is of: `id` or a field), "
        "`residues` (`field` and `alphabet`: dna, rna, protein or helm), `formula`, and a "
        "cell of its rows (`field` and `cell`, ADR 0325): `atom_loss`, the atoms each copy of "
        "a complex's part loses as it's joined, and `polydisperse`, a part's grade standing "
        "for a distribution of chain lengths. Read a sequence's residues or a molecule's "
        "formula by these, whatever its type calls the field.",
    )
    hrid_prefix: str | None = Field(
        description="The prefix of its entities' HRIDs, such as PRT. None for an abstract type, "
        "and for a lab list, whose options are named by their code and numbered in the one "
        "sequence every list's options share (ADR 0295)."
    )
    annotations: dict[str, str] = Field(
        default_factory=dict,
        description="Its lab's own metadata about the type, by name, such as its owner or "
        "validation status (ADR 0293): shown, never acted on.",
    )
    identity: list[str] = Field(
        description="The fields that tell two entities apart. With one, its entities are "
        "projects' records of registry entries (ADR 0115): one entry per identity in a "
        "registry, one record of it per project."
    )
    fields: list[FieldOut]
    values_schema: dict[str, Any] = Field(
        description="JSON Schema (2020-12) for values. required applies to creates. On a partial "
        "edit validate only the fields sent. Quantities are read as canonical numbers."
    )
    viewers: list[ViewerOut] = Field(
        description="Iki's own viewers on its entities' pages, each a tab: its own, or its "
        "nearest parent's."
    )
    exports: list[
        Annotated[
            FileExportOut
            | ProteinExportOut
            | CompoundExportOut
            | SignedReportExportOut
            | PluginExportOut,
            Field(discriminator="export"),
        ]
    ] = Field(
        default_factory=list,
        description="The files Iki writes of its records (ADR 0171), from "
        "`/entities/{ref}/export`: its own, or its nearest parent's.",
    )
    due: str | None = Field(
        None,
        description="The date or datetime field saying when its records are due (ADR 0122), "
        "which My work sorts by.",
    )
    rules: list[RuleOut] = Field(
        default_factory=list,
        description="The rules its records keep at every save (ADR 0127): its own, its "
        "parents' and those extensions add.",
    )
    rule_variables: dict[str, Any] | None = Field(
        None,
        description="What its rules' `check` reads, as the schemas iki-wasm evaluates them "
        "against: so a form checks them as you type, as the server will.",
    )
    notifications: list[TypeNotificationOut] = Field(
        description="Whom its records tell, and when (ADR 0129): its own notifications and "
        "its parents'.",
    )
    request: RequestTypeOut | None = Field(
        None,
        description="Its records are requests one project sends to another's service (ADR "
        "0132): which fields the service writes, and which send records with it.",
    )
    result: ResultTypeOut | None = Field(
        None,
        description="Its records are a request's results (ADR 0132), which the service owns "
        "and releases back to the asking project.",
    )
    amount: TypeAmountOut | None = Field(
        None,
        description="How much of each of its records there is (ADR 0139), if it keeps that: "
        "drawn, transferred, split into aliquots and adjusted through "
        "`/entities/{ref}/amount`, never below zero.",
    )
    storage: TypeStorageOut | None = Field(
        None,
        description="Its records are kept somewhere, or hold others (ADR 0180): freezers, "
        "racks, boxes and tubes.",
    )


class StateCan(Schema):
    """A state a record's state field could be set to (ADR 0125), and whether you may."""

    name: str
    label: str
    locks: bool
    reason: Literal["required", "optional"] | None = Field(
        description="Whether it asks why: required, optional, or not at all (null)."
    )
    allowed: bool = Field(description="You may set it now.")
    why_not: str | None = Field(description="Why you may not, when you may not.")
    guard: str | None = Field(
        None, description="The guard refusing it (ADR 0128), when one is why you may not."
    )
    signed: bool = Field(
        description="It's set by signing for it (ADR 0126), never directly: see `can.sign`."
    )


class GivenSignatureOut(Schema):
    """A signature given for setting a state, on the record's current revision."""

    id: UUID
    signer: PersonRef
    signed_at: datetime
    manifestation: str = Field(
        description="As people read it: who, when (UTC), and what it means (21 CFR 11.50)."
    )


class SignatureCan(Schema):
    """One of the signatures setting a record's state needs (ADR 0126): given, or whether
    you may give it."""

    index: int = Field(description="Which, from 0: send it to sign.")
    meaning: Meaning
    meaning_label: str
    label: str
    statement: str = Field(description="What you attest to by giving it.")
    roles: list[str]
    role_labels: list[str]
    given: GivenSignatureOut | None = Field(description="The signature that counts for it.")
    allowed: bool = Field(description="You may give it now.")
    why_not: str | None = Field(description="Why you may not, when you may not.")
    lapsed: str | None = Field(
        description="A signature given for it that no longer counts, and why: its signer no "
        "longer holds the role."
    )


class EvidenceEntityOut(Schema):
    """A record a signature is given on (ADR 0333), at the revision it covers."""

    id: UUID
    hrid: str
    title: str = Field(description="What it's called: its type's display title, or its HRID.")
    type: str
    type_label: str
    revision: int = Field(description="The revision each signature names.")
    entry_revision: int | None = Field(
        None,
        description="The registry entry revision pinned with a captured result.",
    )
    final: bool | None = Field(
        description="Whether its review is in a final state (ADR 0301); null for a type "
        "without a review."
    )


class EvidenceOut(Schema):
    """Records a state is set on (ADR 0333), such as the certificate of analysis a lot is
    released on: each signature names each of them you can open, at its revision, with the
    SHA-256 of its content then, and counts the others."""

    name: str
    label: str
    description: str | None = None
    entities: list[EvidenceEntityOut] = Field(description="Those you can open, oldest first.")
    unseen: int = Field(description="How many more it found, in projects you can't open.")


class SignCan(Schema):
    """Setting one of the record's state fields to a state that needs signatures (ADR
    0123): each of them, given or not. Give one with POST /entities/{ref}/signatures, in
    the web app."""

    field: str = Field(description="The state field.")
    field_label: str
    to: str = Field(description="The state it sets.")
    to_label: str
    reason: Literal["required", "optional"] | None = Field(
        description="Whether each signer says why: required, optional, or not at all (null)."
    )
    allowed: bool = Field(description="You may give one of its signatures now.")
    why_not: str | None = Field(description="Why you may not, when you may not.")
    reversal: bool = Field(
        description="It reverses a signed decision, returning the record to an unsigned "
        "state (ADR 0126): each of its signatures reverses one the decision was signed with."
    )
    signatures: list[SignatureCan]
    evidence: list[EvidenceOut] = Field(
        description="The records it's set on (ADR 0333), which each signature names."
    )


class HoldRoleOut(Schema):
    name: str = Field(description="The lab role, qualified, such as iki/lab_roles.qa.")
    label: str


class HoldCan(Schema):
    """Whether you may put a record on hold, or lift its hold (ADR 0321)."""

    set: bool = Field(description="You may put it on hold now.")
    set_as: list[HoldRoleOut] = Field(
        description="The lab roles you may hold it as: send one as `role` when there are "
        "several. Empty when you may not."
    )
    set_why_not: str | None = Field(description="Why you may not put it on hold.")
    lift: bool = Field(description="You may lift its hold now.")
    lift_why_not: str | None = Field(description="Why you may not lift its hold.")


class ChangeReasons(BaseModel):
    edit_reason_required: bool | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="A value edit needs a reason after an unlock or to lapse a pending signature.",
    )
    correction_reason_required: bool | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="Changing or clearing a saved non-empty value needs a reason.",
    )
    archive_reason_required: bool | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="Archiving or restoring the record needs a reason.",
    )


class EntityCan(ChangeReasons):
    edit: bool = Field(
        description="Change it, archive or restore it: false for everyone when its plugin is "
        "detached, or while a state locks it."
    )
    correct: bool = Field(
        False,
        description="You may attempt a reasoned correction. Each locking field declares an "
        "`on_edit` destination you have permission to enter, and the first return's guards "
        "allow it. Later guards see each preceding return in the same save (ADR 0179).",
    )
    edit_amount: bool = Field(
        description="Change its amount, including while a state locks the record's values."
    )
    draw: bool = Field(
        False,
        description="Draw from its amount: Editor in its project, or in the project whose "
        "storage keeps it (ADR 0180). Transfers, splits and adjustments need `edit_amount`.",
    )
    draw_purposes: list[DrawPurpose] = Field(
        default_factory=list,
        description="The purposes you may draw for. State holds and draw guards still apply.",
    )
    states: dict[str, list[StateCan]] = Field(
        description="For each of its state fields (ADR 0125), the states it could be set to: "
        "every one but the one it's in, each with whether you may set it and why not. Empty "
        "for a type without state fields.",
    )
    sign: list[SignCan] = Field(
        description="The states its state fields may be set to now that need electronic "
        "signatures (ADR 0126), each with its signatures, given or not.",
    )
    take_reason_required: list[str] = Field(
        default_factory=list, description="Fields in take that need the person's reason."
    )
    take: list[str] = Field(
        default_factory=list,
        description="The assignment fields you may take it in (ADR 0122), with `POST "
        "/entities/{ref}/take`: each names nobody who can be named now, and you can be.",
    )
    hold: HoldCan | None = Field(
        None,
        description="For a type that can be held (ADR 0321): whether you may put it on hold "
        "with `POST /entities/{ref}/hold`, as which roles, and lift its hold with `.../hold/"
        "lift`. Null for a type that isn't held.",
    )


class PersonOut(Schema):
    """Someone a record's values name (ADR 0122)."""

    id: UUID = Field(description="Theirs for good: what a value names them by.")
    name: str
    email: str | None = Field(
        description="Their email address, when you could see it on the record's project's "
        "Members page: when you're both in it. Otherwise null."
    )
    active: bool = Field(description="False once they're deactivated.")


class ReassignOut(Schema):
    """Someone an assignment field names who can't be named there now (ADR 0122)."""

    field: str
    person: UUID
    why: str = Field(description="Why: deactivated, no longer in the project, or the role.")


class RelabelledOut(Schema):
    """A lab list's option relabelled since the record naming it was signed or locked
    (ADR 0322). The signature binds the option itself, by its ID, so it still verifies."""

    was: str = Field(description="Its label when the record was first signed for or locked.")
    since: datetime = Field(description="When it was signed for or locked.")
    by: Literal["signed", "locked"] = Field(
        description="signed: a signature was first. locked: an unsigned step locked it."
    )


class RefOut(Schema):
    hrid: str
    title: str = Field(description="What it's called: its type's display title, or its HRID.")
    type: str
    archived: bool
    code: str | None = Field(
        None,
        description="For a lab list's option (ADR 0270): its code, its identity in the list, "
        "which never changes when it's relabelled.",
    )
    superseded: bool | None = Field(
        None,
        description="For a lab list's option: whether it was superseded by another, which "
        "dropdowns offer instead. Other references haven't got it.",
    )
    relabelled: RelabelledOut | None = Field(
        None,
        description="For a lab list's option, on reading a record that stands signed or "
        "locked, or one of its revisions that did: its label then, when it's been relabelled "
        "since. Its title is what it's called now.",
    )
    purged: bool = Field(
        description="Its plugin's data was purged (ADR 0092): only its HRID and type are left."
    )
    formerly: list[str] = Field(
        default_factory=list,
        description="The HRIDs it had where it was imported from, when it got a new one here "
        "(ADR 0096): files made there, such as an alignment's, name it by them.",
    )


class PinnedOut(Schema):
    id: UUID = Field(description="The record pinned.")
    revision: int = Field(description="Its revision the pin names.")
    entry_revision: int | None = Field(
        description="Its registry entry's revision the pin names, for a registered record."
    )
    hrid: str
    title: str = Field(
        description="What it was called at that revision: its type's display title then, or "
        "its HRID. `refs` has what it's called now."
    )


class FileRef(Schema):
    name: str
    media_type: str
    size: int = Field(description="Bytes.")


class SupersededOut(Schema):
    by: RefOut = Field(description="The entry that replaced it.")
    by_id: UUID
    at: datetime
    reason: str
    carries: list[str] | None = Field(
        None,
        description="For a replacement of another type (ADR 0165), which a record can't "
        "become: the fields whose values a move gives the project's new record of it, those "
        "the two types' records share. The rest stay with this record, which the move "
        "archives. None for one of its own type, which the record moves to whole.",
    )
    held: bool = Field(
        False,
        description="The record's project has a record of the replacement, which a move "
        "can't go onto: the one a move to an entry of another type made, say.",
    )


class EntryRefOut(Schema):
    """A record's registry entry (ADR 0115): its identity, ID and registry values."""

    id: UUID
    hrid: str
    registry: RegistryRef
    revision: int = Field(description="The entry's latest revision.")
    superseded: SupersededOut | None = Field(
        description="A registrar replaced it with another entry: move the record there."
    )


class HoldOccurrenceOut(Schema):
    """Evidence of one save that broke the rule and was kept under a hold (ADR 0127)."""

    id: UUID
    label: str
    message: str = Field(description="What the save was told.")
    held_by: UserOut | None = Field(description="Who saved it, or null for Iki’s check.")
    agent: str | None = Field(None, description="The app or agent that saved it for them.")
    held_at: datetime = Field(description="When the save was held.")
    reason: str = Field(description="Why it was saved anyway.")
    revision: int = Field(description="The record revision this evidence is about.")
    entry_id: UUID | None = Field(None, description="The registry entry read with the record.")
    entry_revision: int | None = Field(None, description="The registry entry revision, if known.")
    date_rule: DateRuleOut | None = None


class HoldLiftedOut(Schema):
    """The lifting of the hold a derived hold extends (ADR 0321)."""

    revision: int = Field(description="The record's revision that lifted it.")
    lifted_by: UserOut | None
    lifted_at: datetime


class HeldBecauseOut(Schema):
    """The hold a derived hold extends (ADR 0321): the record it was made from, as the
    revision it names had it, and who put that on hold."""

    id: UUID
    hrid: str
    revision: int = Field(description="Its revision whose hold this one extends.")
    reason: str = Field(description="Why it's on hold, as whoever held it said.")
    held_as: str | None = Field(description="The lab role its hold was set as, qualified.")
    held_as_label: str | None = Field(description="What people call that role, such as QA.")
    held_by: UserOut | None = Field(description="Who put it on hold.")
    held_at: datetime | None
    lifted: HoldLiftedOut | None = Field(
        None,
        description="If that hold has been lifted since: who lifted it, when, and at which "
        "revision. Null while it's still in place. Lifting it doesn't lift this one.",
    )


class OnHoldOut(Schema):
    """A record's hold (ADR 0321): set by someone with one of its type's roles, or extended
    from the record it was made from by someone who may change it, and kept from what the
    hold stops until someone it lets lift it does."""

    reason: str = Field(description="Why it's on hold, as its history keeps it.")
    held_as: str | None = Field(
        description="The lab role it was held as, qualified. Null for a hold extended from "
        "another record's by someone who holds none of its type's roles, or several."
    )
    held_as_label: str | None = Field(description="What people call that role, such as QA.")
    held_by: UserOut | None = Field(
        description="Who put it on hold: for a run's hold, who launched the run or turned "
        "its trigger on."
    )
    because: HeldBecauseOut | None = Field(
        None,
        description="For a hold extended from another record's, such as an aliquot's from "
        "the vial it was split from: that record's hold, which says why and who lifts this "
        "one. Null for a hold set by hand, or one whose record you can't read.",
    )
    agent: str | None = Field(None, description="The app or agent that held it for them.")
    via: str = Field(description="How it was held: web, api, mcp, or run for a run's hold.")
    held_at: datetime
    revision: int = Field(description="The revision that put it on hold.")
    lifted_by: list[HoldRoleOut] = Field(description="The lab roles that lift this hold.")
    blocks: list[Literal["draw", "transfer", "split", "book"]] = Field(
        description="What it can't take part in while it's held."
    )


class HoldOut(Schema):
    """A rule holding the record for review (ADR 0127): a save broke it, and was kept
    with a reason."""

    id: UUID
    rule: str
    label: str
    message: str | None = Field(description="What the opening save was told, when known.")
    reviewed_by: list[str] = Field(description="The lab roles whose holders may review it.")
    held_by: UserOut | None = Field(description="Who saved it; null for a deploy's check.")
    agent: str | None = Field(None, description="The app or agent that saved it for them.")
    held_at: datetime
    reason: str = Field(description="Why it was saved anyway.")
    revision: int = Field(description="The revision that held it.")
    last_revision: int = Field(description="The latest revision that broke the rule again.")
    occurrences: list[HoldOccurrenceOut] = Field(
        description="The observations that broke the rule, in the order they were saved."
    )
    review_version: str = Field(description="The version of the hold and record you reviewed.")
    can_review: bool = Field(description="You may review it now.")
    why_not: str | None = Field(None, description="Why you may not, when you may not.")


class HeldOut(Schema):
    """Evidence of a rule that a revision broke (ADR 0127), with the hold's review."""

    id: UUID
    occurrence_id: UUID
    rule: str
    label: str
    message: str = Field(description="What the save was told.")
    held_by: UserOut | None = Field(description="Who saved it, or null for Iki’s check.")
    agent: str | None = Field(None, description="The app or agent that saved it for them.")
    held_at: datetime
    reason: str = Field(description="Why it was saved anyway.")
    revision: int = Field(description="The record revision this evidence is about.")
    entry_id: UUID | None = Field(None, description="The registry entry read with the record.")
    entry_revision: int | None = Field(None, description="The registry entry revision, if known.")
    last_revision: int = Field(description="The latest revision that broke the rule again.")
    reviewer: UserOut | None = Field(description="Who reviewed it; null while it's held.")
    reviewed_at: datetime | None
    review_reason: str = Field(description="Why the reviewer let it stand.")


class BreachOut(Schema):
    """A rule the record breaks, found after it was saved (ADR 0127): its plugin added or
    changed the rule, or a bundle brought it. The next save that checks it clears it."""

    rule: str
    label: str
    message: str
    found_at: datetime


class LapseSinceOut(Schema):
    """A record whose change found a standing guard no longer holds."""

    id: UUID
    hrid: str
    change: Literal["created", "revised"]


class LapseOut(Schema):
    """A state the record is in whose standing guard no longer holds (ADR 0320): a record
    referring to it was made or revised since it was set, such as an out-of-specification
    investigation opened on a released lot. It clears once the guard holds again, or the
    record leaves the state."""

    field: str = Field(description="The state field.")
    state: str = Field(description="The state it's in.")
    state_label: str
    guard: str = Field(description="The standing guard that doesn't hold.")
    added_by: str | None = Field(
        description="The plugin whose extension of the type added the guard; null for its own."
    )
    label: str = Field(description="What the guard says, as its description puts it.")
    message: str = Field(
        description="Why it doesn't hold, and what to do. It names only the records you can "
        "open, and counts those it read that you can't."
    )
    since: list[LapseSinceOut] = Field(
        description="The records you can open whose changes found it, oldest first."
    )
    unseen: int = Field(
        description="How many records it read, or whose changes found it, you can't open."
    )
    found_at: datetime
    updated_at: datetime


class RequestSidesOut(Schema):
    """A request's two sides (ADR 0132): the project that asked, which owns it, and the
    service it was sent to."""

    asking_project: ProjectRef | None = Field(description="The project that owns and sent it.")
    service: ProjectRef | None = Field(
        description="The project serving it, once it's sent; null before."
    )
    submitted: bool
    submission_info: StatusWording
    submitted_at: datetime | None
    submitted_by: UserOut | None
    service_fields: list[str] = Field(
        description="The fields the service changes, and the state fields it sets. The rest "
        "are the asking project's."
    )
    sends: list[str] = Field(description="The fields whose records go to the service with it.")
    yours: list[Literal["asker", "service"]] = Field(
        description="The sides you may change it as: `asker`, as an Editor in its project, "
        "and `service`, as an Editor in the service's."
    )


class AmountIn(RequestBody):
    value: Decimal = Field(description="How much: a number, or a string for an exact decimal.")
    unit: str = Field(max_length=50, description="Its UCUM unit, such as uL, mg or umol.")


class AmountOut(Schema):
    value: str = Field(
        pattern=r"^\d+(\.\d+)?$", description="How much there is, exactly, in `unit`."
    )
    unit: str = Field(description="The unit its type keeps it in: UCUM, such as uL.")
    unit_symbol: str = Field(description="`unit` as people write it, such as μL.")
    label: str = Field(description="What its type calls it, such as Volume.")
    display: str | None = Field(
        description="As its type shows it, in its `display_unit` as people write it, such as "
        "0.25 mL. None if it's shown in `unit`."
    )
    held_by: str | None = Field(
        description="What holds it: `on_hold`, while its hold stops drawing, transferring or "
        "splitting it (ADR 0321), or the state field whose state holds it, such as a lot's "
        "disposition while it's rejected: none of it is taken that way until that changes. "
        "None if nothing holds it."
    )
    revision: int = Field(
        ge=1,
        description="One more with each movement. Its ETag: send it as If-Match to recount it.",
    )
    updated_at: datetime = Field(
        description="When it last moved.", json_schema_extra={"format": "date-time"}
    )

    @field_serializer("updated_at")
    def serialize_updated_at(self, value: datetime) -> str:
        # Django's JSON encoder rounds datetimes to milliseconds.
        return value.isoformat()


class RecalculationRunOut(Schema):
    id: UUID
    hrid: str
    status: str


class RecalculationOut(Schema):
    calculation: str = Field(description="The calculation's qualified name: its action's.")
    label: str
    run: RecalculationRunOut | None = Field(
        description="The run working it out again, while one is."
    )
    why: str = Field(
        description="Why no run is working it out, if none could start: the calculation is "
        "off in the project, or whoever made the change can't run it there. Someone who can "
        "runs it."
    )
    turned_off: str | None = Field(
        None,
        description="While the calculation is turned off in the record's project now: why, "
        "as the project Admin who turned it off said. Null while it's on there, whatever "
        "`why` said when the record was flagged.",
    )


# The record readers supply a dictionary, including for each item in a search.
class EntityOut(BaseModel):
    amendment_chain: NotebookAmendmentChain | None = None
    needs_recalculation: list[RecalculationOut] = Field(
        default_factory=list,
        description="Its calculations (ADR 0310) that need working out again: something they "
        "read changed, and no run has worked them out from that yet. Until one does, the "
        "values they write may be stale.",
    )
    id: UUID
    hrid: str
    title: str = Field(description="What it's called: its type's display title, or its HRID.")
    type: str
    revision: int = Field(description="Its latest revision. Send it back as If-Match to change it.")
    owner_project: ProjectRef | None = Field(
        description="The project that owns it, and decides its changes. Null if you can't see it."
    )
    projects: list[ProjectRef] = Field(
        default_factory=list,
        description="The projects it belongs to that you can read (ADR 0176): its owner "
        "project first, then those it's linked into, by name. Projects you can't read aren't "
        "named.",
    )
    created_by: UserOut | None
    created_at: datetime
    updated_at: datetime
    archived: bool
    archived_at: datetime | None
    locked: bool = Field(
        description="A state locks it (ADR 0125). Archiving, restoring and moving need every "
        "lock lifted first. A reasoned value edit may return it for review (see `can.correct`)."
    )
    locked_by: list[str] = Field(
        description="The state fields whose states lock it, in its type's order."
    )
    values: dict[str, Any] = Field(
        description="Its fields' values, as its type's schema says. A reference to an entity "
        "you can't read is the string `unreadable` instead of an ID."
    )
    refs: dict[str, RefOut] = Field(
        description="The entities its values refer to that you can read, by ID."
    )
    pinned: list[PinnedOut] = Field(
        default_factory=list,
        description="The records its lists of rows pin at a revision (ADR 0189) that you can "
        "read, each as it was at that revision. A pin is a row with `record_id` and "
        "`record_revision` (and `entry_revision`, for a registered record), such as an "
        "experiment's captured result. On a record's own read; a page of records leaves it "
        "out.",
    )
    files: dict[str, FileRef] = Field(
        description="The files its values refer to that you can read, by ID."
    )
    people: dict[str, PersonOut] = Field(
        default_factory=dict, description="The people its values name, by ID (ADR 0122)."
    )
    needs_reassigning: list[ReassignOut] = Field(
        default_factory=list,
        description="Who its assignment fields counting in its state name that can't be named "
        "there any more (ADR 0122): for those who can read its project, who reassign it.",
    )
    entry: EntryRefOut | None = Field(
        None,
        description="For a record of a type with an identity, its registry entry (ADR 0115): "
        "the values marked `registry` are the entry's.",
    )
    hold: OnHoldOut | None = Field(
        None,
        description="Its hold (ADR 0321), while it's on hold: why, who put it on hold, as "
        "which role and when, and who lifts it. Null when it isn't. A rule's holds, which a "
        "review clears, are `holds`.",
    )
    holds: list[HoldOut] = Field(
        default_factory=list,
        description="The rules it needs review for (ADR 0127), oldest first. Until each is "
        "reviewed, it can't be set to a state that locks it.",
    )
    breaches: list[BreachOut] = Field(
        default_factory=list,
        description="Rules it breaks that it was saved before (ADR 0127).",
    )
    lapses: list[LapseOut] = Field(
        default_factory=list,
        description="States it's in whose standing guards no longer hold since it was set "
        "to them (ADR 0320), oldest first: such as a released lot with an investigation "
        "opened on it since.",
    )
    request: RequestSidesOut | None = Field(
        None,
        description="For a request between projects (ADR 0132): the project that asks and the "
        "service it's sent to, and whose each field is. Null for a record of another type.",
    )
    amount: AmountOut | None = Field(
        None,
        description="For a type with an amount (ADR 0139), how much there is of it: changed "
        "only through `/entities/{ref}/amount`. None if none is recorded.",
    )
    calendar: CalendarDateOut | None = Field(
        None, description="The owning project’s date for current rule checks."
    )
    draw_refusals: dict[DrawPurpose, str] = Field(
        default_factory=dict,
        description="The first draw guard refusing each purpose, including on a record "
        "without a balance, then those of what its material came from (its lot, ADR 0180). "
        "A state holding its amount, or its source's, also refuses all withdrawals.",
    )
    can: EntityCan


class EntitySearchOut(EntityOut):
    notebook_matches: list[NotebookSearchMatchOut] = Field(
        default_factory=list, description="Matching blocks in the readable numbered document."
    )


class HoldReviewIn(RequestBody):
    reason: str = Field(
        min_length=1, max_length=2000, description="Why the record may stand as it is."
    )
    review_version: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="The `review_version` from the hold you read."
    )


class CreatedOut(EntityOut):
    reused: bool = Field(
        description="The project had a record of this identity already: it's returned as it "
        "is, unchanged."
    )
    registered: bool = Field(
        description="A new registry entry was made for it. False when the identity was "
        "registered already, by any project: then the project gets a record of that entry."
    )


class EntityIn(RequestBody):
    type: str = Field(description="Qualified, such as iki/dna.DNASequence.")
    project: UUID = Field(description="The project it belongs to. It needs you as an Editor.")
    values: dict[str, Any] = Field(default_factory=dict)
    amount: AmountIn | None = Field(
        None,
        description="For a type with an amount (ADR 0139): how much there is of it to start "
        "with, in its unit or one that converts to it.",
    )
    reason: str = Field("", max_length=2000, description="Why, for the record.")
    hold_reason: str | None = Field(
        None,
        max_length=2000,
        description="Why to save it though it breaks rules that ask for review, such as a "
        "result outside its specification (ADR 0127): it's saved, and needs review. "
        "Without it, such a save is refused with `hold_reason_required`.",
    )
    folder: UUID | None = Field(
        None,
        description="A folder of the project to file it in, as it's made (ADR 0337). Filing "
        "changes nothing in the record.",
    )
    step: NotebookStepIn | None = Field(
        None,
        description="For a request (ADR 0132) made from a notebook entry's step (ADR 0335): "
        "it's made in the entry's project and sent to `send_to` at once, and recorded "
        "against the step. Retry with the same Idempotency-Key to read the sent request.",
    )
    send_to: UUID | None = Field(
        None,
        description="With `step`: the service project to send the request to, which must take "
        "its type from the entry's project.",
    )


class EntityPatch(RequestBody):
    values: dict[str, Any] | None = Field(None, description="Only the fields to change.")
    archived: bool | None = Field(
        None, description="Archived entities can't change: restore one to change it."
    )
    reason: str = Field(
        "",
        max_length=2000,
        description="Why the record changed. See can.edit_reason_required, "
        "can.correction_reason_required and can.archive_reason_required. Also required "
        "for an `on_edit` return or clearing a true Boolean with `reason_on_clear`.",
    )
    hold_reason: str | None = Field(
        None,
        max_length=2000,
        description="As for creating one: why to save values that break rules that ask for review.",
    )


class HoldIn(RequestBody):
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why it's put on hold, such as a deviation or a result out of its "
        "specification: its history keeps it.",
    )
    role: str | None = Field(
        None,
        max_length=112,
        description="The lab role you hold it as, qualified, of `can.hold.set_as`: needed when "
        "you hold more than one. It says who lifts the hold.",
    )


class LiftIn(RequestBody):
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why its hold is lifted, such as the investigation's outcome: its history "
        "keeps it.",
    )


class StateIn(RequestBody):
    state: str = Field(description="The state to set it to, by name.", max_length=50)
    reason: str = Field(
        "", max_length=2000, description="Why: a state may require it, and its history keeps it."
    )


class NamedOut(Schema):
    name: str
    label: str


class CarriedSignatureOut(Schema):
    id: UUID
    manifestation: str = Field(
        description="Who signed, when (UTC), and what it means (21 CFR 11.50); empty if the "
        "signature is gone."
    )
    present: bool = Field(description="The signature is there: false only if it was deleted.")


class RevisionStateOut(Schema):
    field: NamedOut = Field(description="The state field set.")
    from_: NamedOut | None = Field(alias="from", description="The state it was in.")
    to: NamedOut = Field(description="The state it was set to.")
    signatures: list[CarriedSignatureOut] = Field(
        description="The electronic signatures that set it (ADR 0126), in order: each as "
        "people read it. Empty for a state set directly. GET /entities/{ref}/signatures has "
        "them in full."
    )


class RunRefOut(Schema):
    id: UUID
    hrid: str
    action: str


class RevisionOut(Schema):
    source_deployment: str | None = Field(
        None, description="The deployment whose bundle brought this revision here."
    )
    bundle_import: UUID | None = Field(
        None,
        description="The import that brought this revision here, for readers who can inspect it.",
    )
    import_project_slug: str | None = Field(
        None, description="The project of the import, when its link is visible."
    )
    date_rules: list[DateRuleOut] = Field(default_factory=list)
    number: int
    kind: Literal[
        "created",
        "edited",
        "migrated",
        "archived",
        "restored",
        "curated",
        "superseded",
        "moved",
        "state_changed",
        "held",
        "hold_lifted",
        "sent",
    ]
    entry: bool = Field(
        False,
        description="It's a revision of the record's registry entry (ADR 0115), not of the "
        "record. Who made it, how and when are told only to the project it was made through, "
        "and for a registrar's change, to every holder: for others they're empty.",
    )
    changed_fields: list[str]
    user: UserOut | None = Field(description="The person’s stable ID and current profile.")
    recorded_user_name: str | None = Field(
        None, description="Their name at the change, if recorded."
    )
    recorded_user_email: str | None = Field(
        None, description="Their email at the change, if recorded."
    )
    project_id: UUID | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="The record’s project or the project that made the entry change. "
        "Only present when you can read that project.",
    )
    recorded_project_name: str | None = Field(
        None, description="The project name at the change, if recorded."
    )
    via: str = Field(description="How: web, api, mcp, run, …")
    client: str = Field(
        description="The OAuth app it came through, such as an AI agent's MCP client, if any."
    )
    agent: AgentOut | None = Field(
        description="The agent that made it, acting for user, if one did (ADR 0072)."
    )
    run: RunRefOut | None = Field(
        None,
        description="The run that made it, when `via` is `run` and you can read the run's "
        "project. For a registry entry's revision, the run that made it through a record.",
    )
    run_withheld: bool = Field(
        False,
        description="A run made it, in a project you can't read, so `run` is null. When `via` "
        "is `run` and both are empty, no run is recorded for it: it was imported, say.",
    )
    reason: str
    state: RevisionStateOut | None = Field(
        description="For a state change (ADR 0125): which state field, and the states it "
        "went from and to. One a plugin's migration made, moving records out of a state it "
        "removed, is by no one, via `system`."
    )
    holds: list[HeldOut] = Field(
        default_factory=list,
        description="The rule reviews this revision opened or added to (ADR 0127), by "
        "breaking a rule that asks for review, each with its review once it's reviewed. Kept "
        "after the review.",
    )
    submitted: dict[str, Any] | None = Field(
        None,
        description="A record's first revision, of a registry entry its identity found "
        "(ADR 0138): its identity's values as they were given, where they're spelled other "
        "than the entry's, such as a plasmid from another origin or on its other strand. "
        "Features given along it were placed along the entry's.",
    )
    created_at: datetime | None


class ChangeOut(Schema):
    before: Any = None
    after: Any = None


class RevisionDetailOut(RevisionOut):
    title: str = Field(
        description="What it was called at this revision: its type's display title then, or "
        "its HRID."
    )
    values: dict[str, Any] = Field(
        description="Every field's value as it was at this revision. References to entities you "
        "can't read are shown as `unreadable`."
    )
    changes: dict[str, ChangeOut] = Field(
        description="What this revision changed, as you can read it."
    )
    refs: dict[str, RefOut] = Field(
        description="The entities its values and changes refer to that you can read, by ID."
    )
    pinned: list[PinnedOut] = Field(
        default_factory=list,
        description="The records its lists of rows pinned at a revision (ADR 0189) that you "
        "can read, each as it was at that revision, as a record's own read has them.",
    )
    files: dict[str, FileRef] = Field(
        description="The files its values and changes refer to that you can read, by ID."
    )
    people: dict[str, PersonOut] = Field(
        default_factory=dict,
        description="The people its values and changes name, by ID (ADR 0122).",
    )


class EntityProjectOut(Schema):
    project: ProjectRef
    owner: bool
    linked_by: UserOut | None
    linked_at: datetime


#: The most types a filter names.
MAX_TYPES = 20


def typed(names: list[str]) -> dict[str, Any]:
    """A search's ``type`` and ``types`` for a ``type`` filter's types: one is a search of
    that type, its fields' conditions and columns its own; several are any one of them, as a
    reference to several types names them (ADR 0136)."""
    if len(names) == 1:
        return {"type": names[0]}
    return {"types": tuple(names)}


class EntityFilters(PageParams):
    type: list[str] = Field(
        default_factory=list,
        max_length=MAX_TYPES,
        description="Only these types and their subtypes: repeat it for several.",
    )
    exact_type: bool = Field(False, description="Only the types themselves, not subtypes.")
    project: UUID | None = Field(None, description="Entities that belong to this project.")
    archived: bool | None = None
    q: str | None = Field(
        None,
        max_length=200,
        description="Text in the entity’s HRID, title or numbered notebook document.",
    )
    collection: str | None = Field(
        None,
        max_length=100,
        description="Members of this collection (its ID or HRID): those it lists, or those its "
        "search finds, as you can see them.",
    )
    run: str | None = Field(
        None,
        max_length=100,
        description="What this run (its ID or HRID) wrote, or found already written: a "
        "spreadsheet import's records, say.",
    )


class SearchIn(RequestBody):
    type: str | None = Field(None, description="This type and its subtypes.")
    exact_type: bool = Field(False, description="Only the type itself, not its subtypes.")
    project: UUID | None = Field(None, description="Entities that belong to this project.")
    archived: bool | None = None
    q: str | None = Field(
        None, max_length=200, description="Text in their HRID, title or numbered notebook document."
    )
    collection: str | None = Field(
        None,
        max_length=100,
        description="Members of this collection (its ID or HRID): those it lists, or those its "
        "search finds, as you can see them.",
    )
    run: str | None = Field(
        None,
        max_length=100,
        description="What this run (its ID or HRID) wrote, or found already written: a "
        "spreadsheet import's records, say.",
    )
    where: Condition | None = None
    sort: Sort = Field(default_factory=list)
    cursor: str | None = Field(None, description="From the previous page's next_cursor.")
    limit: int = Field(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="Items per page.")


# --- Entity types --------------------------------------------------------------------------------


def _types() -> dict[str, EntityType]:
    return {n: t for n, t in registry.types().items() if n != "iki/core.Entity"}


def field_out(name: str, f: SpecField, plugin: str) -> dict[str, Any]:
    """A field as `FieldOut` describes it: an entity type's, or an action's param."""
    item = f.items if f.type == "list" and f.items is not None else f
    return {
        "name": name,
        "label": f.label,
        "description": f.description,
        "type": f.type,
        "format": f.format,
        "plugin": plugin,
        "group": f.group,
        "group_label": _group_label(f.group),
        "made_by": f.made_by,
        "required": f.required,
        "immutable": f.immutable,
        "unique": f.unique,
        "searchable": f.searchable if f.type == "text" else None,
        "detached": plugin in registry.detached(),
        "link": unique.link(f, plugin),
        "computed": f.computed,
        "cel": f.cel,
        "cel_reads": list(f.cel_reads),
        "reason_on_clear": f.reason_on_clear or None,
        "unit": f.unit,
        "unit_symbol": units.symbol(f.unit) if f.unit else None,
        "display_unit": f.display_unit,
        "display_unit_symbol": units.symbol(f.display_unit) if f.display_unit else None,
        **_display(f.unit, f.display_unit),
        "input_units": _input_units(f.unit, f.display_unit, f.units),
        "entered_unit_field": entered_unit_field(f),
        "value_labels": titles.value_labels(f),
        "to": list(item.to),
        # A list of choices offers its items. A reviewed type can name required
        # states, while the versioned procedure supplies their wording in /flow.
        "values": list(f.live_states if f.procedure else item.values),
        "items": f.items.type if f.items is not None else None,
        "role": person_role(f),
        "role_label": lab_roles.label(role) if (role := person_role(f)) is not None else None,
        "assignment": f.assignment and names_people(f),
        "assignment_field": f.assignment_field,
        "assignment_states": list(f.assignment_states),
        "initial": f.initial if f.type == "state" else None,
        "states": [_state_out(st) for st in f.states.values() if not st.removed]
        if f.type == "state" and not f.procedure
        else [],
        "row": _row_out(f.items, plugin) if f.is_rows and f.items is not None else None,
    }


def _group_label(name: str | None) -> str | None:
    if name is None:
        return None
    group = registry.field_group(name)
    return group.label if group is not None else name.rsplit(".", 1)[1]


def _row_out(row: SpecField, plugin: str) -> dict[str, Any]:
    return {
        "fields": [field_out(n, cell, plugin) for n, cell in row.fields.items()],
        "identity": list(row.identity),
        "by": row.by,
        # Whether a row's role is one of `roles` and nothing else: a subtype's (ADR 0164),
        # or one given by a string field. Otherwise roles only count what they name.
        "closed": row.closed,
        "roles": [
            {
                "name": r.name,
                "label": r.label,
                "min": r.min,
                "max": r.max,
                "to": {c: list(t) for c, t in r.to.items()},
            }
            for r in row.roles.values()
        ],
    }


#: What a sequence viewer's field is a sequence of, by its format.
ALPHABETS = {"dna_sequence": "dna", "rna_sequence": "rna", "protein_sequence": "protein"}


def _viewer_out(form: Shape, viewer: Viewer) -> dict[str, Any]:
    if viewer.viewer == "structure":
        return {"viewer": "structure", "label": viewer.label, "structure": viewer.structure}
    if viewer.viewer == "gel":
        return {"viewer": "gel", "label": viewer.label, "fragments": viewer.fragments}
    if viewer.viewer == "alignment":
        return {
            "viewer": "alignment",
            "label": viewer.label,
            "alignment": viewer.alignment,
            "rows": viewer.rows or None,
            "reference": viewer.reference or None,
        }
    fields = form.fields()
    spec = fields.get(viewer.sequence)
    return {
        "viewer": "sequence",
        "label": viewer.label,
        "sequence": viewer.sequence,
        "alphabet": ALPHABETS.get((spec.format or "") if spec is not None else "", "dna"),
        "strands": (spec.strands if spec is not None else None) or None,
        "topology": (spec.topology if spec is not None else None) or None,
        "features": viewer.features or None,
        "tracks": [_track_out(form, t) for t in viewer.tracks],
        "overlays": [
            {
                "field": item.field,
                "label": item.label
                or (fields[item.field].label if item.field in fields else "")
                or item.field,
                "source": item.source or None,
            }
            for item in viewer.overlays
        ],
    }


def _track_out(form: Shape, track: Track) -> dict[str, Any]:
    spec = form.fields().get(track.field)
    items = ((spec.schema if spec else None) or {}).get("items") or {}
    low, high = items.get("minimum"), items.get("maximum")
    return {
        "field": track.field,
        "label": track.label or (spec.label if spec and spec.label else track.field),
        "min": low if isinstance(low, int | float) else None,
        "max": high if isinstance(high, int | float) else None,
    }


def _export_out(type_name: str, e: AnyExport) -> dict[str, Any]:
    """An export, as ``EntityTypeOut.exports`` gives it."""
    formats = [
        {k: v for k, v in asdict(f).items() if k != "signatures"} for f in exports.formats_of(e)
    ]
    if isinstance(e, PluginExport):
        return {"export": "plugin", "writer": e.export, "formats": formats, "fields": e.fields}
    out: dict[str, Any] = {"export": e.export, "formats": formats}
    if isinstance(e, ReportExport):
        return {**out, "report": e.report, "review": e.review, "issued": e.issued}
    if isinstance(e, ProteinExport):
        return {**out, "sequence": e.sequence}
    if isinstance(e, CompoundExport):
        return {**out, "structure": e.structure, "data": exports.data_fields(type_name, e)}
    return {**out, "sequence": e.sequence, "features": e.features or None}


def _type_out(entity_type: EntityType) -> dict[str, Any]:
    form = shape(entity_type.qualified_name)
    try:
        needing = checking.needing_a_value(entity_type.qualified_name)
    except wasm.UnavailableError:
        # Each save checks every rule regardless: a form marks fewer fields needed.
        needing = frozenset()
    owner = registry.identity_owner(entity_type)
    fields = []
    identity = set(owner.identity) if owner is not None else set()
    for part in form.parts:
        for name, f in part.fields.items():
            if f.removed:
                continue
            out = field_out(name, f, part.plugin)
            if part.entry:
                out["registry"] = "identity" if name in identity else f.registry
            fields.append(out)
    name = entity_type.qualified_name
    values_schema = schema.for_type(name)
    notebook_document.describe(name, fields, values_schema)
    return {
        "name": name,
        "plugin": entity_type.plugin,
        "schema_version": entity_type.schema_version,
        "label": entity_type.label or entity_type.name,
        "label_plural": entity_type.label_plural or f"{entity_type.label or entity_type.name}s",
        "description": entity_type.description,
        "extends": entity_type.extends if entity_type.extends != "iki/core.Entity" else None,
        "abstract": entity_type.abstract,
        "sample": name in registry.sample_types(),
        "lab_list": entity_type.is_lab_list,
        "detached": services.frozen(form) is not None,
        "ancestors": list(registry.effective(name).ancestors),
        "roles": registry.effective(name).run_roles(),
        "subtypes": sorted(subtypes(name) - {name}),
        "hrid_prefix": entity_type.hrid_prefix,
        "annotations": entity_type.annotations,
        "identity": list(owner.identity) if owner is not None else [],
        "fields": fields,
        "values_schema": values_schema,
        "viewers": [
            _viewer_out(form, v) for v in registry.effective(entity_type.qualified_name).viewers
        ],
        "exports": [
            _export_out(entity_type.qualified_name, e)
            for e in registry.effective(entity_type.qualified_name).exports
        ],
        "due": assignments.due_field_name(name) if assignments.due_field(name) else None,
        "rules": [_rule_out(r, needing) for r in checking.rules_of(name)],
        "rule_variables": checking.record_variables(name) if checking.checks_of(name) else None,
        "notifications": declared.describe(entity_type),
        "request": _request_type_out(name),
        "result": _result_type_out(name),
        "amount": _type_amount(name),
        "storage": _type_storage(name),
    }


def _type_storage(type_name: str) -> dict[str, Any] | None:
    from iki_server.storage import services as storage

    found = storage.spec(type_name)
    if found is None:
        return None
    grid = found.grid
    return {
        "holds": list(found.holds),
        "grid": {
            "rows": grid.rows,
            "columns": grid.columns,
            "labels": grid.labels,
            "order": grid.order,
        }
        if grid is not None
        else None,
        "barcode": found.barcode,
        "label": found.label,
        "confirm": list(found.confirm),
    }


def _rule_out(rule: Rule, needing: frozenset[str]) -> dict[str, Any]:
    review = {"reviewed_by": list(rule.hold)} if rule.hold else None
    return {
        "name": rule.key,
        "plugin": rule.plugin,
        "label": rule.label,
        "description": rule.description,
        "kind": rule.kind,
        "check": rule.check,
        "when": rule.when,
        "message": rule.message,
        "fields": list(rule.fields or rule.reads),
        "reads": list(rule.reads),
        "needs_a_value": rule.key in needing,
        "review_required": review,
        "unique": list(rule.unique),
        "within": rule.within if rule.unique else None,
        "key_field": rule.unique[0] if rule.from_field else None,
        "no_overlap": {
            "from": rule.no_overlap[0],
            "to": rule.no_overlap[1],
            "per": list(rule.per),
            "unless_same": list(rule.unless_same),
        }
        if rule.no_overlap
        else None,
        "while": {"field": rule.only_while[0][0], "states": list(rule.only_while[0][1])}
        if rule.only_while
        else None,
    }


def _request_type_out(name: str) -> dict[str, Any] | None:
    spec = requests.spec_of(name)
    if spec is None:
        return None
    return {
        "service_fields": list(spec.service_fields),
        "sends": list(spec.sends),
        "receives": spec.receives,
        "received_by": list(spec.received_by),
        "materials": list(spec.materials),
    }


def _result_type_out(name: str) -> dict[str, Any] | None:
    spec = requests.result_spec(name)
    if spec is None:
        return None
    return {
        "of": spec.of,
        "released_field": spec.released_field,
        "released_states": list(spec.released_states),
    }


def _type_amount(type_name: str) -> dict[str, Any] | None:
    from iki_server.amounts import services as amounts

    wanted = amounts.spec(type_name)
    if wanted is None:
        return None
    return {
        "unit": wanted.unit,
        "unit_field": wanted.unit_field,
        "label": wanted.label,
        "description": wanted.description,
        "display_unit": wanted.display_unit,
        "concentration": wanted.concentration,
        "aliquots": wanted.aliquots or type_name,
        "aliquots_of": wanted.aliquots_of,
        "material": wanted.material,
        "follows": list(wanted.follows),
    }


def _state_out(state: State) -> dict[str, Any]:
    return {
        "name": state.name,
        "label": state.label,
        "description": state.description,
        "set_by": list(state.set_by),
        "locks": state.locks,
        "on_edit": state.on_edit,
        "blocks_amount": state.holds_amount,
        "reason": state.reason,
        "guards": [
            {
                "name": g.name,
                "description": g.description,
                "check": g.check,
                "when": g.when,
                "message": g.message,
                "standing": g.standing,
                "added_by": g.added_by,
            }
            for g in state.guards.values()
        ],
        "signatures": [_wanted_out(state, w) for w in state.signatures],
    }


def _wanted_out(state: State, wanted: Any) -> dict[str, Any]:  # noqa: ANN401 - a spec Signature
    meaning = SIGNATURE_MEANINGS[wanted.meaning]
    return {
        "meaning": wanted.meaning,
        "meaning_label": meaning.label,
        "verb": meaning.verb,
        "label": wanted.label,
        "statement": wanted.statement,
        "roles": [wanted.role] if wanted.role else list(state.set_by),
    }


def _input_units(
    unit: str | None, display_unit: str | None, entered: tuple[str, ...] = ()
) -> list[dict[str, str | float | None]]:
    """The display unit first (what people read values in), then the field's own; for a
    quantity entered in its own units (ADR 0316), those."""
    if unit is None:
        return []
    codes = list(entered or units.common_alternatives(unit))
    if display_unit:
        codes = [display_unit, *(c for c in codes if c != display_unit)]
    out = []
    for code in codes:
        shown = _display(unit, code)
        scale = 1.0 if code == unit else shown["display_scale"]
        offset = 0.0 if code == unit else shown["display_offset"]
        out.append({"code": code, "symbol": units.symbol(code), "scale": scale, "offset": offset})
    return out


def _display(unit: str | None, display_unit: str | None) -> dict[str, float | None]:
    """How to show a quantity in its display unit, when that's a scale and an offset.

    Pages convert without a units table of their own. Units that don't convert by a scale
    and an offset (decibels, a concentration as pH, degrees of slope) are shown in the
    field's own unit: which do is the units' definitions' to say (`units.scale_and_offset`),
    not a few sampled values', which a logarithm can lie close to a line at.
    """
    none: dict[str, float | None] = {"display_scale": None, "display_offset": None}
    if unit is None or display_unit is None or display_unit == unit:
        return none
    found = units.scale_and_offset(unit, display_unit)
    if found is None:
        return none
    return {"display_scale": found[0], "display_offset": found[1]}


@router.get(
    "/entity-types",
    response=Page[EntityTypeOut],
    summary="The installed entity types",
    by_alias=True,
)
def list_types(
    request: HttpRequest, params: Query[PageParams], response: HttpResponse
) -> dict[str, Any] | HttpResponse:
    """Every type the deployment's plugins define, abstract ones included, by name.

    Each page has an `ETag`. Send it back in `If-None-Match` to get 304 Not Modified while
    the release and its plugins are unchanged (ADR 0438)."""
    me = caller(request)
    tag = _catalogue_tag(me, request)
    unchanged = get_conditional_response(request, etag=tag)
    if unchanged is not None:
        _revalidated(unchanged, tag)
        return unchanged
    _revalidated(response, tag)
    found = page_sorted(_types().items(), params, by=("name",), key=lambda t: (t[0],))
    return {**found, "items": [_type_out(t) for _, t in found["items"]]}


@cache
def _catalogue_digest() -> str:
    """What every description of the installed types says, with the release that wrote it.

    The descriptions come from the plugins' build alone, never the database, so a process
    works this out once. A new release, a plugin added, upgraded, detached or removed, or
    a change to a plugin's settings is a new build, and changes it."""
    described = [_type_out(t) for _, t in sorted(_types().items())]
    encoded = json.dumps(
        [settings.IKI_VERSION, settings.IKI_BUILD_REVISION, described],
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _catalogue_tag(me: User, request: HttpRequest) -> str:
    """A page of the catalogue's ETag: the catalogue, the page asked for, and who asked.
    The descriptions are the same for everyone, but one person's copy never answers for
    another's."""
    key = f"{_catalogue_digest()}\n{me.pk}\n{request.META.get('QUERY_STRING', '')}"
    return f'"{hashlib.sha256(key.encode()).hexdigest()[:32]}"'


def _revalidated(response: HttpResponse, tag: str) -> None:
    """Kept only by the browser that asked for it, and checked with Iki on each use: a copy
    is used only once Iki has signed its reader in and said it's current."""
    response["ETag"] = tag
    response["Cache-Control"] = "private, no-cache"


@router.get(
    "/entity-types/{qualified:name}",
    response=EntityTypeOut,
    summary="An entity type",
    by_alias=True,
)
def get_type(request: HttpRequest, name: str) -> dict[str, Any]:
    caller(request)
    found = _types().get(name)
    if found is None:
        raise Problem(404, f"There’s no entity type {name}.")
    return _type_out(found)


def _flow_field(f: Any) -> dict[str, Any]:  # noqa: ANN401 - a spec state field
    """A state field's flow: its live states, and each move from one to another its guards
    allow, knowing only the two states. A move that also depends on the record, the person
    or the history is conditional."""
    live = [state for state in f.states.values() if not state.removed]
    transitions = []
    for target in live:
        if not target.set_by:
            continue  # An initial-only state has no incoming transition.
        origins = [state.name for state in live if state.name != target.name]
        for origin, possible in zip(
            origins, spec_rules.state_origins(f, target.name, origins), strict=True
        ):
            if possible is not False:
                transitions.append(
                    {"from": origin, "to": target.name, "conditional": possible is None}
                )
    return {
        "name": f.name,
        "label": f.label,
        "initial": f.initial,
        "states": [_state_out(state) for state in live],
        "transitions": transitions,
    }


@router.get(
    "/entity-types/{qualified:name}/flow",
    response=TypeFlowOut,
    summary="A type's state fields and possible transitions",
    by_alias=True,
)
def get_type_flow(
    request: HttpRequest,
    name: str,
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
    procedure: str | None = None,
    flow: str | None = None,
) -> dict[str, Any]:
    """The declared flow, independent of any record or current assignment (ADR 0198). A
    reviewed type's review field is drawn once for each flow its records can follow
    (ADR 0306): with `project`, as that project binds its parts, and marking its choice;
    with `procedure` and `flow`, such as a record's pin, that one too."""
    me = caller(request)
    found = registry.types().get(name)
    if found is None:
        raise Problem(404, f"There’s no entity type {name}.")
    readable = project(me, project_id, Action.PROJECT_READ) if project_id else None
    return type_flow(name, found.label or found.name, readable, procedure, flow)


def type_flow(
    name: str,
    label: str,
    readable: Project | None,
    procedure: str | None = None,
    flow: str | None = None,
) -> dict[str, Any]:
    """`GET /entity-types/{name}/flow`'s answer, for a project the caller can read."""
    from iki_server.reviews import drawn
    from iki_server.reviews.models import Flow

    pin = None
    if procedure is not None or flow is not None:
        if not Flow.objects.filter(procedure_id=procedure, name=flow).exists():
            raise Problem(404, f"There’s no flow {flow} of a review procedure {procedure}.")
        pin = pins.Pin(str(procedure), str(flow))
    review = drawn.drawn(name, readable, pin)
    fields = [
        _flow_field(f)
        for n, f in states.state_fields(name).items()
        if review is None or n != review.field
    ]
    return {
        "type": name,
        "label": label,
        "fields": fields,
        "review": None
        if review is None
        else {
            "field": review.field,
            "follows": review.follows,
            "on_send": review.on_send,
            "flows": [
                {
                    **{k: v for k, v in vars(f).items() if k != "field"},
                    "field": _flow_field(f.field) if f.field is not None else None,
                }
                for f in review.flows
            ],
        },
    }


# --- Reading -------------------------------------------------------------------------------------


def _out(user: User, entities: list[Entity]) -> list[dict[str, Any]]:
    if not entities:
        return []
    # Their projects, for their states' and signatures' checks: one read for the page.
    prefetch_related_objects(entities, "owner_project")
    # Everything below that depends on the caller's roles in them: read once too.
    permissions.remember_roles(user, [e.owner_project for e in entities if e.owner_project])
    # Read these versions before the values. A concurrent change may show newer values
    # alongside an older version, which the review or signature then refuses.
    entries = _entries_of(user, entities)
    holding = _holding(user, entities, entries)
    held, breaches = _holds_of(user, entities, entries)
    lapses = standing.lapses_of(user, [e.pk for e in entities])
    amendments = notebook_amendments.chains(user, entities)
    from iki_server.runs import calculations

    recalculations: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    flags = list(
        Recalculation.objects.filter(entity__in=entities).select_related("run").order_by("action")
    )
    # Whether each is off in its record's project now, which may differ from when it was
    # flagged: one read for the page.
    owners = {e.pk: e.owner_project_id for e in entities}
    off: dict[tuple[UUID | None, str], str] = (
        {
            (row.project_id, row.action): row.reason
            for row in ProjectCalculation.objects.filter(
                project_id__in={p for p in owners.values() if p is not None},
                action__in={f.action for f in flags},
                enabled=False,
            )
        }
        if flags
        else {}
    )
    for flag in flags:
        recalculations[flag.entity_id].append(
            {
                "calculation": flag.action,
                "label": calculations.label(flag.action),
                "run": flag.run,
                "why": flag.why,
                "turned_off": off.get((owners.get(flag.entity_id), flag.action)),
            }
        )
    values = services.current_values_of(entities)
    projects = {
        p.pk: p
        for p in permissions.visible_projects(user).filter(
            pk__in={e.owner_project_id for e in entities}
        )
    }
    edit_actions = {name: access.edit_action(name) for name in {e.type for e in entities}}
    editable = {
        (p.pk, action)
        for action in set(edit_actions.values())
        for p in projects.values()
        if permissions.can(user, action, p)
    }
    asked = requests.summaries(user, entities)
    referenced = PageReferences(user, entities, values)
    frozen = {t for t in {e.type for e in entities} if services.frozen(shape(t)) is not None}
    service_projects = requests.service_projects_of(entities)
    stale = assignments.stale_of(entities, values, service_projects)
    take = assignments.takeable(user, entities, values, stale, service_projects)
    readers = {p.pk for p in access.readable_projects(user).filter(pk__in=projects)}
    from iki_server.entities import corrections

    pinned = pins.pins_of(entities, stored=values)
    reasons = corrections.rules(entities, pinned=pinned)
    signed_history = signed_entries.for_records(entities)
    belongs = _projects_of(user, entities)
    from iki_server.amounts import services as amounts
    from iki_server.storage import services as storage

    amounts_held = amounts.amounts_of(entities)
    editable_records = {
        entity.pk
        for entity in entities
        if entity.type not in frozen
        and (
            bool(asked[entity.pk]["yours"])
            if entity.pk in asked
            else (entity.owner_project_id, edit_actions[entity.type]) in editable
        )
    }
    kept = storage.held_material(
        user,
        [
            entity
            for entity in entities
            if entity.pk not in editable_records
            and entity.archived_at is None
            and entity.type not in frozen
            and amounts.spec(entity.type) is not None
            and storage.spec(entity.type) is not None
        ],
    )
    material = eligibility.material_of(entities, values)
    permissions.remember_roles(
        user,
        [
            source.owner_project
            for source in material.records.values()
            if source.owner_project and eligibility.purpose_roles(source.type)
        ],
    )
    calendar_batch = Evaluation()
    # What keeps each from being drawn from: their draw guards, for the page at once. They
    # record what they read apart from the records' own calendar evidence.
    draws = eligibility.refusals_of(
        entities,
        DrawPurpose.values,
        values,
        evaluation=Evaluation(calendar_batch.instant),
        material=material,
    )
    offered = states.options_of(
        user, entities, values, history=signed_history, pinned=pinned, services=service_projects
    )
    signs = _signs_can(user, entities, values, offered, pinned, service_projects)
    on_hold = current_of(entities, values)
    out = []
    for entity in entities:
        fields = shape(entity.type).current_fields
        owner = (
            projects.get(entity.owner_project_id) if entity.owner_project_id is not None else None
        )
        takeable = take.get(entity.pk, []) if entity.type not in frozen else []
        editable_record = entity.pk in editable_records
        edit_amount = (
            editable_record and entity.archived_at is None and amounts.spec(entity.type) is not None
        )
        # Who keeps it may draw from it too, as a core does what it received (ADR 0180).
        draw_amount = edit_amount or entity.pk in kept
        transitions = offered.get(entity.pk, {})
        shown = {
            name: notebook_document.value(
                entity.type, name, to_json(fields[name], value, readable_refs=referenced.refs)
            )
            for name, value in values[entity.pk].items()
        }
        out.append(
            {
                "id": entity.pk,
                "hrid": entity.hrid,
                "title": resolve.title(entity, shown),
                "type": entity.type,
                "revision": entity.revision,
                "amendment_chain": amendments.get(entity.pk),
                "owner_project": owner,
                "projects": belongs.get(entity.pk, []),
                "created_by": entity.created_by,
                "created_at": entity.created_at,
                "updated_at": entity.updated_at,
                "archived": entity.archived_at is not None,
                "archived_at": entity.archived_at,
                "locked": entity.locked,
                "locked_by": [n for n in fields if n in entity.locked_by],
                "values": shown,
                **referenced.for_record(entity),
                "needs_reassigning": [
                    {"field": s.field, "person": s.person, "why": s.why}
                    for s in stale.get(entity.pk, [])
                ]
                if entity.owner_project_id in readers
                else [],
                "entry": _entry_of(entity, entries, holding),
                "needs_recalculation": recalculations.get(entity.pk, []),
                "hold": _on_hold_out(user, entity, values[entity.pk], on_hold.get(entity.pk)),
                "holds": held.get(entity.pk, []),
                "breaches": breaches.get(entity.pk, []),
                "lapses": lapses.get(entity.pk, []),
                "request": asked.get(entity.pk),
                "amount": _amount(entity, amounts_held.get(entity.pk), values[entity.pk]),
                "calendar": calendar_batch.date_for(entity.owner_project).evidence()
                if entity.owner_project_id is not None
                else None,
                "draw_refusals": draws[entity.pk],
                "can": {
                    "edit": editable_record and not entity.locked,
                    **reasons[entity.pk].flags(),
                    "correct": editable_record
                    and _can_correct(entity, values[entity.pk], transitions),
                    "edit_amount": edit_amount,
                    "draw": draw_amount,
                    "draw_purposes": [
                        purpose
                        for purpose in DrawPurpose
                        if eligibility.purpose_refusals(
                            user, entity, purpose, values[entity.pk], material=material
                        )
                        is None
                    ]
                    if draw_amount
                    else [],
                    "states": _states_can(transitions),
                    "sign": signs.get(entity.pk, []),
                    "take": takeable,
                    "take_reason_required": [
                        name
                        for name in takeable
                        if reasons[entity.pk].take_requires_reason(values[entity.pk].get(name))
                    ],
                    "hold": _hold_can(user, entity, values[entity.pk]),
                },
            }
        )
    return out


def _role_out(role: str) -> dict[str, str]:
    return {"name": role, "label": lab_roles.label(role)}


def _on_hold_out(
    user: User,
    entity: Entity,
    values: Mapping[str, Any],
    found: Any,  # noqa: ANN401 - a holding.Current
) -> dict[str, Any] | None:
    """A held record's hold (ADR 0321), as ``OnHoldOut``."""
    spec = spec_of(entity.type)
    if found is None or spec is None:
        return None
    source = found.because
    because = None
    if source is not None and access.can_read(user, source.entity):
        because = {
            "id": source.entity.pk,
            "hrid": source.entity.hrid,
            "revision": source.revision,
            "reason": source.reason,
            "held_as": source.held_as or None,
            "held_as_label": lab_roles.label(source.held_as) if source.held_as else None,
            "held_by": source.by,
            "held_at": source.at,
            "lifted": (
                {
                    "revision": source.lifted.revision,
                    "lifted_by": source.lifted.by,
                    "lifted_at": source.lifted.at,
                }
                if source.lifted is not None
                else None
            ),
        }
    _, lifting = lifters(entity, values)
    return {
        "reason": found.reason,
        "held_as": found.held_as or None,
        "held_as_label": lab_roles.label(found.held_as) if found.held_as else None,
        "held_by": found.by,
        "because": because,
        "agent": found.agent.client_name if found.agent is not None else None,
        "via": found.via,
        "held_at": found.at,
        "revision": found.revision,
        "lifted_by": [_role_out(r) for r in lifting],
        "blocks": list(spec.blocks),
    }


def _hold_can(user: User, entity: Entity, values: Mapping[str, Any]) -> dict[str, Any] | None:
    """Whether ``user`` may put ``entity`` on hold, as which roles, or lift its hold, as
    ``HoldCan``; None for a type that isn't held."""
    if spec_of(entity.type) is None or entity.registry_id is not None:
        return None
    held = values.get("on_hold") is True
    set_why: str | None
    if held:
        roles: list[str] = []
        set_why = "It's on hold already: its hold is lifted before another is set."
    else:
        roles, set_why = hold_roles(user, entity)
    lift_why = lift_refusal(user, entity, values)
    return {
        "set": bool(roles),
        "set_as": [_role_out(r) for r in roles],
        "set_why_not": None if roles else set_why,
        "lift": lift_why is None,
        "lift_why_not": lift_why,
    }


def _projects_of(user: User, entities: list[Entity]) -> dict[Any, list[Any]]:
    """The projects each record belongs to that the user can read, as ``ProjectRef``: its
    owner first, then by name. Two queries, however many records."""
    ids = [e.pk for e in entities if e.registry_id is None]
    if not ids:
        return {}
    projects = access.readable_projects(user)
    resolved = access.resolved_projects(user)
    pairs = list(
        ProjectLink.objects.filter(
            entity_id__in=ids,
            project_id__in=resolved
            if resolved is not None
            else projects.values_list("pk", flat=True),
        ).values_list("entity_id", "project_id")
    )
    readable = projects.in_bulk({project for _, project in pairs})
    owners = {e.pk: e.owner_project_id for e in entities}
    out: dict[Any, list[Any]] = defaultdict(list)
    for entity_id, project_id in pairs:
        if project_id in readable:
            out[entity_id].append(readable[project_id])
    for entity_id, found in out.items():
        found.sort(key=lambda p: (p.pk != owners.get(entity_id), p.name.lower(), str(p.pk)))
    return out


def _holds_of(
    user: User, entities: list[Entity], entries: dict[Any, dict[str, Any]]
) -> tuple[dict[Any, list[dict[str, Any]]], dict[Any, list[dict[str, Any]]]]:
    """The open holds and the breaches of these records (ADR 0127), as ``HoldOut`` and
    ``BreachOut``, by record."""
    ids = [e.pk for e in entities if e.registry_id is None]
    by_id = {e.pk: e for e in entities}
    held: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    breaches: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    if not ids:
        return held, breaches
    rows = list(
        RuleHold.objects.filter(entity_id__in=ids, reviewed_at__isnull=True)
        .select_related("held_by", "held_agent")
        .order_by("held_at")
    )
    generations = RulesChecked.objects.in_bulk({by_id[row.entity_id].type for row in rows})
    occurrences: dict[UUID, list[RuleHoldOccurrence]] = defaultdict(list)
    for occurrence in RuleHoldOccurrence.objects.filter(hold__in=rows).select_related(
        "held_by", "held_agent"
    ):
        occurrences[occurrence.hold_id].append(occurrence)
    readable_entries = access.readable_reference_ids(
        user, (o.entry_id for items in occurrences.values() for o in items if o.entry_id)
    )
    for row in rows:
        entity = by_id[row.entity_id]
        evidence = occurrences[row.pk]
        refusal = holds.why_not_review(user, entity, row, evidence)
        held[row.entity_id].append(
            {
                "id": row.pk,
                "rule": row.rule,
                "label": row.label,
                "message": evidence[0].message if evidence else row.message,
                "reviewed_by": list(row.roles),
                "held_by": row.held_by,
                "agent": row.held_agent.client_name if row.held_agent is not None else None,
                "held_at": row.held_at,
                "reason": row.reason,
                "revision": row.revision,
                "last_revision": row.last_revision,
                "occurrences": [_hold_occurrence(o, readable_entries) for o in evidence],
                "review_version": holds.review_version(
                    row,
                    entity.revision,
                    entries.get(entity.entry_id, {}).get("revision"),
                    generations.get(entity.type),
                    evidence,
                ),
                "can_review": refusal is None,
                "why_not": refusal[0] if refusal is not None else None,
            }
        )
    for breach in RuleBreach.objects.filter(entity_id__in=ids).order_by("found_at", "rule"):
        breaches[breach.entity_id].append(
            {
                "rule": breach.rule,
                "label": breach.label,
                "message": breach.message,
                "found_at": breach.found_at,
            }
        )
    return held, breaches


def _hold_occurrence(occurrence: RuleHoldOccurrence, readable_entries: set[UUID]) -> dict[str, Any]:
    readable = occurrence.entry_id in readable_entries
    return {
        "id": occurrence.pk,
        "label": occurrence.label,
        "message": occurrence.message,
        "held_by": occurrence.held_by,
        "agent": occurrence.held_agent.client_name if occurrence.held_agent is not None else None,
        "held_at": occurrence.held_at,
        "reason": occurrence.reason,
        "revision": occurrence.revision,
        "entry_id": occurrence.entry_id if readable else None,
        "entry_revision": occurrence.entry_revision if readable else None,
        "date_rule": occurrence.date_rule,
    }


def _can_correct(
    entity: Entity, values: dict[str, Any], options: dict[str, list[states.Option]]
) -> bool:
    if not entity.locked_by or entity.released_review_revision is not None:
        return False
    targets = states.on_edit(states.state_fields_of(entity), values)
    if set(entity.locked_by) != targets.keys():
        return False
    for index, (field, target) in enumerate(targets.items()):
        option = next((o for o in options[field] if o.state.name == target), None)
        # A later guard can become true when the preceding state returns. The save
        # checks it then. Role and access refusals still apply to every return.
        if option is None or (option.why_not is not None and (index == 0 or option.guard is None)):
            return False
    return True


def _states_can(options: dict[str, list[states.Option]]) -> dict[str, Any]:
    return {
        name: [
            {
                "name": o.state.name,
                "label": o.state.label,
                "locks": o.state.locks,
                "reason": o.state.reason,
                "allowed": o.why_not is None,
                "why_not": o.why_not,
                "signed": o.signed,
                "guard": o.guard,
            }
            for o in found
        ]
        for name, found in options.items()
    }


def _signs_can(
    user: User,
    entities: list[Entity],
    values: Mapping[Any, dict[str, Any]],
    offered: Mapping[Any, dict[str, list[states.Option]]],
    pinned: Mapping[UUID, pins.Pin | None],
    service_projects: Mapping[UUID, Project],
) -> dict[Any, list[dict[str, Any]]]:
    """What each record's signed states need, and whether ``user`` may give them: their
    guards and holds checked for the whole page at once."""
    changes = [
        (entity, change)
        for entity in entities
        for change in sig_changes.signed(offered.get(entity.pk, {}), values[entity.pk])
    ]
    if not changes:
        return {}
    records = {entity.pk: entity for entity, _ in changes}
    given = sig_services.pending(list(records.values()))
    wanted = [
        sig_services.Signable(entity, change, given.get(entity.pk, []), values[entity.pk])
        for entity, change in changes
    ]
    found = sig_services.slots_of(
        user,
        wanted,
        cant=sig_services.why_cant_sign(user),
        pinned=pinned,
        services=service_projects,
    )
    evidence = _evidence_of(user, changes)
    out: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for each, slots, on in zip(wanted, found, evidence, strict=True):
        change = each.change
        allowed = any(s.why_not is None for s in slots)
        open_slots = [s for s in slots if s.signature is None]
        out[each.entity.pk].append(
            {
                "field": change.field,
                "field_label": change.field_label,
                "to": change.to,
                "to_label": change.to_label,
                "reason": change.reason,
                "allowed": allowed,
                "why_not": None
                if allowed
                else (open_slots[0].why_not if open_slots else "Its signatures are all given."),
                "reversal": change.reversal,
                "signatures": [_slot_out(s) for s in slots],
                "evidence": on,
            }
        )
    return out


def _evidence_of(
    user: User,
    changes: list[tuple[Entity, Any]],  # a signatures.changes.Change each
) -> list[list[dict[str, Any]]]:
    """The records each change's state is set on (ADR 0333), as ``EvidenceOut``: a page of
    records' at once."""
    from iki_server.entities import evidence as state_evidence

    asks: list[tuple[Entity, State]] = []
    at: list[int | None] = []
    for entity, change in changes:
        state = change.how.states.get(change.to) if change.how is not None else None
        at.append(len(asks) if state is not None else None)
        if state is not None:
            asks.append((entity, state))
    every = state_evidence.find_each(user, asks) if asks else []
    found = [every[i] if i is not None else [] for i in at]
    records = list({r.pk: r for each in found for f in each for r in f.records}.values())
    values = services.current_values_of(records) if records else {}
    wanted = {
        (record.pk, *f.revisions[record.pk]): record
        for each in found
        for f in each
        for record in f.records
        if record.pk in f.revisions
    }
    historical = (
        {
            key: vals
            for key, (vals, _) in zip(
                wanted,
                services.values_and_entries_at(
                    [(record, rev, entry_rev) for (_, rev, entry_rev), record in wanted.items()]
                ),
                strict=True,
            )
        }
        if wanted
        else {}
    )
    types = registry.types()

    def record_out(
        record: Entity,
        pinned: tuple[int, int | None] | None,
    ) -> dict[str, Any]:
        rev, entry_rev = pinned or (record.revision, None)
        actual = (
            values.get(record.pk, {}) if pinned is None else historical[record.pk, rev, entry_rev]
        )
        fields = shape(record.type).fields()
        shown = {n: to_json(fields[n], v) for n, v in actual.items()}
        review = pins.review_of(record.type)
        final = None
        if review is not None and not review[1].opens:
            final = actual.get(review[1].field) in review[1].needs.final
        return {
            "id": record.pk,
            "hrid": record.hrid,
            "title": resolve.title(record, shown),
            "type": record.type,
            "type_label": types[record.type].label,
            "revision": rev,
            "entry_revision": entry_rev,
            "final": final,
        }

    return [
        [
            {
                "name": f.evidence.name,
                "label": f.evidence.label,
                "description": f.evidence.description,
                "entities": [record_out(r, f.revisions.get(r.pk)) for r in f.records],
                "unseen": f.unseen,
            }
            for f in each
        ]
        for each in found
    ]


def _slot_out(slot: Any) -> dict[str, Any]:  # noqa: ANN401 - a signatures.services.Slot
    meaning = SIGNATURE_MEANINGS[slot.wanted.meaning]
    given = slot.signature
    return {
        "index": slot.index,
        "meaning": slot.wanted.meaning,
        "meaning_label": meaning.label,
        "label": slot.wanted.label,
        "statement": slot.wanted.statement,
        "roles": list(slot.roles),
        "role_labels": [lab_roles.label(r) for r in slot.roles],
        "given": {
            "id": given.pk,
            "signer": given.signer,
            "signed_at": given.signed_at,
            "manifestation": sig_services.manifestation(sig_services.parsed(given)),
        }
        if given is not None
        else None,
        "allowed": slot.why_not is None,
        "why_not": slot.why_not if given is None else None,
        "lapsed": slot.lapsed,
    }


def _holding(
    user: User, entities: list[Entity], entries: Mapping[Any, Mapping[str, Any]]
) -> set[tuple[Any, Any]]:
    """Of these records whose entries were superseded, (replacement, project) for each whose
    project has a record of its entry's replacement the user can read."""
    wanted = {
        (found["superseded"]["by_id"], e.owner_project_id)
        for e in entities
        if (found := entries.get(e.entry_id)) is not None and found["superseded"] is not None
    }
    if not wanted:
        return set()
    rows = access.visible(user).filter(
        entry_id__in={r for r, _ in wanted}, owner_project_id__in={p for _, p in wanted}
    )
    return set(rows.values_list("entry_id", "owner_project_id")) & wanted


def _entry_of(
    entity: Entity, entries: Mapping[Any, Mapping[str, Any]], holding: set[tuple[Any, Any]]
) -> dict[str, Any] | None:
    """A record's entry, as ``EntryRefOut``: with whether its project has a record of the
    entry's replacement, if it was superseded."""
    found = entries.get(entity.entry_id) if entity.entry_id is not None else None
    if found is None or found["superseded"] is None:
        return dict(found) if found is not None else None
    by = found["superseded"]["by_id"]
    return {
        **found,
        "superseded": {**found["superseded"], "held": (by, entity.owner_project_id) in holding},
    }


def _registry_ref() -> Subquery:
    # A registry join can walk the registry_id index for two entry IDs
    # during publication. Read the registry only for entries found by key.
    registry = Registry.objects.filter(pk=OuterRef("registry_id")).values(
        ref=JSONObject(id="id", name="name", slug="slug")
    )
    return Subquery(registry.order_by())


def _entries_of(user: User, entities: list[Entity]) -> dict[Any, dict[str, Any]]:
    """The registry entries these records are of (ADR 0115), as ``EntryRefOut``."""
    ids = {e.entry_id for e in entities if e.entry_id is not None}
    if not ids:
        return {}
    rows = list(Entity.objects.filter(access.by_ids(ids)).annotate(registry_ref=_registry_ref()))
    replacements = {r.superseded_by_id for r in rows if r.superseded_by_id is not None}
    refs, _ = (
        resolve.lookup(user, {"ref": replacements, "file": set()}) if replacements else ({}, {})
    )
    out = {}
    for row in rows:
        superseded = None
        if row.superseded_by_id is not None:
            from iki_server.entities import entries
            from iki_server.entities.entries import supersession

            found = supersession(row)
            assert found is not None  # noqa: S101 - it was superseded
            superseded = {
                "by": refs.get(row.superseded_by_id)
                or {
                    "hrid": found.replacement.hrid,
                    "title": found.replacement.hrid,
                    "type": found.replacement.type,
                    "archived": False,
                    "purged": found.replacement.purged_at is not None,
                },
                "by_id": row.superseded_by_id,
                "at": found.at,
                "reason": found.reason,
                "carries": list(entries.carried(row.type, found.replacement.type))
                if found.replacement.type != row.type
                else None,
            }
        out[row.pk] = {
            "id": row.pk,
            "hrid": row.hrid,
            "registry": row.registry_ref,
            "revision": row.revision,
            "superseded": superseded,
        }
    return out


class PageReferences:
    """Walk each record's fields and nested rows once. Resolve their references for
    the whole page, keeping each person's projects and each record's own IDs."""

    def __init__(
        self, user: User, entities: list[Entity], values: dict[Any, dict[str, Any]]
    ) -> None:
        self.user = user
        self.by_record = {}
        self.where: dict[Any, set[Any]] = {}
        wanted: dict[str, set[Any]] = {"ref": set(), "file": set()}
        for entity in entities:
            ids = ids_in(shape(entity.type).current_fields, values[entity.pk])
            self.by_record[entity.pk] = ids
            for kind, keys in wanted.items():
                keys.update(ids[kind])
            for person in ids["person"]:
                self.where.setdefault(person, set()).add(entity.owner_project_id)
        self.refs, self.files = resolve.lookup(
            user, wanted, projects={e.owner_project_id for e in entities}
        )

    @cached_property
    def named(self) -> dict[Any, dict[str, Any]]:
        """Only pages showing the records need the people they name."""
        return {
            pk: {"id": p.id, "name": p.name, "email": p.email, "active": p.active}
            for pk, p in people.shown(self.user, self.where, self.where).items()
        }

    def for_record(self, entity: Entity) -> dict[str, Any]:
        mine = self.by_record[entity.pk]
        return {
            "refs": refs_in(self.refs, mine["ref"], entity.owner_project_id),
            "files": {str(i): self.files[i] for i in mine["file"] if i in self.files},
            "people": {str(i): self.named[i] for i in mine["person"] if i in self.named},
        }


def refs_in(
    refs: dict[Any, dict[str, Any]],
    ids: Iterable[Any],
    project: Any,  # noqa: ANN401 - a UUID
) -> dict[str, dict[str, Any]]:
    """A referring record's ``refs``, for its ``project``: an entry it refers to is titled
    by that project's record of it, where it has one, as its link opens that record."""
    return {str(i): refs.get((i, project), refs[i]) for i in ids if i in refs}


def _etag(entity: Entity) -> str:
    return preconditions.etag(entity.revision)


def _plain(value: Decimal) -> str:
    from iki_server.amounts.services import shown

    return shown(value)


def _amount(entity: Entity, amount: Any, values: dict[str, Any]) -> dict[str, Any] | None:  # noqa: ANN401 - an Amount
    """A record's amount (ADR 0139), as ``AmountOut``."""
    from iki_server.amounts import services as amounts

    wanted = amounts.spec(entity.type)
    if wanted is None or amount is None:
        return None
    return {
        "value": _plain(amount.value),
        "unit": amount.unit,
        "unit_symbol": units.symbol(amount.unit),
        "label": wanted.label,
        "display": amounts.displayed(wanted, amount.value),
        "held_by": amounts.held(entity, values),
        "revision": amount.revision,
        "updated_at": amount.updated_at,
    }


def _one(user: User, entity: Entity, response: HttpResponse) -> dict[str, Any]:
    response["ETag"] = _etag(entity)
    out = _out(user, [entity])[0]
    out["refs"] = _relabelled(entity, entity.revision, out["refs"], out["refs"])
    out["pinned"] = _pinned(user, entity.type, out["values"])
    return out


def _pinned(user: User, type_name: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    """The records ``values`` (as JSON) pin at a revision (ADR 0189) that ``user`` can read,
    each titled as it was at that revision, as ``PinnedOut``. A pin is a row of a list of
    rows with ``record_id`` and ``record_revision``, and ``entry_revision`` for a registered
    record, as a component's request to open one is checked against (``iki.open``)."""
    fields = shape(type_name).fields(removed=True)
    wanted: dict[tuple[UUID, int, int | None], None] = {}
    for name, rows in values.items():
        f = fields.get(name)
        if f is None or not f.is_rows or not isinstance(rows, list):
            continue
        for row in notebook_document.value(type_name, name, rows, public=False):
            pin = _pin(row)
            if pin is not None:
                wanted[pin] = None
    if not wanted:
        return []
    known = registry.types()
    found = {
        e.pk: e
        for e in access.visible(user).filter(pk__in={pk for pk, _, _ in wanted})
        if e.type in known
    }
    asked = [
        (found[pk], revision, entry)
        for pk, revision, entry in wanted
        if pk in found and revision <= found[pk].revision
    ]
    out = []
    for (record, revision, entry), (then, _) in zip(
        asked, services.values_and_entries_at(asked), strict=True
    ):
        kept = shape(record.type).fields()
        shown = {n: to_json(kept[n], v) for n, v in then.items() if n in kept}
        out.append(
            {
                "id": record.pk,
                "revision": revision,
                "entry_revision": entry,
                "hrid": record.hrid,
                "title": resolve.title(record, shown),
            }
        )
    return out


def _pin(row: Any) -> tuple[UUID, int, int | None] | None:  # noqa: ANN401 - JSON
    """A row's pin, as (record, revision, entry revision), or None if it isn't one."""
    if not isinstance(row, dict):
        return None
    revision, entry = row.get("record_revision"), row.get("entry_revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        return None
    if entry is not None and (not isinstance(entry, int) or isinstance(entry, bool) or entry < 1):
        return None
    try:
        record = UUID(str(row.get("record_id")))
    except ValueError:
        return None
    return record, revision, entry


def _relabelled(
    entity: Entity, number: int, refs: dict[str, dict[str, Any]], named: Iterable[Any]
) -> dict[str, dict[str, Any]]:
    """``refs``, each lab list option among ``named`` that revision ``number`` names marked
    if it's been relabelled since that revision was signed or locked (ADR 0322)."""
    marked = lists.relabelled(entity, number, [UUID(str(i)) for i in named])
    return {
        key: {**ref, "relabelled": marked[UUID(key)]} if UUID(key) in marked else ref
        for key, ref in refs.items()
    }


def _search_out(user: User, entities: list[Entity], wanted: search.Search) -> list[dict[str, Any]]:
    items = _out(user, entities)
    if wanted.q:
        matches = notebook_search.previews(user, wanted.q, entities, project=wanted.project)
        for item in items:
            item["notebook_matches"] = matches.get(item["id"], [])
    return items


@router.get("/entities", response=Page[EntitySearchOut], summary="Entities you can read")
def list_entities(request: HttpRequest, filters: Query[EntityFilters]) -> dict[str, Any]:
    """Oldest first. Filter by type to get one type and its subtypes. For conditions on
    fields, and sorting, use ``POST /entities/search``. For ``search_too_broad`` (422),
    ``narrow_by`` specifies ``project`` or ``term``."""
    me = caller(request)
    if filters.project:
        project(me, filters.project)
    wanted = search.Search(
        **typed(filters.type),
        exact_type=filters.exact_type,
        project=filters.project,
        archived=filters.archived,
        q=filters.q,
        collection=filters.collection,
        run=filters.run,
    )
    with (
        _searching(
            wanted,
            parameters=True,
            consistent=bool(filters.q),
            indexed_joins=search.indexed_page_joins(wanted.project, wanted.q),
        ),
        access.projects_read_now(me),
    ):
        if filters.q:
            # The list uses the same text page but keeps its ordinary ID cursor.
            key = cursor_key(filters.cursor) if filters.cursor else None
            rows, more = search.result_page(me, wanted, search.id_cursor(key), filters.limit)
            return {
                "items": _search_out(me, rows, wanted),
                "next_cursor": cursor_after(rows[-1].pk) if more else None,
            }
        result = page(search.queryset(me, wanted), filters)
        result["items"] = _search_out(me, result["items"], wanted)
    return result


@router.post("/entities/search", response=Page[EntitySearchOut], summary="Search entities")
def search_entities(request: HttpRequest, payload: SearchIn) -> dict[str, Any]:
    """Entities you can read that match every filter given: a type (with its subtypes), a
    project, archived or not, text in their HRID, title or numbered notebook document
    (``q``), membership of a ``collection``, and ``where``, conditions on the type's fields.
    Sort by up to four fields in order, prefixing descending fields with ``-``. ID breaks ties.
    Requests also sort by ``asked_by`` and ``sent_to``: the projects on their two sides, by name.

    A text search over budget returns ``search_too_broad`` (422). For ``narrow_by``
    of ``project``, supply a project. For ``term``, use a longer or more specific ``q``.

    Each kind of field takes its own operators, and every field takes ``is_set``:

    - string: ``eq``, ``ne``, ``in``, ``contains``, ``starts_with`` (any case); a sequence
      (a ``dna_sequence``, ``rna_sequence`` or ``protein_sequence``, its field's ``format``)
      also ``motif`` (ADR 0175): its bases or residues in IUPAC codes, as ``GAATTY``, each
      matching a residue it certainly is (Y matches C, T and Y; a record's N only N), found
      on a duplex's other strand as its reverse complement, and across a circle's origin, as
      the record's strands and topology say
    - text: ``contains``, ``matches`` (its words: ``"kinase -fragment"``, ``"\"active site\""``)
    - enum, reference: ``eq``, ``ne``, ``in`` (references by ID or HRID)
    - int, float, quantity, date, datetime: ``eq``, ``ne``, ``in``, ``lt``, ``lte``, ``gt``,
      ``gte`` (quantities in the field's unit, or in another by its UCUM code, as
      ``{"value": 50, "unit": "ku"}`` for 50 kDa)
    - bool: ``eq``; file: ``eq``, ``ne``; list: ``has``

    ``ne`` matches entities without a value too. Every entity also has ``hrid``, ``type``,
    ``owner_project``, ``created_by``, ``created_at``, ``updated_at`` and ``archived_at``,
    and ``made``, how it was made (ADR 0106): ``has`` an object of ``software``,
    ``version``, ``kind`` (``experimental``, ``computational``) and ``by`` (``iki``, Iki's
    record of its run; ``source``, an imported record's word), all matching one making,
    as ``{"software": "AlphaFold", "by": "iki"}``; ``is_set``, made in any way it records.
    A state field (ADR 0125) is searched as an enum of its states, by name.
    ``upstream`` and ``downstream`` (ADR 0123) take ``of``: what an entity (by ID or
    HRID) was derived from, or what was derived from it, through references and runs, as
    ``{"field": "downstream", "op": "of", "value": "TUB-000001"}``, or with a ``depth``
    and ``edges``: ``{"entity": "TUB-000001", "depth": 5, "edges": ["reference"]}``; and
    ``is_set``, whether anything you can read is that way.
    ``review_required`` finds records with an open rule review. ``breaks`` finds records
    that break a rule added or changed since the save, including rules a bundle brought.
    Both take a rule name with ``eq``, ``ne`` and ``in``, or ``is_set`` for any rule.
    Each result's ``holds`` and ``breaches`` say which, and why. The earlier filter
    spelling ``held`` remains available, including on a type with a field named
    ``review_required``.
    A search may run for 15 seconds: conditions on indexed fields keep it fast.
    """
    me = caller(request)
    wanted = search.Search(
        type=payload.type,
        exact_type=payload.exact_type,
        project=payload.project,
        archived=payload.archived,
        q=payload.q,
        collection=payload.collection,
        run=payload.run,
        where=payload.where.model_dump(by_alias=True, exclude_unset=True)
        if payload.where
        else None,
        **order(payload.sort),
    )
    with (
        _searching(
            wanted,
            consistent=True,
            indexed_joins=search.indexed_page_joins(wanted.project, wanted.q),
        ),
        access.projects_read_now(me),
    ):
        if payload.project:
            project(me, payload.project)
        rows, cursor = search.result_page(me, wanted, payload.cursor, payload.limit)
        return {"items": _search_out(me, rows, wanted), "next_cursor": cursor}


#: How many records a search's download reads at a time: one keyset page (ADR 0175).
EXPORT_PAGE = 500


class SearchCsvParams(Schema):
    type: list[str] = Field(
        default_factory=list,
        max_length=MAX_TYPES,
        description="Only these types and their subtypes: repeat it for several. With one, "
        "``where`` and ``columns`` may name its fields; with several, only those every entity "
        "has.",
    )
    exact_type: bool = Field(False, description="Only the types themselves, not subtypes.")
    project: UUID | None = Field(None, description="Entities that belong to this project.")
    archived: bool | None = None
    q: str | None = Field(
        None, max_length=200, description="Text in their HRID, title or numbered notebook document."
    )
    collection: str | None = Field(
        None, max_length=100, description="Members of this collection: its ID or HRID."
    )
    run: str | None = Field(
        None, max_length=100, description="What this run wrote: its ID or HRID."
    )
    where: str | None = Field(
        None,
        max_length=20_000,
        description="Conditions on the type's fields, as JSON: what `POST /entities/search` "
        "takes as `where`.",
    )
    sort: Sort = Field(default_factory=list)
    columns: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="The columns, in order, by name: the type's fields, and `hrid`, `type`, "
        "`title`, `project`, `updated_at`, `revision` and `id` (and a request's `asked_by` "
        "and `sent_to`). Defaults to the grid columns. Every row ends with "
        "`updated_at`, `revision` and `id`.",
    )


_CSV_OUT = {"responses": {200: {"description": "As CSV", "content": {"text/csv": {}}}}}


@router.get("/entities/search.csv", summary="Download a search's results", openapi_extra=_CSV_OUT)
def search_csv(request: HttpRequest, params: Query[SearchCsvParams]) -> StreamingHttpResponse:
    """Every entity you can read that the search finds, as CSV: what ``POST
    /entities/search`` finds with the same filters, in its order, with the grid's columns
    (ADR 0175). Values are as the grid shows them, as you can read them: a reference by
    its HRID, a person by name, a state by its label; numbers in full, a quantity's unit
    in its column's heading, times in ISO 8601 (UTC). Each row ends with when the record
    last changed, its revision and its UUID: each page is read at one moment, so a row's
    values are those of that revision, whatever's edited while it's read.

    It's written a page at a time as it's read, so a large result starts at once. Each
    page may run for 15 seconds; one that runs out ends the file with a row saying so. No
    cell starts as a formula would (OWASP's CSV injection guidance): one that would starts
    with a quote. Each download is in the audit log (``search.exported``) before its
    first row is sent."""
    me = caller(request)
    place = project(me, params.project) if params.project else None
    where = _where_of(params.where)
    wanted = search.Search(
        **typed(params.type),
        exact_type=params.exact_type,
        project=params.project,
        archived=params.archived,
        q=params.q,
        collection=params.collection,
        run=params.run,
        where=where,
        **order(params.sort),
    )
    one = params.type[0] if len(params.type) == 1 else None
    entity_type = registry.types().get(one) if one else None
    of_type = entity_type if entity_type is not None and one != "iki/core.Entity" else None
    # Each page is read in one snapshot (ADR 0207): a row's values are those of the revision
    # and time it ends with, whatever's committed while the page is read.
    with _searching(parameters=True, consistent=True):
        found = search.queryset(me, wanted, paging=True)
        try:
            table = search_exports.columns(
                _type_out(of_type) if of_type is not None else None,
                params.columns,
                projects=place is None,
                amendments=not params.columns
                and found.filter(type__in=subtypes(notebooks.ENTRY)).exists(),
            )
        except search_exports.NoColumn as error:
            raise search.SearchError([(f"#/columns/{error.index}", str(error))]) from error
        rows, cursor = search.page(found, wanted, None, EXPORT_PAGE)
        first = _table_rows(me, rows)
    name = _download_name(place, of_type)
    with transaction.atomic():
        audit.record(
            "search.exported",
            actor=me,
            project=place,
            data={
                "format": "csv",
                "file": name,
                "search": {**params.model_dump(mode="json", exclude={"columns"}), "where": where},
                "columns": [c.key for c in table],
            },
        )

    def chunks() -> Iterator[str]:
        nonlocal cursor
        yield from csvs.lines([[c.heading for c in table]])
        yield "".join(csvs.lines([c.cell(r) for c in table] for r in first))
        while cursor is not None:
            try:
                with search.time_limit(consistent=True):
                    # A new snapshot must resolve the reader's projects again.
                    fresh = search.queryset(me, wanted, paging=True)
                    more, cursor = search.page(fresh, wanted, cursor, EXPORT_PAGE)
                    got = _table_rows(me, more)
            except search.SearchError as error:
                # The collection or run may no longer be readable.
                yield from csvs.lines([[f"The download stopped here: {error.errors[0][1]}"]])
                return
            except search.TooSlow as error:
                stopped = error.detail or "a page of it took too long to read."
                yield from csvs.lines([[f"The download stopped here: {stopped}"]])
                return
            yield "".join(csvs.lines([c.cell(r) for c in table] for r in got))

    return csvs.streamed(request, chunks(), name)


def _where_of(text: str | None) -> dict[str, Any] | None:
    """A download's ``where``, as JSON, as a search takes it."""
    if text is None or not text.strip():
        return None
    try:
        data = json.loads(text)
        condition = Condition.model_validate(data)
    except ValueError as error:
        errors = (
            [
                {"parameter": "/".join(["where", *map(str, e["loc"])]), "detail": e["msg"]}
                for e in error.errors()
            ]
            if isinstance(error, ValidationError)
            else [{"parameter": "where", "detail": "must be a condition, as JSON."}]
        )
        raise Problem(
            422, "Some fields are invalid.", code="validation_failed", errors=errors
        ) from error
    dumped: dict[str, Any] = condition.model_dump(by_alias=True, exclude_unset=True)
    return dumped


#: What a download's name may not hold: path separators, and what some systems refuse.
_NOT_IN_A_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _download_name(place: Any, entity_type: EntityType | None) -> str:  # noqa: ANN401 - a Project
    """``Kinase Atlas Proteins.csv``: the project's name, then what it lists."""
    what = (
        (entity_type.label_plural or f"{entity_type.label or entity_type.name}s")
        if entity_type is not None
        else "Entities"
    )
    words = f"{place.name} {what}" if place is not None else what
    return " ".join(_NOT_IN_A_NAME.sub("_", words).split())[:150] + ".csv"


def _table_rows(user: User, entities: list[Entity]) -> list[dict[str, Any]]:
    """A page of records as a search's download reads them (``search_exports.Row``): their
    values, what those refer to as the reader can read it, and their own columns."""
    values = services.current_values_of(entities)
    referenced = PageReferences(user, entities, values)
    asked = requests.summaries(user, entities)
    belongs = _projects_of(user, entities)
    amendments = notebook_amendments.chains(user, entities)
    types = registry.types()
    out = []
    for entity in entities:
        fields = shape(entity.type).current_fields
        shown = {
            n: notebook_document.value(
                entity.type, n, to_json(fields[n], v, readable_refs=referenced.refs)
            )
            for n, v in values[entity.pk].items()
        }
        kind = types.get(entity.type)
        out.append(
            {
                "id": entity.pk,
                "hrid": entity.hrid,
                "type_label": (kind.label or kind.name) if kind is not None else entity.type,
                "title": resolve.title(entity, shown),
                # Each project it's in that the reader can read, as the grid's column (ADR 0176).
                "project": "; ".join(p.name for p in belongs.get(entity.pk, [])),
                "updated_at": entity.updated_at,
                "revision": entity.revision,
                "values": shown,
                **referenced.for_record(entity),
                "request": asked.get(entity.pk),
                "amendment_chain": amendments.get(entity.pk),
            }
        )
    return out


@contextmanager
def _searching(
    wanted: search.Search | None = None,
    *,
    parameters: bool = False,
    indexed_joins: bool = False,
    consistent: bool = False,
) -> Iterator[None]:
    """Only read-only pages request a snapshot. Other searches can save results."""
    try:
        with search.time_limit(indexed_joins=indexed_joins, consistent=consistent):
            yield
    except search.SearchError as error:
        raise Problem(
            422,
            "Some fields are invalid." if parameters else "This search is invalid.",
            code="validation_failed",
            errors=[
                {"parameter": pointer.removeprefix("#/"), "detail": detail}
                if parameters
                else {"pointer": pointer, "detail": detail}
                for pointer, detail in error.errors
            ],
        ) from error
    except search.TooSlow as error:
        if not error.detail and wanted and (term := (wanted.q or "").strip()):
            narrow_by = "term" if wanted.project or len(term) < 3 else "project"
            raise Problem(
                422, code="search_too_broad", extensions={"narrow_by": narrow_by}
            ) from error
        raise Problem(
            422,
            error.detail
            or "This search took too long. Narrow it with conditions on indexed fields, or "
            "sort by an indexed field.",
            code="search_too_slow",
        ) from error


#: More entities than one value of a unique field has across the projects a person reads.


class LookupParams(PageParams):
    type: list[str] = Field(
        min_length=1,
        max_length=MAX_TYPES,
        description="The entity types, such as `iki/protein.Protein`, each with its subtypes: "
        "repeat it for several.",
    )
    field: str = Field(description="A unique field of each type, such as `lims_id`.")
    value: str = Field(min_length=1, max_length=600)
    project: UUID | None = Field(None, description="Only entities that belong to this project.")


@router.get("/entities/lookup", response=Page[EntityOut], summary="Entities by an external ID")
def lookup_entities(request: HttpRequest, params: Query[LookupParams]) -> dict[str, Any]:
    """The entities you can read of ``type`` (or a subtype) whose unique ``field`` is
    ``value``, such as the record's ID in a LIMS (ADR 0082). Each project has at most one of
    its own, so with ``project`` you get its own and any linked into it. Oldest first."""
    me = caller(request)
    field, project_id = params.field, params.project
    matching = Q(pk__in=[])
    for type_name in params.type:
        if type_name not in _types():
            raise Problem(404, f"There’s no entity type {type_name}.")
        form = shape(type_name)
        spec = form.fields().get(field)
        if spec is None or not spec.unique:
            raise Problem(
                422,
                f"`{field}` isn’t a unique field of {type_name}.",
                code="validation_failed",
                errors=[{"parameter": "field", "detail": "isn't a unique field of the type."}],
            )
        rows = unique.holders(unique.key(form.part_of(field).model, field), params.value)
        # A unique registry fact is its entries' (ADR 0115): their records are what's found.
        matching |= (Q(pk__in=rows) | Q(entry__in=rows)) & Q(type__in=subtypes(type_name))
    if project_id is not None:
        project(me, project_id)
    entities = access.visible(me).filter(matching)
    if project_id is not None:
        entities = entities.filter(links__project_id=project_id)
    found = page_by(entities.select_related("created_by"), params, by=("created_at", "pk"))
    return {**found, "items": _out(me, found["items"])}


class TypeCountOut(Schema):
    type: str = Field(description="The type, qualified, such as `iki/dna.Plasmid`.")
    label: str = Field(description="What the type calls one of its records, such as Plasmid.")
    count: int | None = Field(
        description="How many current records of it you can read. Null when counting would "
        "be slow: then every type that can have records is listed, uncounted."
    )


class CountsOut(Schema):
    types: list[TypeCountOut] = Field(
        description="Each type you can read current records of, by label: the type itself, "
        "not its parents, which count nothing of their own."
    )
    total: int | None = Field(description="Every current record you can read. Null as `count`.")


@router.get("/entities/counts", response=CountsOut, summary="How many records you can read")
def count_entities(request: HttpRequest, project: UUID | None = None) -> dict[str, Any]:
    """How many current records of each type you can read, by the rules that read one: a
    record in a project you aren't in counts for nothing (ADR 0176). With ``project``, only
    those in it, its own and those linked into it.

    It's one grouped query. When Postgres expects it to read more than a million records,
    nothing is counted, and every type that can have records is listed with a null count:
    a count is left out rather than made slow, or estimated."""
    me = caller(request)
    if project is not None:
        common.project(me, project)
    return record_counts(me, project)


def record_counts(me: User, project_id: UUID | None) -> dict[str, Any]:
    found = counts.by_type(me, project_id)
    types = _types()
    if found is None:
        listed = sorted(
            ((n, t) for n, t in types.items() if not t.abstract),
            key=lambda pair: ((pair[1].label or pair[1].name).lower(), pair[0]),
        )
        return {
            "types": [{"type": n, "label": t.label or t.name, "count": None} for n, t in listed],
            "total": None,
        }
    rows = [
        {
            "type": name,
            "label": (types[name].label or types[name].name) if name in types else name,
            "count": n,
        }
        for name, n in found.items()
    ]
    return {
        "types": sorted(rows, key=lambda r: (r["label"].lower(), r["type"])),
        "total": sum(found.values()),
    }


@router.get(
    "/entities/{ref}",
    response={200: EntityOut, 304: None},
    summary="An entity, by ID or HRID",
    openapi_extra=preconditions.reads(),
)
def get_entity(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    project: UUID | None = None,
    if_none_match: HeaderEx[str | None, P(alias="If-None-Match")] = None,
) -> Any:  # noqa: ANN401 - the entity, or 304
    """Send ``If-None-Match`` with the ETag you have to get 304 if it hasn't changed.

    A registry entry's HRID or ID names a project's record of it (ADR 0115): give
    ``project`` to say whose, when you read more than one."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    # A draw guard, registry entry or hold review can change what a reader sees without
    # changing the record's write ETag.
    if (
        if_none_match is not None
        and _etag(entity) in _etags(if_none_match)
        and entity.entry_id is None
        and not entity.locked
        and not eligibility.draw_guards(entity.type)
        and not eligibility.purpose_roles(entity.type)
        and not RuleHold.objects.filter(entity=entity).exists()
    ):
        unchanged = HttpResponse(status=304)  # no body, as RFC 9110 says
        unchanged["ETag"] = _etag(entity)
        return unchanged
    read = _one(me, entity, response)
    if entity.entry_id is not None or read["holds"]:
        response["Cache-Control"] = "no-store"
    return read


def _etags(header: str) -> set[str]:
    return {tag.strip().removeprefix("W/") for tag in header.split(",")}


# --- Changing ------------------------------------------------------------------------------------


def _invalid(error: Invalid) -> Problem:
    """A 422 for invalid values: each field's problems, and each broken rule's (ADR 0127)
    on its own, naming the rule and whether a reason would save it anyway."""
    from iki_server.amounts.services import Wrong
    from iki_server.entities import notebook_corrections
    from iki_server.storage.services import Wrong as Unplaced

    if isinstance(error, notebook_corrections.ReasonRequired):
        return Problem(
            422,
            "Give a reason for this notebook change.",
            code="notebook_reason_required",
            errors=[{"pointer": "#/reason", "detail": " ".join(error.errors["reason"])}],
            extensions={"causes": error.causes},
        )
    if isinstance(error, states.CorrectionReason):
        return Problem(
            422,
            "Correcting this record needs a reason.",
            errors=[{"pointer": "#/reason", "detail": " ".join(error.errors["reason"])}],
        )
    if isinstance(error, Wrong | Unplaced):
        # Where in the request (ADR 0139, ADR 0180): its amount, an aliquot's values, a move.
        return Problem(
            422,
            "The amount can't change so."
            if "amount" in error.errors
            else "That can't be done as asked."
            if isinstance(error, Unplaced)
            else "Some values are invalid.",
            extensions={"date_rules": error.date_rules}
            if isinstance(error, Wrong) and error.date_rules
            else None,
            errors=[
                {"pointer": f"#/{name}" if name else "#", "detail": " ".join(messages)}
                for name, messages in error.errors.items()
            ],
        )
    from_rules: dict[str, list[str]] = defaultdict(list)
    errors: list[dict[str, Any]] = []
    for b in getattr(error, "broken", ()):
        for name in b.fields or ("",):
            from_rules[name].append(b.message)
            errors.append(
                {
                    "pointer": f"#/values/{name}" if name else "#/values",
                    "detail": b.message,
                    **({"date_rule": b.date_rule} if b.date_rule is not None else {}),
                    "rule": b.rule.key,
                    "hold": b.held,
                }
            )
    plain = []
    for name, messages in error.errors.items():
        rest = list(messages)
        for message in from_rules.get(name, ()):
            if message in rest:
                rest.remove(message)
        if not rest:
            continue
        pointer = "#/type" if name == "type" else f"#/values/{name}" if name else "#/values"
        plain.append({"pointer": pointer, "detail": " ".join(rest)})
    if isinstance(error, checking.Held):
        return Problem(
            422,
            "These values break rules that ask for review. To save them anyway, say why in "
            "`hold_reason`: the record is saved, and needs review.",
            code="hold_reason_required",
            errors=plain + errors,
        )
    return Problem(422, "Some values are invalid.", errors=plain + errors)


@router.post(
    "/entities",
    response={201: CreatedOut, 200: CreatedOut},
    summary="Create an entity",
)
def create_entity(request: HttpRequest, payload: EntityIn, response: HttpResponse) -> Any:  # noqa: ANN401
    """For a type with an identity, this registers it in the project's registry (ADR
    0115): a new registry entry (201, ``registered``), or the one there is, whoever
    registered it (201), of which the project gets its own record. If the project has a
    record of it already, that's returned as it is (200, ``reused``). Values of the entry's
    that it has already are kept; a fact given with another value is refused. With a
    folder, it's filed there in the same transaction."""
    me = caller(request)
    target = project(me, payload.project, access.edit_action(payload.type))
    if payload.step is not None or payload.send_to is not None:
        return _send_from_step(me, target, payload, response)
    try:
        with transaction.atomic():
            if payload.folder is not None:
                # The folder lock first, as every filing takes it before the records' rows.
                target = folders.lock_for_edit(me, target)
                folders.get(target, payload.folder)
            saved = services.create(
                me,
                payload.type,
                target,
                notebook_document.stored_values(payload.type, payload.values),
                reason=payload.reason,
                hold_reason=payload.hold_reason or "",
                amount=payload.amount.model_dump(mode="json") if payload.amount else None,
            )
            if payload.folder is not None:
                folders.change_placements(me, target, [saved.entity.pk], None, payload.folder)
    except Invalid as error:
        raise _invalid(error) from None
    return _created(me, saved, response)


def _send_from_step(me: User, target: Project, payload: EntityIn, response: HttpResponse) -> Any:  # noqa: ANN401 - a Status
    """A request made from a notebook step and sent to its service in one transaction,
    once per the step's key (ADR 0335)."""
    from iki_server.api.notebook_steps import step_of
    from iki_server.entities import notebook_steps
    from iki_server.org.services import Refused

    wrong: dict[str, list[str]] = {}
    if payload.step is None:
        wrong["step"] = [
            "is required with `send_to`: a request is made and sent at once only "
            "from a notebook step."
        ]
    if payload.send_to is None:
        wrong["send_to"] = ["is required with `step`: say which service to send it to."]
    if requests.spec_of(payload.type) is None:
        wrong["type"] = ["isn't a request type: only a request is sent from a step."]
    if payload.folder is not None:
        wrong["folder"] = ["can't be given with `step`: file the request from its page."]
    if wrong:
        raise _top_level(wrong)
    assert payload.step is not None and payload.send_to is not None  # noqa: S101 - checked
    service = Project.objects.select_related("team", "registry").filter(pk=payload.send_to).first()

    def make() -> Entity:
        if service is None:
            raise requests.NoSuchService("")
        saved = services.create(
            me,
            payload.type,
            target,
            payload.values,
            reason=payload.reason,
            hold_reason=payload.hold_reason or "",
        )
        made = Entity.objects.get(pk=saved.entity.pk)
        requests.submit(me, made, service, expected_revision=made.revision, reason=payload.reason)
        return made

    try:
        made = notebook_steps.send(me, step_of(me, payload.step), target.pk, make)
    except Invalid as error:
        # The step's problems are the step's; the rest are the request's values'.
        if any(k.split("/")[0] == "step" for k in error.errors):
            raise _top_level(error.errors) from None
        raise _invalid(error) from None
    except requests.NoSuchService:
        found = registry.types().get(payload.type)
        label = (found.label_plural if found else "") or "requests"
        raise Problem(404, requests.not_a_service(target, label)) from None
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except Refused as refused:
        raise Problem(409, str(refused), code="refused") from None
    entity = Entity.objects.select_related("created_by").get(pk=made.pk)
    out = {**_one(me, entity, response), "reused": False, "registered": False}
    response["Location"] = f"/api/v1/entities/{entity.pk}"
    return Status(201, out)


def _top_level(errors: dict[str, list[str]]) -> Problem:
    return Problem(
        422,
        "Some values are invalid.",
        errors=[{"pointer": f"#/{k}", "detail": " ".join(v)} for k, v in errors.items()],
    )


def _created(me: User, saved: services.Saved, response: HttpResponse) -> Any:  # noqa: ANN401
    entity = Entity.objects.select_related("created_by").get(pk=saved.entity.pk)
    out = {**_one(me, entity, response), "reused": saved.reused, "registered": saved.registered}
    response["Location"] = f"/api/v1/entities/{entity.pk}"
    return Status(200 if saved.reused else 201, out)


def _stale(entity: Entity, read: int, current: int) -> Problem:
    """412 for a record that moved on from revision ``read``, naming its send to a service
    when a send moved it (ADR 0305): no one else edited it, so "someone changed it" alone
    wouldn't say why."""
    return preconditions.stale_revision(current, requests.sent_since(entity, read))


@router.patch(
    "/entities/{ref}",
    response=EntityOut,
    summary="Change, archive or restore",
    openapi_extra=preconditions.changes(),
)
def patch_entity(
    request: HttpRequest,
    ref: str,
    payload: EntityPatch,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Send only the values to change and the ETag you read. If `can.correct` is true,
    changing a value requires a reason. Each locking state returns to its declared `on_edit`
    destination, and the return and edit revisions commit together (ADR 0179).
    To restore an archived entity and change it, send both: it's restored first."""
    me = caller(request)
    entity = resolve.find(me, ref)
    owner = services.owner_of(entity)
    if payload.archived is not None or not access.can_edit(me, entity):
        # A request's service changes only its own fields (ADR 0132): archiving is the
        # asking project's.
        require(me, access.edit_action(entity.type), owner)
    expected = preconditions.expected(if_match)
    try:
        with transaction.atomic():
            # Locked for the whole request, so its steps can't interleave with another's.
            locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
            if locked.revision != expected:
                raise services.Stale(locked.revision)
            if payload.archived is False:
                services.set_archived(me, locked, False, reason=payload.reason)
            if payload.values:
                services.update(
                    me,
                    locked,
                    notebook_document.stored_values(locked.type, payload.values),
                    expected_revision=_current(locked),
                    allow_correction=True,
                    reason=payload.reason,
                    hold_reason=payload.hold_reason or "",
                )
            if payload.archived is True:
                services.set_archived(me, locked, True, reason=payload.reason)
    except services.ClearReasonRequired as error:
        raise Problem(
            422,
            "Clearing this flag needs a reason.",
            code="clear_reason_required",
            errors=[{"pointer": "#/reason", "detail": " ".join(error.errors["reason"])}],
        ) from None
    except states.GuardRefused as refused:
        raise Problem(
            409,
            str(refused),
            code="guard_refused",
            extensions={
                "guard": refused.guard,
                **({"date_rules": refused.date_rules} if refused.date_rules else {}),
            },
        ) from None
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except services.Stale as stale:
        raise _stale(entity, expected, stale.current) from None
    except Invalid as error:
        raise _invalid(error) from None
    return _one(me, resolve.find(me, str(entity.pk)), response)


def _current(entity: Entity) -> int:
    return Entity.objects.values_list("revision", flat=True).get(pk=entity.pk)


@router.post(
    "/entities/{ref}/states/{field}",
    response=EntityOut,
    summary="Set one of a record's state fields",
    openapi_extra=preconditions.changes(),
)
def set_entity_state(
    request: HttpRequest,
    ref: str,
    field: str,
    payload: StateIn,
    response: HttpResponse,
    project: UUID | None = None,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Sets one of the record's state fields (ADR 0125) to one of its states, from any other,
    as a revision of its own, with your reason. It needs one of the state's lab roles in the
    record's project (ADR 0116): `can.states` lists each state with whether you may and why
    not. A state that locks the record may declare a return on a reasoned edit (ADR 0179).
    State fields stay settable. A state that needs electronic signatures
    (ADR 0126) is set only by them, in the web app: this answers 409 `signatures_required`
    for it, including a declared return for correction. Send If-Match with the ETag you read."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    expected = preconditions.expected(if_match)
    try:
        states.set_state(
            me, entity, field, payload.state, expected_revision=expected, reason=payload.reason
        )
    except states.NeedsSignatures as signed:
        raise Problem(409, str(signed), code="signatures_required") from None
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except states.GuardRefused as refused:
        raise Problem(
            409,
            str(refused),
            code="guard_refused",
            extensions={
                "guard": refused.guard,
                **({"date_rules": refused.date_rules} if refused.date_rules else {}),
            },
        ) from None
    except services.Stale as stale:
        raise _stale(entity, expected, stale.current) from None
    except Invalid as error:
        if getattr(error, "broken", ()):
            # It breaks the type's rules (ADR 0127): each named, as for a save.
            found = _invalid(error)
            if isinstance(error, checking.Held):
                found.detail = (
                    "It breaks rules that ask for review. To set it anyway, say why in "
                    "`reason`: the record then needs review."
                )
            raise found from None
        raise Problem(
            422,
            "Setting that state needs more.",
            errors=[
                {"pointer": f"#/{key}", "detail": " ".join(messages)}
                for key, messages in error.errors.items()
            ],
        ) from None
    return _one(me, resolve.find(me, str(entity.pk)), response)


@router.post(
    "/entities/{ref}/hold",
    response=EntityOut,
    summary="Put a record on hold",
    openapi_extra=preconditions.changes(),
)
def hold_entity(
    request: HttpRequest,
    ref: str,
    payload: HoldIn,
    response: HttpResponse,
    project: UUID | None = None,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Puts a record of a type that can be held (ADR 0321) on hold, with your reason, as a
    revision of its own: it can't then be drawn from, transferred, split or booked, as its
    type's hold says, until someone it lets lift the hold does. It needs one of its type's
    `set_by` lab roles in the record's project: `can.hold` says whether you may, and as
    which roles. Hold more than one of them, and say which you're acting as in `role`
    (422 `hold_role_required` otherwise). A record on hold already answers 409
    `already_on_hold`. Its states, values and reviews go on as before. Send If-Match with
    the ETag you read."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    expected = preconditions.expected(if_match)
    try:
        put_on_hold(
            me, entity, payload.reason, expected_revision=expected, role=payload.role or None
        )
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except services.Stale as stale:
        raise _stale(entity, expected, stale.current) from None
    except RoleNeeded as error:
        raise Problem(
            422,
            "Say which role you're holding it as.",
            code="hold_role_required",
            errors=[{"pointer": "#/role", "detail": " ".join(error.errors["role"])}],
        ) from None
    except Invalid as error:
        raise _hold_invalid(error) from None
    return _one(me, resolve.find(me, str(entity.pk)), response)


@router.post(
    "/entities/{ref}/hold/lift",
    response=EntityOut,
    summary="Lift a record's hold",
    openapi_extra=preconditions.changes(),
)
def lift_entity_hold(
    request: HttpRequest,
    ref: str,
    payload: LiftIn,
    response: HttpResponse,
    project: UUID | None = None,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Lifts a record's hold (ADR 0321), with your reason, as a revision of its own. It
    needs a lab role in the record's project that lifts a hold set as the one it was, as
    its type says: QA's hold, say, only by QA. `can.hold.lift` says whether you may, and
    `hold.lifted_by` who does. A record that isn't on hold answers 409 `not_on_hold`.
    Lifting it changes nothing else. Send If-Match with the ETag you read."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    expected = preconditions.expected(if_match)
    try:
        lift_hold(me, entity, payload.reason, expected_revision=expected)
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except services.Stale as stale:
        raise _stale(entity, expected, stale.current) from None
    except Invalid as error:
        raise _hold_invalid(error) from None
    return _one(me, resolve.find(me, str(entity.pk)), response)


def _hold_invalid(error: Invalid) -> Problem:
    """A hold, or its lifting, refused for what was sent, or a rule it breaks."""
    if getattr(error, "broken", ()):
        return _invalid(error)
    return Problem(
        422,
        "Some of what was sent is invalid.",
        errors=[
            {"pointer": f"#/{key}", "detail": " ".join(messages)}
            for key, messages in error.errors.items()
        ],
    )


@router.post(
    "/entities/{ref}/holds/{hold_id}/review",
    response=EntityOut,
    summary="Review a record that broke a rule",
    openapi_extra=preconditions.changes(),
)
def review_hold(
    request: HttpRequest,
    ref: str,
    hold_id: UUID,
    payload: HoldReviewIn,
    response: HttpResponse,
    if_match: IfMatch = None,
    project: UUID | None = None,
) -> dict[str, Any]:
    """Records the review of a record that broke a rule asking for review (ADR 0127), with
    why it may stand. Send the record's `ETag` as `If-Match` and the review's
    `review_version` from the same read. If the record, its review or the deployed rule
    changed, it answers 412 and you need to read it again. It takes a person with one of the
    rule's lab roles in the record's project, other than whoever saved the values that broke
    it: `holds[].can_review` says whether you may."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    expected = preconditions.expected(if_match)
    try:
        holds.review(
            me,
            entity,
            hold_id,
            payload.reason,
            expected_revision=expected,
            expected_version=payload.review_version,
        )
    except RuleHold.DoesNotExist:
        raise Problem(404, "It has no such rule review.") from None
    except PermissionDenied as denied:
        raise Problem(403, str(denied)) from None
    except holds.ReviewChanged as changed:
        raise preconditions.stale(
            changed.current,
            "The record, its review or its rules changed. Read the record again before reviewing.",
        ) from None
    except Invalid as error:
        raise Problem(
            422,
            "Reviewing it needs a reason.",
            errors=[
                {"pointer": f"#/{key}", "detail": " ".join(messages)}
                for key, messages in error.errors.items()
            ],
        ) from None
    return _one(me, resolve.find(me, str(entity.pk)), response)


# --- History -------------------------------------------------------------------------------------


class TrailFilter(Schema):
    """What a record's audit trail is narrowed to (ADR 0176): the revisions a person made,
    or that set a field. Both together find those that did both."""

    person: UUID | None = Field(None, description="Only the revisions this person made.")
    field: str | None = Field(
        None, max_length=63, description="Only the revisions that set this field, by its name."
    )

    def applied(
        self, revisions: QuerySet[Revision], names: FieldNames, *, disclosed: Q | None = None
    ) -> QuerySet[Revision]:
        """``revisions``, narrowed. A person is matched only among those ``disclosed``
        says who made, so narrowing by them tells no more than reading each would."""
        if self.field:
            revisions = revisions.filter(names.setting(self.field))
        if self.person:
            revisions = revisions.filter(user_id=self.person)
            if disclosed is not None:
                revisions = revisions.filter(disclosed)
        return revisions


@router.get(
    "/entities/{ref}/revisions",
    response=Page[RevisionOut],
    summary="An entity's revisions",
    by_alias=True,
)
def list_entity_revisions(
    request: HttpRequest,
    ref: str,
    params: Query[PageParams],
    trail: Query[TrailFilter],
    project: UUID | None = None,
) -> dict[str, Any]:
    """Newest first: who changed what, how, when and why. ``project`` says whose record of a
    registry entry, as for reading it. ``person`` and ``field`` narrow it to the revisions
    a person made, or that set a field, as its audit trail's filters do (ADR 0176)."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    names = FieldNames.for_type(entity.type)
    revisions = trail.applied(Revision.objects.filter(entity=entity), names).select_related(
        "user", "agent"
    )
    result = page(revisions, params, key="number", newest_first=True)
    made = _runs_of(me, result["items"])
    imports = _imports_of(me, result["items"])
    states = revision_states(result["items"], {entity.type: names})
    held = _holds_opened(me, entity, result["items"])
    submitted = _submissions(me, result["items"])
    readable = readable_owners(me, [entity])
    result["items"] = [
        {
            **_revision(
                r,
                made,
                imports,
                names=names,
                entity=entity,
                projects=readable,
                states=states,
                submitted=submitted.get(r.pk),
            ),
            "holds": held.get(r.number, []),
        }
        for r in result["items"]
    ]
    return result


class ChangedOut(Schema):
    id: UUID
    hrid: str
    title: str = Field(description="What it's called: its type's display title, or its HRID.")
    type: str
    archived: bool


class ProjectChangeOut(RevisionOut):
    entity: ChangedOut = Field(description="The record it changed.")


@router.get(
    "/projects/{project_id}/changes",
    response=Page[ProjectChangeOut],
    summary="A project's latest changes",
    by_alias=True,
)
def project_changes(
    request: HttpRequest,
    project_id: UUID,
    params: Query[PageParams],
) -> dict[str, Any]:
    """Newest first: the latest revisions of the records in the project (its own, and those
    linked into it) that you can read, as its Entities tab lists them, each with the record
    it changed. Its records' own revisions: a registry entry's curation is on the entry's
    history (ADR 0115). Takes a role in the project. The full trail of each is the record's
    ``/revisions``."""
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_READ)
    return recent_project_changes(me, found.pk, params)


def recent_project_changes(me: User, project_id: UUID, params: PageParams) -> dict[str, Any]:
    # Membership today includes records shared into the project. Expose the project
    # link directly to the revision query and check each candidate's visibility by
    # key before the page cut. The cursor stays the revision UUID, including imports.
    links = ProjectLink.objects.filter(project_id=project_id).values("entity_id")
    visible = access.visible(me).filter(pk=OuterRef("entity_id")).values("pk")[:1]
    changes = Revision.objects.filter(entity_id__in=links).alias(readable=Subquery(visible))
    paged = page(
        changes.filter(readable__isnull=False).select_related("user", "agent", "entity"),
        params,
        newest_first=True,
    )
    revisions = paged["items"]
    entities = list({r.entity_id: r.entity for r in revisions}.values())
    values = services.current_values_of(entities) if entities else {}
    submitted = _submissions(me, revisions)
    made = _runs_of(me, revisions)
    imports = _imports_of(me, revisions)
    by_type = {t: FieldNames.for_type(t) for t in {e.type for e in entities}}
    states = revision_states(revisions, by_type)
    readable = readable_owners(me, entities)
    out = []
    for r in revisions:
        fields = shape(r.entity.type).fields()
        shown = {n: to_json(fields[n], v) for n, v in values.get(r.entity_id, {}).items()}
        out.append(
            {
                **_revision(
                    r,
                    made,
                    imports,
                    names=by_type[r.entity.type],
                    entity=r.entity,
                    projects=readable,
                    states=states,
                    submitted=submitted.get(r.pk),
                ),
                "entity": {
                    "id": r.entity.pk,
                    "hrid": r.entity.hrid,
                    "title": resolve.title(r.entity, shown),
                    "type": r.entity.type,
                    "archived": r.entity.archived_at is not None,
                },
            }
        )
    return {**paged, "items": out}


def _holds_opened(
    user: User, entity: Entity, revisions: list[Revision]
) -> dict[int, list[dict[str, Any]]]:
    """The hold evidence of each revision (ADR 0127), as ``HeldOut``, with the hold's
    review when it is available."""
    numbers = [r.number for r in revisions if r.entity_id == entity.pk]
    if not numbers or entity.registry_id is not None:
        return {}
    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    occurrences = list(
        RuleHoldOccurrence.objects.filter(hold__entity=entity, revision__in=numbers).select_related(
            "hold__reviewed_by", "held_by", "held_agent"
        )
    )
    readable_entries = access.readable_reference_ids(
        user, (o.entry_id for o in occurrences if o.entry_id)
    )
    for occurrence in occurrences:
        hold = occurrence.hold
        out[occurrence.revision].append(
            {
                **_hold_occurrence(occurrence, readable_entries),
                "id": hold.pk,
                "occurrence_id": occurrence.pk,
                "rule": hold.rule,
                "last_revision": hold.last_revision,
                "reviewer": hold.reviewed_by,
                "reviewed_at": hold.reviewed_at,
                "review_reason": hold.review_reason,
            }
        )
    return out


@router.get(
    "/entities/{ref}/revisions/{number}",
    response=RevisionDetailOut,
    summary="An entity as it was at a revision",
    by_alias=True,
)
def get_entity_revision(
    request: HttpRequest,
    ref: str,
    number: int,
    project: UUID | None = None,
    entry_revision: Annotated[int | None, Query(ge=1, le=2147483647)] = None,
) -> dict[str, Any]:
    """``project`` says whose record of a registry entry, as for reading it: a view pins
    its own project's record (ADR 0115). ``entry_revision`` reads a registered record's
    registry fields as a pin recorded them, such as a captured notebook result's;
    otherwise, as its entry was while the revision was the record's latest."""
    me = caller(request)
    entity = resolve.find(me, ref, project)
    revision = (
        Revision.objects.filter(entity=entity, number=number)
        .select_related("user", "agent")
        .first()
    )
    if revision is None:
        raise Problem(404, f"{entity.hrid} has no revision {number}.")
    if entry_revision is not None:
        pinned = (
            services.entries_at([(entity, number, entry_revision)])[0]
            if entity.registry_id is None
            else None
        )
        if (
            pinned is None
            or not Revision.objects.filter(entity_id=pinned[0], number=entry_revision).exists()
        ):
            raise Problem(404, f"{entity.hrid} has no registry entry revision {entry_revision}.")
    # Fields since removed are read back too, as history keeps them (ADR 0035).
    fields = shape(entity.type).fields(removed=True)
    values = services.revision_values(entity, number, fields, entry_revision)
    changes = {n: c for n, c in services.changes(entity, revision).items() if n in fields}
    wanted = ids_in(fields, values)
    for name, (before, after) in changes.items():
        for kind, ids in ids_in(fields, {name: before}).items():
            wanted[kind] |= ids
        for kind, ids in ids_in(fields, {name: after}).items():
            wanted[kind] |= ids
    refs, files = resolve.lookup(me, wanted, projects={entity.owner_project_id})
    shown = {
        n: notebook_document.value(entity.type, n, to_json(fields[n], v, readable_refs=refs))
        for n, v in values.items()
    }
    return {
        **_revision(
            revision,
            _runs_of(me, [revision]),
            _imports_of(me, [revision]),
            names=FieldNames.for_type(entity.type),
            entity=entity,
            projects=readable_owners(me, [entity]),
            submitted=_submissions(me, [revision]).get(revision.pk),
        ),
        "holds": _holds_opened(me, entity, [revision]).get(revision.number, []),
        "title": resolve.title(entity, shown),
        "values": shown,
        "changes": {
            name: {
                "before": notebook_document.value(
                    entity.type, name, to_json(fields[name], before, readable_refs=refs)
                ),
                "after": notebook_document.value(
                    entity.type, name, to_json(fields[name], after, readable_refs=refs)
                ),
            }
            for name, (before, after) in changes.items()
        },
        "refs": _relabelled(
            entity,
            number,
            refs_in(refs, wanted["ref"], entity.owner_project_id),
            ids_in(fields, values)["ref"],
        ),
        "files": {str(i): f for i, f in files.items()},
        "people": _people_out(me, wanted["person"], entity),
        "pinned": _pinned(me, entity.type, shown),
    }


class ExportParams(Schema):
    format: ExportFormat = Field(description="Which file, as its type's `exports` list them.")
    fields: list[str] | None = Field(
        None,
        max_length=500,
        description="An SDF's data: the fields it carries, in order. Every one it can, if "
        "left out (its export's `data`).",
    )
    revision: int | None = Field(
        None, ge=1, description="Which revision, as it was then. Its latest if left out."
    )
    project: UUID | None = Field(
        None, description="Whose record of a registry entry, as for reading it (ADR 0115)."
    )


@router.get(
    "/entities/{ref}/export",
    response={200: None},
    summary="Download it as a file, such as GenBank",
    openapi_extra={
        "responses": {
            200: {
                "description": "The file, as an attachment named for the record.",
                "content": {
                    "chemical/seq-na-genbank": {},
                    "chemical/seq-na-fasta": {},
                    "chemical/seq-aa-fasta": {},
                    "chemical/x-mdl-sdfile": {},
                    "chemical/x-mdl-molfile": {},
                    "text/html": {},
                    "application/json": {},
                    "application/octet-stream": {
                        "description": "A plugin's format, as its media type (ADR 0230)."
                    },
                },
            },
            422: {"description": "Its plugin's writer refused it, or failed (ADR 0230)."},
            503: {"description": "The export sandbox can't take it now: try again."},
        }
    },
)
def export_entity(request: HttpRequest, ref: str, params: Query[ExportParams]) -> HttpResponse:
    """The record as one of the files its type exports (ADR 0171), at its latest revision or
    the one asked for, written from its values then, so a revision is always the same file.
    Anyone who can read it may; each download is in the audit log (``entity.exported``),
    with the file's SHA-256. What the file can't say, such as a feature across a linear
    molecule's ends, is listed in it where the format has a place (GenBank's COMMENT, an
    SDF's ``IKI_NOTES``), and ``Iki-Left-Out`` says how many such notes there are. Many
    records make one file from ``POST /entity-exports`` (ADR 0229).

    A plugin's format is written by its writer in the export sandbox (ADR 0230), and its
    audit event names the plugin's commit and the module's digest. A writer that refuses
    the record (``writer_refused``) or fails (``writer_failed``) is 422, and no file is
    made; a sandbox that's busy or away is 503 (``sandbox_unavailable``) with
    ``Retry-After``."""
    me = caller(request)
    entity = resolve.find(me, ref, params.project)
    try:
        made = exports.export(me, entity, params.format, params.revision, data=params.fields)
    except exports.Unexportable as why:
        status = 422 if why.code in ("writer_refused", "writer_failed") else 404
        raise Problem(status, str(why), code=why.code) from None
    except plugin_writers.SandboxUnavailable as why:
        raise Problem(
            503,
            str(why),
            code="sandbox_unavailable",
            headers={"Retry-After": str(plugin_writers.RETRY_AFTER)},
        ) from None
    response = HttpResponse(made.content, content_type=made.media_type)
    response["Content-Disposition"] = f'attachment; filename="{made.name}"'
    response["Cache-Control"] = "no-store"
    response["Iki-Left-Out"] = str(len(made.left_out))
    return response


def _people_out(me: User, ids: set[Any], entity: Entity) -> dict[str, dict[str, Any]]:
    """The people these IDs name, as a record's ``people`` has them (ADR 0122)."""
    found = people.shown(me, ids, {i: {entity.owner_project_id} for i in ids})
    return {
        str(pk): {"id": p.id, "name": p.name, "email": p.email, "active": p.active}
        for pk, p in found.items()
    }


#: A revision's run, as :func:`_runs_of` finds it: one the reader can't read.
WITHHELD: dict[str, Any] = {}


def _runs_of(me: User, revisions: Iterable[Revision]) -> dict[tuple[Any, int], dict[str, Any]]:
    """The runs that made these revisions, by their entity and number: each as ``RunRefOut``
    if the caller can read it, or :data:`WITHHELD`. A revision a run made with no run
    recorded, as one imported from elsewhere can be, isn't there. A record's revisions are
    its own effects'; a registry entry's (ADR 0115), those of the records it was made
    through."""
    made = [r for r in revisions if r.via == "run"]
    if not made:
        return {}
    ids = {r.entity_id for r in made}
    numbers = {r.number for r in made}
    effects = list(
        RunEffect.objects.filter(
            Q(entity_id__in=ids, revision__in=numbers)
            | Q(entry_id__in=ids, entry_revisions__overlap=list(numbers))
        ).select_related("run")
    )
    readable = set(
        visible_runs(me).filter(pk__in={e.run_id for e in effects}).values_list("pk", flat=True)
    )
    out: dict[tuple[Any, int], dict[str, Any]] = {}
    for e in effects:
        shown = (
            {"id": e.run.pk, "hrid": e.run.hrid, "action": e.run.action}
            if e.run_id in readable
            else WITHHELD
        )
        keys = [(e.entity_id, e.revision), *((e.entry_id, n) for n in e.entry_revisions)]
        for entity, number in keys:
            if number is not None and entity in ids and number in numbers:
                out[(entity, number)] = shown
    return out


def readable_owners(me: User, records: Iterable[Entity]) -> set[UUID]:
    owners = {r.owner_project_id for r in records if r.owner_project_id is not None}
    return set(access.readable_projects(me).filter(pk__in=owners).values_list("pk", flat=True))


def revision_project_id(
    revision: Revision, record: Entity | None, projects: set[Any]
) -> UUID | None:
    """A linked record can be read without its owner project. An entry's change
    belongs to the project that made it, even when seen through another record."""
    project_id = (
        record.owner_project_id
        if record is not None and revision.entity_id == record.pk
        else revision.project_id
    )
    return project_id if project_id in projects else None


def _imports_of(me: User, revisions: Iterable[Revision]) -> dict[UUID, dict[str, Any]]:
    """Where the revisions came from. Only an import's reviewers can follow its link."""
    from iki_server.bundles.models import BundleImport

    ids = {r.bundle_import_id for r in revisions if r.bundle_import_id}
    visible: dict[UUID, bool] = {}
    out = {}
    for made in (
        BundleImport.objects.filter(pk__in=ids)
        .defer("manifest", "signature", "plan", "people_mapping")
        .select_related("project__team")
    ):
        if made.project_id not in visible:
            visible[made.project_id] = permissions.can(me, Action.PROJECT_IMPORT, made.project)
        link = visible[made.project_id]
        out[made.pk] = {
            "source_deployment": made.source_label,
            "bundle_import": made.pk if link else None,
            "import_project_slug": made.project.slug if link else None,
        }
    return out


def _revision(
    revision: Revision,
    runs: dict[tuple[Any, int], dict[str, Any]],
    imports: dict[UUID, dict[str, Any]],
    *,
    names: FieldNames,
    projects: set[Any],
    entity: Entity | None = None,
    states: dict[Any, dict[str, Any]] | None = None,
    submitted: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A revision as ``RevisionOut``. One of ``entity``'s registry entry's, for a reader of
    ``projects``, says who made it and when only if :func:`services.discloses` it. A page's
    revisions pass their ``states``, from :func:`revision_states`, found for all at once."""
    of_entry = entity is not None and revision.entity_id != entity.pk
    if of_entry and not services.discloses(revision, projects):
        return undisclosed(revision, names)
    project_id = revision_project_id(revision, entity, projects)
    return {
        **(imports[revision.bundle_import_id] if revision.bundle_import_id else {}),
        "number": revision.number,
        "kind": revision.kind,
        "entry": of_entry,
        "changed_fields": names.changed(revision),
        "user": revision.user,
        "recorded_user_name": revision.user_name or None,
        "recorded_user_email": revision.user_email or None,
        "project_id": project_id,
        "recorded_project_name": (revision.project_name or None) if project_id else None,
        "via": revision.via,
        "client": revision.client,
        "agent": agent_out(revision.agent),
        "run": (run := runs.get((revision.entity_id, revision.number))) or None,
        "run_withheld": run is WITHHELD,
        "reason": revision.reason,
        "date_rules": revision.date_rules,
        "state": (states if states is not None else revision_states([revision])).get(revision.pk),
        "submitted": submitted,
        "created_at": revision.created_at,
    }


def _submissions(me: User, revisions: Iterable[Revision]) -> dict[Any, dict[str, Any]]:
    """Identity values as submitted on first creation, with their references as readers see them."""
    found = {r.pk: (r.entity_id, r.submitted) for r in revisions if r.submitted}
    if not found:
        return {}
    types = dict(
        Entity.objects.filter(pk__in={pk for pk, _ in found.values()}).values_list("pk", "type")
    )
    shaped = {
        r: (shape(types[entity]).fields(removed=True), values)
        for r, (entity, values) in found.items()
        if values is not None
    }
    ids = {i for fields, values in shaped.values() for i in reference_ids(fields, values)}
    readable = access.readable_reference_ids(me, ids)
    return {
        r: {n: redact_json_references(fields.get(n), v, readable) for n, v in values.items()}
        for r, (fields, values) in shaped.items()
    }


def revision_states(
    revisions: list[Revision], by_type: dict[str, FieldNames] | None = None
) -> dict[Any, dict[str, Any]]:
    """What each state change among the revisions did, by revision ID: its field, its
    states, and the signatures that set it (ADR 0126). Reads the records, procedure pins
    and signatures in batches."""
    changed = [r for r in revisions if r.kind == RevisionKind.STATE_CHANGED]
    if not changed:
        return {}

    records = Entity.objects.only("id", "type", "registry_id").in_bulk(
        {r.entity_id for r in changed}
    )
    pinned = pins.pins_of(records.values())
    if by_type is None:
        by_type = {t: FieldNames.for_type(t) for t in {e.type for e in records.values()}}
    wanted = {i for r in changed for i in r.signatures or ()}
    carried = (
        {s.pk: s for s in signing_models.Signature.objects.filter(pk__in=wanted)} if wanted else {}
    )
    return {
        r.pk: {
            **services.state_change(
                records[r.entity_id], r, by_type[records[r.entity_id].type], pinned=pinned
            ),
            "signatures": [
                {
                    "id": i,
                    "manifestation": sig_services.manifestation(sig_services.parsed(carried[i]))
                    if i in carried
                    else "",
                    "present": i in carried,
                }
                for i in r.signatures or ()
            ],
        }
        for r in changed
    }


def undisclosed(revision: Revision, names: FieldNames) -> dict[str, Any]:
    """A registry entry's revision as told to a reader it isn't disclosed to: what it set,
    not who, how or when (ADR 0115)."""
    return {
        "number": revision.number,
        "kind": revision.kind,
        "entry": True,
        "changed_fields": names.changed(revision),
        "user": None,
        "via": "",
        "client": "",
        "agent": None,
        "run": None,
        "run_withheld": False,
        "reason": "",
        "state": None,
        "submitted": None,
        "created_at": None,
    }


@router.get(
    "/entities/{ref}/provenance",
    response=dict[str, RevisionOut],
    summary="Where each value came from",
    by_alias=True,
)
def get_provenance(request: HttpRequest, ref: str) -> dict[str, dict[str, Any]]:
    """For each field, the revision that set its current value: who or what, how and when."""
    me = caller(request)
    return record_provenance(me, resolve.find(me, ref))


def record_provenance(me: User, entity: Entity) -> dict[str, dict[str, Any]]:
    fields = shape(entity.type).fields()
    found = {n: r for n, r in services.provenance(entity).items() if n in fields}
    made = _runs_of(me, found.values())
    imports = _imports_of(me, found.values())
    readable = set(access.readable_projects(me).values_list("pk", flat=True))
    names = FieldNames.for_type(entity.type)
    entry_names = FieldNames.for_type(entity.type, entry=True) if entity.entry_id else names
    states = revision_states(list(found.values()), {entity.type: names})
    submitted = _submissions(me, found.values())
    return {
        name: _revision(
            revision,
            made,
            imports,
            entity=entity,
            names=names if revision.entity_id == entity.pk else entry_names,
            projects=readable,
            states=states,
            submitted=submitted.get(revision.pk),
        )
        for name, revision in found.items()
    }


class OriginFileOut(Schema):
    id: UUID
    name: str


class SoftwareOut(Schema):
    name: str
    version: str = Field(description="Empty when the source doesn't say.")


class MadeOut(Schema):
    kind: Literal["experimental", "computational"]
    method: str = Field(description="As the source names it, such as X-RAY DIFFRACTION.")
    software: list[SoftwareOut]
    details: dict[str, str | float | bool] = Field(
        description="What else the source states, such as a model's mean pLDDT."
    )


class OriginOut(Schema):
    source: str = Field(description="The database or format, such as NCBI Nucleotide.")
    id: str = Field(description="Its identifier there: an accession, or a record's name.")
    version: str = Field(description="The record's version or the database's release.")
    url: str = Field(description="Where people can see the record (https), if the run said.")
    retrieved_at: datetime | None = Field(description="When the run fetched it.")
    sha256: str = Field(description="The SHA-256 of the record as the run read it.")
    file: OriginFileOut | None = Field(description="The file it was read from, if you can read it.")
    run: RunRefOut | None = Field(description="The run that imported it, if you can read it.")
    revision: int | None = Field(
        description="The revision the run made; none if the entity was already there."
    )
    made: MadeOut | None = Field(
        description="How the record says its source made it (ADR 0106): its source's word."
    )
    recorded_at: datetime


@router.get(
    "/entities/{ref}/origins",
    response=Page[OriginOut],
    summary="Where it was imported from",
)
def list_origins(request: HttpRequest, ref: str, params: Query[PageParams]) -> dict[str, Any]:
    """The records runs imported it from, newest first: a public database's, or one in a
    file. An entity found again by a later import lists each."""
    me = caller(request)
    return record_origins(me, resolve.find(me, ref), params)


def record_origins(me: User, entity: Entity, params: PageParams) -> dict[str, Any]:
    paged = page(
        ExternalOrigin.objects.filter(entity=entity).select_related("run", "file"),
        params,
        key="id",
        newest_first=True,
    )
    rows = paged["items"]
    runs = set(
        visible_runs(me).filter(pk__in={r.run_id for r in rows}).values_list("pk", flat=True)
    )
    files = set(
        access.readable_files(me)
        .filter(pk__in={r.file_id for r in rows if r.file_id})
        .values_list("pk", flat=True)
    )
    items = [
        {
            "source": row.source,
            "id": row.identifier,
            "version": row.version,
            "url": row.url,
            "retrieved_at": row.retrieved_at,
            "sha256": row.sha256,
            "file": (
                {"id": row.file.pk, "name": row.file.name}
                if row.file is not None and row.file.pk in files
                else None
            ),
            "run": (
                {"id": row.run.pk, "hrid": row.run.hrid, "action": row.run.action}
                if row.run_id in runs
                else None
            ),
            "revision": row.revision,
            "made": _made(row.made),
            "recorded_at": row.created_at,
        }
        for row in rows
    ]
    return {**paged, "items": items}


def _made(made: dict[str, Any] | None) -> dict[str, Any] | None:
    if not made:
        return None
    return {
        "kind": made["kind"],
        "method": made.get("method", ""),
        "software": [
            {"name": t["name"], "version": t.get("version", "")} for t in made.get("software", [])
        ],
        "details": made.get("details", {}),
    }


class MakingSourceOut(Schema):
    source: str = Field(description="The database or format, such as AlphaFold DB.")
    id: str = Field(description="The record there.")
    version: str
    url: str


class MakingOut(Schema):
    by: Literal["iki", "source"] = Field(
        description="`iki`: Iki's record, made by a run of an action that runs the software. "
        "`source`: what an imported record says about how its source made it."
    )
    kind: Literal["experimental", "computational"]
    method: str = Field(description="As the source names it; empty for Iki's own record.")
    software: str = Field(description="Empty when a source says how, but not with what.")
    version: str
    run: RunRefOut | None = Field(
        description="The run that made it, or imported the record, if you can read it."
    )
    source: MakingSourceOut | None = Field(description="The record that says so, for `source`.")
    recorded_at: datetime


@router.get(
    "/entities/{ref}/makings",
    response=Page[MakingOut],
    summary="How it was made",
)
def list_makings(request: HttpRequest, ref: str, params: Query[PageParams]) -> dict[str, Any]:
    """How it was made, and who says so (ADR 0106), one making (a tool) at a time, Iki's own
    records first: a run of an action that lists its software, or what a record it was
    imported from says. Empty when it was made by hand, or its source doesn't say."""
    me = caller(request)
    return record_makings(me, resolve.find(me, ref), params)


def record_makings(me: User, entity: Entity, params: PageParams) -> dict[str, Any]:
    paged = page_by(
        EntityMaking.objects.filter(entity=entity)
        .select_related("run", "origin")
        .annotate(by_source=Case(When(by=MadeBy.IKI, then=Value(0)), default=Value(1))),
        params,
        by=("by_source", "id"),
    )
    rows = paged["items"]
    runs = set(
        visible_runs(me).filter(pk__in={r.run_id for r in rows}).values_list("pk", flat=True)
    )
    items = [
        {
            "by": row.by,
            "kind": row.kind,
            "method": row.method,
            "software": row.software,
            "version": row.version,
            "run": (
                {"id": row.run.pk, "hrid": row.run.hrid, "action": row.run.action}
                if row.run_id in runs
                else None
            ),
            "source": (
                {
                    "source": row.origin.source,
                    "id": row.origin.identifier,
                    "version": row.origin.version,
                    "url": row.origin.url,
                }
                if row.origin is not None
                else None
            ),
            "recorded_at": row.created_at,
        }
        for row in rows
    ]
    return {**paged, "items": items}


class BundleOriginOut(Schema):
    deployment: str = Field(
        description="The deployment the bundle was from, as people know it (ADR 0380)."
    )
    project: str = Field(description="Its project there.")
    hrid: str = Field(description="Its HRID there.")
    action: Literal["new", "update"] = Field(
        description="Whether the import made it, or added revisions it didn't have."
    )
    revisions: int = Field(description="How many revisions the import added.")
    applied_by: PersonRef | None
    applied_at: datetime | None
    reason: str = Field(description="Why it was imported.")
    bundle_import: UUID | None = Field(
        description="The import, if you may see it: an Org Admin who is the project's Admin."
    )
    project_slug: str = Field(description="The project it was imported into, for its link.")


@router.get(
    "/entities/{ref}/bundles",
    response=Page[BundleOriginOut],
    summary="Which bundles it was imported from",
)
def list_bundle_origins(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    """The imports from other deployments that made it here, or added to its history,
    newest first (ADR 0096)."""
    me = caller(request)
    return record_bundle_origins(me, resolve.find(me, ref), params)


def record_bundle_origins(me: User, entity: Entity, params: PageParams) -> dict[str, Any]:
    from iki_server.bundles.models import EntityPlan, ImportEntity, ImportState

    paged = page_by(
        ImportEntity.objects.filter(
            entity_id=entity.pk,
            bundle_import__state=ImportState.APPLIED,
            action__in=[EntityPlan.NEW, EntityPlan.UPDATE],
        ).select_related("bundle_import__project__team", "bundle_import__applied_by"),
        params,
        by=("-bundle_import__applied_at", "-pk"),
    )
    out = []
    for row in paged["items"]:
        made = row.bundle_import
        out.append(
            {
                "deployment": made.source_label,
                "project": made.source.get("project", {}).get("name", ""),
                "hrid": row.hrid,
                "action": row.action,
                "revisions": row.revisions if row.action == EntityPlan.NEW else row.adds,
                "applied_by": made.applied_by,
                "applied_at": made.applied_at,
                "reason": made.reason,
                "bundle_import": made.pk
                if permissions.can(me, Action.PROJECT_IMPORT, made.project)
                else None,
                "project_slug": made.project.slug,
            }
        )
    return {**paged, "items": out}


# --- Projects ------------------------------------------------------------------------------------


def _link_out(link: ProjectLink, entity: Entity) -> dict[str, Any]:
    return {
        "project": link.project,
        "owner": link.project_id == entity.owner_project_id,
        "linked_by": link.linked_by,
        "linked_at": link.linked_at,
    }


@router.get(
    "/entities/{ref}/projects",
    response=Page[EntityProjectOut],
    summary="The projects an entity belongs to",
)
def list_entity_projects(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    """Only the projects you can see, in the order it joined them."""
    me = caller(request)
    return record_projects(me, resolve.find(me, ref), params)


def record_projects(me: User, entity: Entity, params: PageParams) -> dict[str, Any]:
    links = page_by(
        ProjectLink.objects.filter(
            entity=entity, project__in=permissions.visible_projects(me).values("pk")
        ).select_related("project", "linked_by"),
        params,
        by=("linked_at", "pk"),
    )
    return {**links, "items": [_link_out(link, entity) for link in links["items"]]}


@router.put(
    "/entities/{ref}/projects/{project_id}",
    response={200: EntityProjectOut, 201: EntityProjectOut},
    summary="Add an entity to a project",
)
def link_entity(request: HttpRequest, ref: str, project_id: UUID) -> Any:  # noqa: ANN401
    """Its members can then read it. Only its owner project's Editors can change it.
    You need to be able to read the entity, and to be an Editor in the project."""
    me = caller(request)
    entity = resolve.find(me, ref)
    target = project(me, project_id, access.edit_action(entity.type))
    created = services.link(me, entity, target)
    link = ProjectLink.objects.select_related("project", "linked_by").get(
        entity=entity, project=target
    )
    return Status(201 if created else 200, _link_out(link, entity))


@router.delete(
    "/entities/{ref}/projects/{project_id}",
    response={204: None},
    summary="Take an entity out of a project",
)
def unlink_entity(request: HttpRequest, ref: str, project_id: UUID) -> Status[None]:
    """An Editor in that project, or in the entity's owner project, can. The owner project
    itself can't be removed."""
    me = caller(request)
    entity = resolve.find(me, ref)
    target = project(me, project_id)
    owner = services.owner_of(entity)
    action = access.edit_action(entity.type)
    if not (permissions.can(me, action, target) or permissions.can(me, action, owner)):
        require(me, action, target)
    if not services.unlink(me, entity, target):
        raise Problem(404, f"{entity.hrid} isn’t in that project.")
    return Status(204, None)
